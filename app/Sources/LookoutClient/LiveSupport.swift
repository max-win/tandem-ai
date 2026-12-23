import AVFoundation
import AppKit
import LookoutCore

/// Answers `ax.query`: the actionable elements of the target app (or, only
/// in a session without a target, the frontmost app) with their frames in
/// screenshot pixels. The brain matches spoken targets ("the search field",
/// "the second result") against these before it pays for a grounding model.
public enum AXSearch {
    static let roles: Set<String> = AXNode.textRoles.union(AXNode.pressRoles).union([
        "AXStaticText", "AXCell", "AXRow", "AXImage", "AXLink", "AXDisclosureTriangle", "AXMenuBarItem", "AXMenuItem",
    ])

    /// The app AX may read. With a target set, only that target: the process
    /// instance the capture is bound to (pid plus start time) when there is
    /// one, else the target by name, bundle id or pid; nil when it is not
    /// running. Never another app then, not even the frontmost one. Only a
    /// session without a target falls back to the frontmost app.
    public static func app(target: String?, bound: ProcessIdentity? = nil) -> NSRunningApplication? {
        if let t = target {
            if let b = bound {
                guard ProcessIdentity.stillBound(b, current: ProcessIdentity.of(b.pid)) else { return nil }
                return NSRunningApplication(processIdentifier: b.pid)
            }
            return ScreenCapturer.targetProcess(t)
        }
        let own = ProcessInfo.processInfo.processIdentifier
        if let f = Apps.frontmost, f.processIdentifier != own { return f }
        return nil
    }

    /// Password fields (NSSecureTextField reports role AXTextField with
    /// subrole AXSecureTextField) are never listed, so their values never leave.
    public static func isSecure(role: String, subrole: String) -> Bool {
        role == "AXSecureTextField" || subrole == "AXSecureTextField"
    }

    public static func elements(of a: NSRunningApplication?, mapping: Mapping?, limit: Int = 300, maxNodes: Int = 4000) -> (String?, [AXElementInfo]) {
        guard let a, let m = mapping else { return (nil, []) }
        WebPages.ask(a.processIdentifier)
        let root = AXNode.application(pid: a.processIdentifier)
        var out: [AXElementInfo] = []
        // The window in use first (the stack is read from its end), marked, so
        // "Downloads" is not taken from another window of the app behind it.
        let front = root.node(kAXFocusedWindowAttribute) ?? root.node(kAXMainWindowAttribute)
        // Each node goes with the part of the screen its scroll area shows: rows
        // scrolled out of it are neither read (a full Applications folder took 4 s)
        // nor offered, because a click there would land on something else.
        typealias Entry = (node: AXNode, clip: CGRect, front: Bool)
        let all = CGRect(x: m.display.x, y: m.display.y, width: m.display.widthPt, height: m.display.heightPt)
        var stack: [Entry] = root.allWindows.filter { w in front.map { !CFEqual($0.element, w.element) } ?? true }
            .reversed().map { ($0, all, front == nil) }
        if let front { stack.append((front, all, true)) }
        if let bar = root.node("AXMenuBar") { stack.append((bar, all, true)) }
        var seen = 0
        let deadline = Date().addingTimeInterval(1.2)  // the brain gives up after 2 s
        while let (node, clip, inFront) = stack.popLast(), seen < maxNodes, out.count < limit, Date() < deadline {
            seen += 1
            let n = node.snapshot()
            if isSecure(role: n.role, subrole: n.subrole) { continue }  // and nothing under it
            if isPlaceholder(role: n.role, title: n.title, label: n.label, height: n.frame?.height) { continue }
            var inner = clip
            if let f = n.frame, f.width > 1, f.height > 1 {
                let shown = f.intersection(clip)
                if shown.isNull || shown.width < 1 || shown.height < 1 {
                    if n.role != "AXMenuBarItem" { continue }
                } else if n.role == "AXScrollArea" { inner = shown }
                // Its middle is where a click goes.
                if roles.contains(n.role), clip.contains(CGPoint(x: f.midX, y: f.midY)),
                   let p0 = m.toShot(f.minX, f.minY), let p1 = m.toShot(min(f.maxX, m.display.x + m.display.widthPt - 0.5),
                                                                         min(f.maxY, m.display.y + m.display.heightPt - 0.5))
                {
                    var value = String(n.value.prefix(120))
                    if n.role == "AXRow", n.title.isEmpty, n.label.isEmpty, value.isEmpty { value = firstText(in: node) }
                    if !(n.title.isEmpty && n.label.isEmpty && n.identifier.isEmpty && n.placeholder.isEmpty && value.isEmpty) {
                        out.append(AXElementInfo(role: n.role, title: n.title.nilIfEmpty, label: n.label.nilIfEmpty,
                                                 placeholder: n.placeholder.nilIfEmpty, id: n.identifier.nilIfEmpty, value: value.nilIfEmpty,
                                                 x: p0.x, y: p0.y, w: max(1, p1.x - p0.x), h: max(1, p1.y - p0.y), front: inFront, off: n.greyed ? true : nil))
                    }
                }
            }
            if n.role == "AXMenuBarItem", !n.selected { continue }  // a closed menu
            // Text fields rarely hold more actionable children.
            if !AXNode.textRoles.contains(n.role) { stack.append(contentsOf: n.children.reversed().map { ($0, inner, inFront) }) }
        }
        return (a.localizedName, out)
    }

    /// Chromium lists the choices of a web drop-down twice: the open menu's items, and
    /// thin ones without a name, all on top of the closed control. A click on one of
    /// those lands on whichever choice the open menu shows there.
    static func isPlaceholder(role: String, title: String, label: String, height: CGFloat?) -> Bool {
        role == "AXMenuItem" && title.isEmpty && label.isEmpty && (height ?? 0) < 8
    }

    /// The first text inside a list row, which has no name of its own.
    static func firstText(in row: AXNode) -> String {
        var level = row.children
        for _ in 0..<3 {
            for n in level.prefix(6) where n.role == "AXStaticText" || n.role == "AXTextField" {
                if !isSecure(role: n.role, subrole: n.subrole), let v = n.value, !v.isEmpty { return String(v.prefix(60)) }
            }
            level = level.prefix(4).flatMap { $0.children }
        }
        return ""
    }

    /// The app's on-screen window rectangles in frame pixels (the same
    /// rectangles the capture mask keeps), so the brain can check that a
    /// frame shows nothing outside them.
    public static func windowRects(of a: NSRunningApplication?, mapping: Mapping?, layer: Int = 0) -> [[Int]] {
        guard let a, let m = mapping else { return [] }
        return CaptureSource.maskRects(windows: ScreenCapturer.windowBounds(pid: a.processIdentifier, layer: layer), mapping: m)
    }
}

extension String {
    var nilIfEmpty: String? { isEmpty ? nil : self }
}
