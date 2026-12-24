import AppKit
import ApplicationServices
import Foundation
import LookoutCore

/// What happened when one command ran.
public struct ExecOutcome: Sendable {
    public var ok: Bool
    public var error: String?
    /// How it was done: "ax-press", "ax-focus", "ax-insert", "ax-value", "ax-confirm", "pid-events",
    /// "hid-events", "dry-run", "virtual", "noop".
    public var via: String
    /// Session-clock time when the OS event (or AX call) was issued.
    public var postedAt: Double?
    /// AX read-back and other facts for `computer.command.results.observed`.
    public var observed: [String: String]
    /// The OS events this command maps to (always filled, also in dry-run).
    public var planned: [OSEvent]
    /// Global point the companion should fly to, if any.
    public var cursor: CGPoint?
    /// For the user only (client log, pill), never sent to the brain: may
    /// name other apps, e.g. "Blocked by Slack".
    public var localNote: String?

    public init(ok: Bool, error: String? = nil, via: String, postedAt: Double? = nil, observed: [String: String] = [:],
                planned: [OSEvent] = [], cursor: CGPoint? = nil)
    {
        self.ok = ok
        self.error = error
        self.via = via
        self.postedAt = postedAt
        self.observed = observed
        self.planned = planned
        self.cursor = cursor
    }

    public var observedJSON: JSONValue {
        var o: [String: JSONValue] = ["via": .string(via)]
        for (k, v) in observed { o[k] = .string(v) }
        return .object(o)
    }
}

/// Runs parsed commands in one of three modes.
///
/// * dry-run: plans OS events, posts nothing.
/// * background: AX first (press, focus, insert text, confirm), else
///   `CGEventPostToPid` to the target app; the real pointer never moves.
/// * drive: real `CGEventPost` to the HID stream (moves the pointer).
///
/// Tracks held keys and buttons and releases them on stop, NACK or crash.
/// Every posted event carries `Lookout.eventTag`.
public final class Executor {
    public var mode: InputMode
    /// App name or bundle id to aim background input at; nil = the app under the point.
    public var targetApp: String?
    public let poster: EventPoster
    public let clock: SessionClock
    public private(set) var held = HeldState()
    /// Our own pid, never targeted.
    let ownPID = ProcessInfo.processInfo.processIdentifier
    /// Where the last pid-targeted command went (keyboard follows the last click).
    public private(set) var lastPID: pid_t? { didSet { frontAtLast = frontPID() } }
    private var frontAtLast: pid_t?
    /// Background mode tries AX before events. Off = always CGEventPostToPid.
    public var preferAX = true
    /// OS events actually posted (not planned), for proofs and tests.
    public private(set) var postedCount = 0
    /// Element focused by the last background click, used by `type`.
    var lastFocused: AXNode?
    /// Drive mode with a target app: every on-screen window that can take the
    /// click now, front to back, marked when the target owns it; nil when the
    /// target is not running. Replaceable in tests.
    public lazy var windowStack: () -> [StackedWindow]? = { [unowned self] in
        guard let name = self.targetApp, let pid = Apps.find(name)?.processIdentifier else { return nil }
        guard let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else {
            return []
        }
        let own = OwnWindows.snapshot()
        return Self.clickStack(info, target: pid, own: self.ownPID, ownClickThrough: own.clickThrough, ownTakingClicks: own.takingClicks)
    }

    /// The windows a HID click can land on, front to back, from
    /// CGWindowListCopyWindowInfo rows (already front to back, all layers):
    /// floating panels, banners, the Dock, menus and popovers count like any
    /// window, so another app's on top of the target blocks the point. Rows
    /// with alpha 0 are dropped. Tandem's own windows are dropped only when
    /// they ignore mouse events (`ownClickThrough`, by window number), and
    /// the parts of those that still take clicks (`ownTakingClicks`, Quartz
    /// global points) go on top as blocking.
    static func clickStack(_ info: [[String: Any]], target pid: pid_t, own: pid_t,
                           ownClickThrough: Set<Int>, ownTakingClicks: [CGRect]) -> [StackedWindow] {
        var out = ownTakingClicks.map {
            StackedWindow(x: Double($0.minX), y: Double($0.minY), w: Double($0.width), h: Double($0.height), isTarget: false, owner: "Tandem")
        }
        for w in info {
            guard let b = w[kCGWindowBounds as String] as? [String: CGFloat] else { continue }
            if let a = (w[kCGWindowAlpha as String] as? NSNumber)?.doubleValue, a <= 0 { continue }
            let owner = (w[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value
            if owner == own, let n = (w[kCGWindowNumber as String] as? NSNumber)?.intValue, ownClickThrough.contains(n) { continue }
            out.append(StackedWindow(x: Double(b["X"] ?? 0), y: Double(b["Y"] ?? 0), w: Double(b["Width"] ?? 0), h: Double(b["Height"] ?? 0),
                                     isTarget: owner == pid && owner != own, owner: w[kCGWindowOwnerName as String] as? String))
        }
        return out
    }
    /// Whose windows ask the user for a permission or a password. Tandem never answers those.
    static let permissionAgents: Set<String> = ["UserNotificationCenter", "SecurityAgent", "CoreServicesUIAgent", "universalAccessAuthWarn", "coreautha"]

    /// A macOS permission or password dialog is at this point, in front or half covered. Replaceable in tests.
    public lazy var asksForPermission: (CGPoint) -> Bool = { p in
        Self.permissionDialog(at: p, in: CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? [])
    }

    static func permissionDialog(at p: CGPoint, in info: [[String: Any]]) -> Bool {
        info.contains { w in
            guard let name = w[kCGWindowOwnerName as String] as? String, permissionAgents.contains(name),
                  (w[kCGWindowAlpha as String] as? NSNumber)?.doubleValue ?? 1 > 0,
                  let b = w[kCGWindowBounds as String] as? [String: CGFloat] else { return false }
            return CGRect(x: b["X"] ?? 0, y: b["Y"] ?? 0, width: b["Width"] ?? 0, height: b["Height"] ?? 0).contains(p)
        }
    }

    /// The `off_target_window` error line for the brain, plus a note for the
    /// user only. Another app's name never goes to the brain or a model: the
    /// error says just "blocked by another app's window", and the owner's name
    /// (kCGWindowOwnerName; "Window Server" for the menu bar) goes into the
    /// local note for the client log and the pill.
    static func offTarget(app: String, blocker: StackedWindow?) -> (error: String, localNote: String?) {
        guard let blocker else {
            return ("off_target_window: that point is not on a visible part of \(app)'s windows (a gap or the border "
                + "around them); aim inside a visible part of the app", nil)
        }
        let name = blocker.owner.flatMap { $0.isEmpty ? nil : $0 }
        return ("off_target_window: blocked by another app's window", name.map { "Blocked by \($0)" } ?? "Blocked by another window")
    }

    /// The real pointer (Quartz points), where a press without a point lands.
    public var pointerLocation: () -> (x: Double, y: Double) = {
        let p = CGEvent(source: nil)?.location ?? .zero
        return (Double(p.x), Double(p.y))
    }

    public init(mode: InputMode, targetApp: String? = nil, poster: EventPoster? = nil, clock: SessionClock = SessionClock()) {
        self.mode = mode
        self.targetApp = targetApp
        self.poster = poster ?? (mode == .dryRun ? RecordingPoster() : CGEventPoster())
        self.clock = clock
        _ = UserAppTracker.shared
    }

    public var inputBackend: String {
        switch mode {
        case .dryRun: return "none"
        case .background: return "ax+pid"
        case .drive: return "cgevent"
        }
    }

    // MARK: - Target resolution

    public func targetPID(at point: CGPoint?) -> pid_t? {
        if let name = targetApp {
            return Apps.find(name)?.processIdentifier
        }
        if let p = point, let pid = Apps.pidAt(p, excluding: [ownPID]) { return pid }
        // A point on no window is the menu bar, which belongs to the app in front.
        // Without a point (typing), the last app acted in, until another comes to
        // the front.
        if point == nil, let last = lastPID, frontPID() == frontAtLast { return last }
        if let f = frontPID(), f != ownPID { return f }
        return lastPID
    }

    // MARK: - Execute

    /// `watch`: a live watch tool's text or app command. Those use AX and
    /// NSWorkspace, never synthetic input, so they run in dry-run too.
    public func execute(_ cmd: Command, mapping: Mapping?, watch: Bool = false) -> ExecOutcome {
        var planHeld = held
        let planned: [OSEvent]
        do {
            planned = try EventPlanner.plan(cmd, mapping: mapping, held: &planHeld)
        } catch {
            return ExecOutcome(ok: false, error: "no_frame_mapping", via: "none")
        }
        let cursor: CGPoint? = cmd.point.flatMap { p in
            mapping.map { m in let g = m.toGlobal(Double(p.x), Double(p.y)); return CGPoint(x: g.x, y: g.y) }
        }
        if mode != .dryRun || watch {
            switch cmd {
            case .open(let app): return openApp(app)
            case .quit(let app): return quitApp(app)
            case .insert(let text): return insertText(text)
            case .replace(let old, let new): return replaceText(old, with: new)
            case .undo: return undoLast()
            case .place(let anchor, let after): return placeCaret(anchor, after: after)
            case .focus(let app, let window): return focusApp(app, window: window)
            case .field(let label): return focusField(label)
            case .submit: return submit()
            default: break
            }
        }
        if mode != .dryRun, let c = cursor, planned.contains(where: { $0.kind == .mouseDown }), asksForPermission(c) {
            return ExecOutcome(ok: false, error: "permission_dialog: macOS is asking the user for a permission there; only the user may answer it. "
                + "Do not try again: tell them what it asks", via: "none", planned: planned, cursor: cursor)
        }
        let typedBefore = lastWasType
        lastWasType = { if case .type = cmd { return true }; return false }()
        // Chromium completes a typed address inline from history ("news.ycombinator.com"
        // becomes ".../item?id=..."); Return would follow the completion. Forward-delete
        // drops it first, and does nothing when no completion is shown.
        if typedBefore, mode != .dryRun, case .press(let keys) = cmd, keys == ["return"],
            let pid = targetPID(at: nil), Self.isChromium(pid)
        {
            _ = execute(.press(keys: ["forwarddelete"]), mapping: mapping)
        }
        switch mode {
        case .dryRun:
            held = planHeld
            for e in planned { try? poster.post(e, to: .system) }
            return ExecOutcome(ok: true, via: cmd.isMutating || cursor != nil ? "dry-run" : "noop", postedAt: clock.now(),
                               planned: planned, cursor: cursor)
        case .drive:
            // A release without a point (`release_mouse`) always goes through.
            if targetApp != nil, planned.contains(where: { $0.kind == .mouseDown || $0.kind == .scroll || ($0.kind == .mouseUp && $0.x != nil) }) {
                // HID events land on the frontmost window under the point:
                // refuse any where that is not the target app's.
                guard let stack = windowStack() else {
                    return ExecOutcome(ok: false, error: "no_target_app", via: "none", planned: planned, cursor: cursor)
                }
                if let off = CaptureSource.offTarget(planned, stack: stack, pointer: pointerLocation()) {
                    let msg = Self.offTarget(app: targetApp ?? "the target app", blocker: off.blocker)
                    var out = ExecOutcome(ok: false, error: msg.error, via: "none", planned: planned, cursor: cursor)
                    out.localNote = msg.localNote
                    return out
                }
            }
            let t = clock.now()
            do {
                try postAll(planned, to: .system)
            } catch {
                return ExecOutcome(ok: false, error: "\(error)", via: "hid-events", planned: planned, cursor: cursor)
            }
            return ExecOutcome(ok: true, via: planned.isEmpty ? "noop" : "hid-events", postedAt: t, planned: planned, cursor: cursor)
        case .background:
            return background(cmd, planned: planned, planHeld: planHeld, cursor: cursor)
        }
    }

    /// Ask an app to quit, as Cmd+Q would: it may still ask to save changes.
    func quitApp(_ name: String) -> ExecOutcome {
        let t = clock.now()
        guard let app = Apps.find(name) else {
            return ExecOutcome(ok: false, error: "app_not_running: no running app named \(name)", via: "none")
        }
        if app.processIdentifier == ownPID || app.bundleIdentifier == "ai.lookout.app" {
            return ExecOutcome(ok: false, error: "quit_refused: Tandem does not quit itself; use its stop button", via: "none")
        }
        let appName = app.localizedName ?? name
        let pid = app.processIdentifier
        // isTerminated updates on the main run loop, which this thread may be
        // blocking; ask the kernel instead.
        func gone() -> Bool { kill(pid, 0) != 0 && errno == ESRCH }
        guard app.terminate() else {
            return ExecOutcome(ok: false, error: "quit_refused: \(appName) did not accept the request", via: "quit")
        }
        for _ in 0..<30 where !gone() { usleep(100_000) }
        if lastPID == pid { lastPID = nil }
        // Still running after 3 s: it is most likely asking to save changes.
        return ExecOutcome(ok: true, via: "quit", postedAt: t,
                           observed: ["app": appName, "quit": gone() ? "1" : "0"])
    }

    /// The app the user is working in: the frontmost one that is not Tandem,
    /// else the last such app to be frontmost.
    func userApp() -> pid_t? {
        if let name = targetApp, let p = Apps.find(name)?.processIdentifier { return p }
        if let f = Apps.frontmost?.processIdentifier, f != ownPID { return f }
        if let p = UserAppTracker.shared.lastPID, p != ownPID,
           NSRunningApplication(processIdentifier: p)?.isTerminated == false { return p }
        return lastPID
    }

    /// The focused text field of the user's app, or why there is none.
    func focusedField() -> (AXNode?, ExecOutcome?) {
        guard let pid = userApp() else { return (nil, ExecOutcome(ok: false, error: "no_text_field: no app in front", via: "none")) }
        lastPID = pid
        let app = AXNode.application(pid: pid)
        guard let f = app.focused, f.isText || f.isSettable(kAXSelectedTextAttribute) else {
            let role = app.focused?.role ?? "nothing"
            let name = NSRunningApplication(processIdentifier: pid)?.localizedName ?? "the app"
            return (nil, ExecOutcome(ok: false, error: "no_text_field: \(name) has no focused text field (focus: \(role))", via: "none"))
        }
        if f.isSecure { return (nil, ExecOutcome(ok: false, error: "secure_field: a password field is focused", via: "none")) }
        return (f, nil)
    }

    /// Insert at the caret (replacing any selection) of the focused text field.
    /// Apps whose text views take no inserted text (terminals, code editors)
    /// get it pasted: their own paste handling, the clipboard put back after.
    func insertText(_ text: String) -> ExecOutcome {
        let (field, err) = focusedField()
        guard let field else {
            if let pid = userApp(), Self.isTerminal(pid) { return pasteText(text, pid: pid) }
            return err!
        }
        let before = field.value ?? ""
        let joined = Self.joined(text, after: Self.charBeforeCaret(field, in: before))
        let t = clock.now()
        if !Self.isTerminal(field.pid), field.isSettable(kAXSelectedTextAttribute),
           field.set(kAXSelectedTextAttribute, joined as CFString) {
            let after = field.value ?? ""
            if after != before {
                record(Change.between(before, after, field: field))
                var obs = field.summary
                obs["value"] = String(after.prefix(4000))
                return ExecOutcome(ok: true, via: "ax-insert", postedAt: t, observed: obs)
            }
        }
        return pasteText(text, pid: field.pid)
    }

    // MARK: - Paste

    static let terminalBundles: Set<String> = [
        "com.apple.Terminal", "com.googlecode.iterm2", "dev.warp.Warp-Stable", "com.mitchellh.ghostty",
        "net.kovidgoyal.kitty", "io.alacritty", "com.github.wez.wezterm",
    ]

    static func isTerminal(_ pid: pid_t) -> Bool {
        NSRunningApplication(processIdentifier: pid)?.bundleIdentifier.map(terminalBundles.contains) ?? false
    }

    /// The app holding keyboard focus, from the accessibility server (current
    /// even while this thread blocks the main run loop).
    static func focusedAppPID() -> pid_t? {
        guard let v = AXNode.systemWide.attr(kAXFocusedApplicationAttribute), CFGetTypeID(v) == AXUIElementGetTypeID() else { return nil }
        return AXNode(v as! AXUIElement).pid
    }

    /// Bring the user's app forward (Tandem may hold focus after a typed
    /// question) so keys reach it; false if it did not come forward.
    func activate(_ pid: pid_t) -> Bool {
        if Self.focusedAppPID() == pid { return true }
        // Tandem's panels are non-activating but take the keyboard (the bar,
        // a clicked reply). Then the user's app is still "frontmost", so
        // activate() is a no-op, yet keys would go to Tandem: give the
        // keyboard back first.
        Self.releaseOwnKeyboard()
        if Self.focusedAppPID() == pid { usleep(50_000); return true }
        NSRunningApplication(processIdentifier: pid)?.activate()
        for _ in 0..<30 {
            usleep(25_000)
            if Self.focusedAppPID() == pid { usleep(80_000); return true }
        }
        return false
    }

    /// Make Tandem let go of the keyboard (its key panel, or the app itself).
    static func releaseOwnKeyboard() {
        let release = {
            guard let app = NSApp else { return }  // the CLI probe has no NSApplication
            for w in app.windows where w.isKeyWindow { w.resignKey() }
            app.deactivate()
        }
        if Thread.isMainThread { release() } else { DispatchQueue.main.sync(execute: release) }
        usleep(60_000)
    }

    static func postKey(_ code: CGKeyCode, command: Bool = true) {
        let src = CGEventSource(stateID: .hidSystemState)
        for down in [true, false] {
            let e = CGEvent(keyboardEventSource: src, virtualKey: code, keyDown: down)
            if command { e?.flags = .maskCommand }
            e?.post(tap: .cghidEventTap)
        }
    }

    /// Paste `text` into the app with Cmd-V, then restore the clipboard. A
    /// trailing newline is dropped, so a shell never gets an Enter from it.
    func pasteText(_ text: String, pid: pid_t) -> ExecOutcome {
        var text = text
        while text.last?.isNewline == true { text.removeLast() }
        guard !text.isEmpty else { return ExecOutcome(ok: false, error: "no text", via: "none") }
        let name = NSRunningApplication(processIdentifier: pid)?.localizedName ?? "the app"
        guard activate(pid) else {
            return ExecOutcome(ok: false, error: "no_text_field: \(name) did not come to the front", via: "none")
        }
        let pb = NSPasteboard.general
        let saved: [[(NSPasteboard.PasteboardType, Data)]] = (pb.pasteboardItems ?? []).map { item in
            item.types.compactMap { t in item.data(forType: t).map { (t, $0) } }
        }
        pb.clearContents()
        pb.setString(text, forType: .string)
        // Clipboard managers skip transient items.
        pb.setData(Data(), forType: NSPasteboard.PasteboardType("org.nspasteboard.TransientType"))
        let mine = pb.changeCount
        let t = clock.now()
        Self.postKey(9)  // v
        DispatchQueue.global().asyncAfter(deadline: .now() + 0.8) {
            guard pb.changeCount == mine else { return }  // the user copied something since
            pb.clearContents()
            if !saved.isEmpty {
                pb.writeObjects(saved.map { pairs in
                    let item = NSPasteboardItem()
                    for (type, data) in pairs { item.setData(data, forType: type) }
                    return item
                })
            }
        }
        record(Change(pid: pid, field: nil, location: 0, old: "", new: text))
        return ExecOutcome(ok: true, via: "paste", postedAt: t, observed: ["app": name, "pasted": "1"])
    }

    // MARK: - Undo

    /// One change Tandem made to the user's text: `old` became `new` at
    /// `location` (UTF-16). Without a field it was pasted (undone with Cmd-Z).
    struct Change {
        let pid: pid_t
        let field: AXNode?
        let location: Int
        let old: String
        let new: String

        /// The changed span between two values: common prefix and suffix trimmed.
        static func between(_ before: String, _ after: String, field: AXNode) -> Change {
            let span = Self.span(before, after)
            return Change(pid: field.pid, field: field, location: span.location, old: span.old, new: span.new)
        }

        static func span(_ before: String, _ after: String) -> (location: Int, old: String, new: String) {
            let a = Array(before.utf16), b = Array(after.utf16)
            var p = 0
            while p < a.count, p < b.count, a[p] == b[p] { p += 1 }
            var q = 0
            while q < a.count - p, q < b.count - p, a[a.count - 1 - q] == b[b.count - 1 - q] { q += 1 }
            let old = String(utf16CodeUnits: Array(a[p..<(a.count - q)]), count: a.count - q - p)
            let new = String(utf16CodeUnits: Array(b[p..<(b.count - q)]), count: b.count - q - p)
            return (p, old, new)
        }
    }

    func record(_ c: Change) {
        changes.append(c)
        if changes.count > 5 { changes.removeFirst() }
    }

    /// Revert the last change: an AX change is put back exactly (if its text
    /// is still there), a paste with the app's own Cmd-Z.
    func undoLast() -> ExecOutcome {
        guard let c = changes.popLast() else {
            return ExecOutcome(ok: false, error: "nothing_to_undo: Tandem has made no change to undo", via: "none")
        }
        let t = clock.now()
        guard let field = c.field else {
            guard activate(c.pid) else { return ExecOutcome(ok: false, error: "undo_failed: the app did not come to the front", via: "none") }
            Self.postKey(6)  // z
            return ExecOutcome(ok: true, via: "undo-keys", postedAt: t, observed: ["undone": "1"])
        }
        guard let now = field.value else {
            return ExecOutcome(ok: false, error: "undo_failed: the field's text cannot be read", via: "none")
        }
        let ns = now as NSString
        var r = NSRange(location: c.location, length: (c.new as NSString).length)
        if NSMaxRange(r) > ns.length || ns.substring(with: r) != c.new {
            // The text moved (the user typed above it): find it once more.
            r = c.new.isEmpty ? NSRange(location: NSNotFound, length: 0) : ns.range(of: c.new)
            guard r.location != NSNotFound else {
                return ExecOutcome(ok: false, error: "changed_since: the text Tandem wrote is no longer there", via: "none")
            }
        }
        let expected = ns.replacingCharacters(in: r, with: c.old)
        var range = CFRange(location: r.location, length: r.length)
        if let v = AXValueCreate(.cfRange, &range), field.set(kAXSelectedTextRangeAttribute, v),
           field.set(kAXSelectedTextAttribute, c.old as CFString), (field.value ?? "") == expected {
            return ExecOutcome(ok: true, via: "ax-undo", postedAt: t, observed: ["value": String(expected.prefix(4000))])
        }
        if field.isSettable(kAXValueAttribute), field.set(kAXValueAttribute, expected as CFString), (field.value ?? "") == expected {
            return ExecOutcome(ok: true, via: "ax-undo", postedAt: t, observed: ["value": String(expected.prefix(4000))])
        }
        return ExecOutcome(ok: false, error: "undo_failed: the app did not accept the change", via: "none")
    }

    /// The character just before the caret (or selection), if the field says.
    static func charBeforeCaret(_ field: AXNode, in text: String) -> Character? {
        guard let raw = field.attr(kAXSelectedTextRangeAttribute), CFGetTypeID(raw) == AXValueGetTypeID() else { return nil }
        var c = CFRange()
        guard AXValueGetValue(raw as! AXValue, .cfRange, &c), c.location > 0 else { return nil }
        let ns = text as NSString
        guard c.location <= ns.length else { return nil }
        return Character(ns.substring(with: NSRange(location: c.location - 1, length: 1)))
    }

    /// Text written by the model after existing text: a block of several lines
    /// starts on its own line, and a sentence gets a space after "." and the like.
    static func joined(_ text: String, after prev: Character?) -> String {
        guard let prev, !prev.isWhitespace, let first = text.first, !first.isWhitespace else { return text }
        if text.contains("\n") { return "\n" + text }
        if ".!?:;,".contains(prev), first.isLetter || first.isNumber { return " " + text }
        return text
    }

    /// Replace the first match of `old` in the focused field, keeping the rest
    /// (and its formatting) as it is. Exact match first, then ignoring case.
    func replaceText(_ old: String, with new: String) -> ExecOutcome {
        let (field, err) = focusedField()
        guard let field else { return err! }
        guard let before = field.value else {
            return ExecOutcome(ok: false, error: "no_text_field: the focused field's text cannot be read", via: "none")
        }
        let ns = before as NSString
        var r = old.isEmpty ? NSRange(location: 0, length: ns.length) : ns.range(of: old)
        if r.location == NSNotFound { r = ns.range(of: old, options: [.caseInsensitive, .diacriticInsensitive]) }
        if r.location == NSNotFound {
            return ExecOutcome(ok: false, error: "not_found: the field's text is: " + String(before.prefix(1500)), via: "none")
        }
        let t = clock.now()
        var range = CFRange(location: r.location, length: r.length)
        let expected = ns.replacingCharacters(in: r, with: new)
        // The user's caret, so the edit does not move it.
        var caret: CFRange?
        if let raw = field.attr(kAXSelectedTextRangeAttribute), CFGetTypeID(raw) == AXValueGetTypeID() {
            var c = CFRange()
            if AXValueGetValue(raw as! AXValue, .cfRange, &c) { caret = c }
        }
        if let v = AXValueCreate(.cfRange, &range), field.set(kAXSelectedTextRangeAttribute, v),
           field.set(kAXSelectedTextAttribute, new as CFString), (field.value ?? "") == expected {
            record(Change.between(before, expected, field: field))
            if var c = caret {
                let delta = (new as NSString).length - r.length
                if c.location >= r.location + r.length { c.location += delta }
                else if c.location > r.location { c.location = r.location + (new as NSString).length; c.length = 0 }
                c.length = min(c.length, max(0, (expected as NSString).length - c.location))
                if let v = AXValueCreate(.cfRange, &c) { _ = field.set(kAXSelectedTextRangeAttribute, v) }
            }
            return ExecOutcome(ok: true, via: "ax-replace", postedAt: t, observed: ["value": String(expected.prefix(4000))])
        }
        // Plain fields that ignore selection changes: set the whole value.
        if field.isSettable(kAXValueAttribute), field.set(kAXValueAttribute, expected as CFString), (field.value ?? "") == expected {
            record(Change.between(before, expected, field: field))
            return ExecOutcome(ok: true, via: "ax-value", postedAt: clock.now(), observed: ["value": String(expected.prefix(4000))])
        }
        return ExecOutcome(ok: false, error: "edit_failed: the app did not accept the change", via: "none")
    }

    // MARK: - Cursor, focus and Return

    /// Text fields under `root` (depth first, a bounded walk), never password fields.
    static func textFields(in root: AXNode, limit: Int = 3000) -> [AXNode] {
        var out: [AXNode] = []
        var stack = [root]
        var seen = 0
        while let n = stack.popLast(), seen < limit {
            seen += 1
            if n.isText || n.role == "AXWebArea" && n.isSettable(kAXSelectedTextRangeAttribute) {
                if !n.isSecure { out.append(n) }
                if n.isText { continue }
            }
            stack.append(contentsOf: n.children.reversed())
        }
        return out
    }

    static func caret(_ f: AXNode) -> CFRange? {
        guard let raw = f.attr(kAXSelectedTextRangeAttribute), CFGetTypeID(raw) == AXValueGetTypeID() else { return nil }
        var c = CFRange()
        return AXValueGetValue(raw as! AXValue, .cfRange, &c) ? c : nil
    }

    /// Put the text cursor before or after `anchor`: in the focused field if it
    /// has the text, else in the first field of the front window that does.
    /// Of several matches in one field, the one nearest the cursor wins.
    func placeCaret(_ anchor: String, after: Bool) -> ExecOutcome {
        guard let pid = userApp() else { return ExecOutcome(ok: false, error: "no_text_field: no app in front", via: "none") }
        lastPID = pid
        let name = NSRunningApplication(processIdentifier: pid)?.localizedName ?? "the app"
        if Self.isTerminal(pid) {
            return ExecOutcome(ok: false, error: "terminal: a terminal's cursor stays at its prompt; write pastes there", via: "none")
        }
        let app = AXNode.application(pid: pid)
        var fields: [AXNode] = []
        if let f = app.focused, !f.isSecure, f.isText || f.isSettable(kAXSelectedTextRangeAttribute) { fields.append(f) }
        if let w = app.node(kAXFocusedWindowAttribute) ?? app.windows.first { fields += Self.textFields(in: w) }
        let t = clock.now()
        for f in fields {
            guard let text = f.value, !text.isEmpty else { continue }
            let ns = text as NSString
            var hits: [NSRange] = []
            for opts in [NSString.CompareOptions(), [.caseInsensitive, .diacriticInsensitive]] {
                var from = 0
                while from < ns.length {
                    let r = ns.range(of: anchor, options: opts, range: NSRange(location: from, length: ns.length - from))
                    if r.location == NSNotFound { break }
                    hits.append(r)
                    from = r.location + max(1, r.length)
                }
                if !hits.isEmpty { break }
            }
            guard !hits.isEmpty else { continue }
            let now = Self.caret(f)?.location ?? 0
            let r = hits.min { abs($0.location - now) < abs($1.location - now) }!
            if !activate(pid) {
                return ExecOutcome(ok: false, error: "no_text_field: \(name) did not come to the front", via: "none")
            }
            if app.focused.map({ CFEqual($0.element, f.element) }) != true { _ = f.set(kAXFocusedAttribute, kCFBooleanTrue) }
            var c = CFRange(location: after ? r.location + r.length : r.location, length: 0)
            guard let v = AXValueCreate(.cfRange, &c), f.set(kAXSelectedTextRangeAttribute, v),
                  Self.caret(f)?.location == c.location else {
                return ExecOutcome(ok: false, error: "place_failed: \(name) did not accept the cursor move", via: "none")
            }
            let lo = max(0, c.location - 60), hi = min(ns.length, c.location + 60)
            return ExecOutcome(ok: true, via: "ax-caret", postedAt: t, observed: [
                "app": name, "matches": String(hits.count),
                "around": ns.substring(with: NSRange(location: lo, length: c.location - lo)) + "|" +
                          ns.substring(with: NSRange(location: c.location, length: hi - c.location)),
            ])
        }
        return ExecOutcome(ok: false, error: "not_found: no text field in \(name)'s front window has \"\(anchor.prefix(80))\"", via: "none")
    }

    /// Bring an app forward and, when `window` is given, the window (or a
    /// Terminal tab) whose title has it.
    func focusApp(_ appName: String, window: String) -> ExecOutcome {
        guard let running = Apps.find(appName) else {
            return ExecOutcome(ok: false, error: "app_not_running: no running app named \(appName); open it first", via: "none")
        }
        let pid = running.processIdentifier
        if pid == ownPID || running.bundleIdentifier == "ai.lookout.app" {  // not FixtureApp (ai.lookout.fixture)
            return ExecOutcome(ok: false, error: "focus_refused: that is Tandem itself", via: "none")
        }
        let name = running.localizedName ?? appName
        let ax = AXNode.application(pid: pid)
        var win: AXNode?
        var tab: AXNode?
        if !window.isEmpty {
            let wins = ax.allWindows
            func pick(_ nodes: [AXNode]) -> ([AXNode], Bool) {
                let exact = nodes.filter { $0.title.caseInsensitiveCompare(window) == .orderedSame }
                if !exact.isEmpty { return (exact, true) }
                return (nodes.filter { $0.title.localizedCaseInsensitiveContains(window) }, false)
            }
            let (matches, _) = pick(wins)
            if matches.count > 1 {
                return ExecOutcome(ok: false, error: "ambiguous_window: several \(name) windows match: " +
                                   matches.map { "\"\($0.title)\"" }.joined(separator: ", "), via: "none")
            }
            win = matches.first
            if win == nil {
                // Tabs of a window (Terminal, Finder...) are radio buttons in a tab group.
                for w in wins {
                    guard let group = w.first(maxNodes: 400, where: { $0.role == "AXTabGroup" }) else { continue }
                    let tabs = group.children.filter { $0.role == "AXRadioButton" }
                    if let hit = pick(tabs).0.first { win = w; tab = hit; break }
                }
            }
            guard win != nil else {
                let titles = wins.map { "\"\($0.title)\"" }.filter { $0 != "\"\"" }
                return ExecOutcome(ok: false, error: "no_window: \(name) has no window titled like \"\(window)\"; its windows: " +
                                   (titles.isEmpty ? "none" : titles.joined(separator: ", ")), via: "none")
            }
        }
        let t = clock.now()
        if let w = win { _ = w.perform(kAXRaiseAction); _ = w.set(kAXMainAttribute, kCFBooleanTrue) }
        guard activate(pid) else {
            return ExecOutcome(ok: false, error: "focus_failed: \(name) did not come to the front", via: "none")
        }
        if let w = win {
            _ = w.perform(kAXRaiseAction)
            _ = w.set(kAXMainAttribute, kCFBooleanTrue)
            _ = w.set(kAXFocusedAttribute, kCFBooleanTrue)
        }
        if let tab { _ = tab.perform(kAXPressAction) }
        lastPID = pid
        var obs = ["app": name]
        if let w = win { obs["window"] = tab?.title ?? w.title }
        return ExecOutcome(ok: true, via: "focus", postedAt: t, observed: obs)
    }

    /// Focus the text field of the front window whose name (title, label,
    /// placeholder or caption) has `label`.
    func focusField(_ label: String) -> ExecOutcome {
        guard let pid = userApp() else { return ExecOutcome(ok: false, error: "no_text_field: no app in front", via: "none") }
        lastPID = pid
        let name = NSRunningApplication(processIdentifier: pid)?.localizedName ?? "the app"
        let app = AXNode.application(pid: pid)
        guard let w = app.node(kAXFocusedWindowAttribute) ?? app.windows.first else {
            return ExecOutcome(ok: false, error: "no_field: \(name) has no window", via: "none")
        }
        func names(_ n: AXNode) -> [String] {
            [n.title, n.label, n.string(kAXPlaceholderValueAttribute) ?? "", n.node(kAXTitleUIElementAttribute)?.title ?? "",
             n.node(kAXTitleUIElementAttribute)?.value ?? "", n.identifier].filter { !$0.isEmpty }
        }
        let fields = Self.textFields(in: w).filter { $0.isText }
        let exact = fields.filter { names($0).contains { $0.trimmingCharacters(in: .punctuationCharacters.union(.whitespaces))
                                                             .caseInsensitiveCompare(label) == .orderedSame } }
        let loose = fields.filter { names($0).contains { $0.localizedCaseInsensitiveContains(label) } }
        guard let f = exact.first ?? loose.first else {
            let known = fields.compactMap { names($0).first }.prefix(15).map { "\"\($0)\"" }
            return ExecOutcome(ok: false, error: "no_field: no text field named like \"\(label)\" in \(name)'s front window; fields: " +
                               (known.isEmpty ? "none with names" : known.joined(separator: ", ")), via: "none")
        }
        let t = clock.now()
        guard activate(pid) else {
            return ExecOutcome(ok: false, error: "focus_failed: \(name) did not come to the front", via: "none")
        }
        _ = f.set(kAXFocusedAttribute, kCFBooleanTrue)
        guard app.focused.map({ CFEqual($0.element, f.element) }) == true else {
            return ExecOutcome(ok: false, error: "focus_failed: \(name) did not move to that field", via: "none")
        }
        return ExecOutcome(ok: true, via: "ax-focus", postedAt: t, observed: ["app": name, "field": names(f).first ?? label])
    }

    /// Press Return in the user's app. Runs only when the user asked (the
    /// brain checks their words); what it sends cannot be taken back.
    func submit() -> ExecOutcome {
        guard let pid = userApp(), pid != ownPID else {
            return ExecOutcome(ok: false, error: "no_app: no app in front to press Return in", via: "none")
        }
        let name = NSRunningApplication(processIdentifier: pid)?.localizedName ?? "the app"
        guard activate(pid) else {
            return ExecOutcome(ok: false, error: "submit_failed: \(name) did not come to the front", via: "none")
        }
        let t = clock.now()
        Self.postKey(36, command: false)  // Return
        // What was sent or run is past undo: forget changes made in that app.
        changes.removeAll { $0.pid == pid }
        return ExecOutcome(ok: true, via: "return-key", postedAt: t, observed: ["app": name, "submitted": "1"])
    }

    /// Launch or activate an app by name or bundle id. Needs no screen point and
    /// no frontmost app, so it works in background mode too.
    func openApp(_ name: String) -> ExecOutcome {
        let t = clock.now()
        let running = Apps.find(name)
        // LaunchServices activation works from a background menu-bar app; a bare
        // NSRunningApplication.activate() is ignored by macOS 14+ when we are not active.
        guard let url = running?.bundleURL ?? Self.appURL(name) else {
            return ExecOutcome(ok: false, error: "app_not_found: no app named \(name)", via: "none")
        }
        running?.unhide()
        let conf = NSWorkspace.OpenConfiguration()
        conf.activates = true
        let done = DispatchSemaphore(value: 0)
        var launched: NSRunningApplication?
        var failure: Error?
        NSWorkspace.shared.openApplication(at: url, configuration: conf) { app, err in
            launched = app; failure = err; done.signal()
        }
        let appName = running?.localizedName ?? url.deletingPathExtension().lastPathComponent
        if done.wait(timeout: .now() + 10) == .timedOut {
            return ExecOutcome(ok: true, via: "launch", postedAt: t, observed: ["app": appName, "pending": "1"])
        }
        if let failure { return ExecOutcome(ok: false, error: "launch_failed: \(failure.localizedDescription)", via: "launch") }
        guard let app = launched ?? running else { return ExecOutcome(ok: true, via: "launch", postedAt: t, observed: ["app": appName]) }
        lastPID = app.processIdentifier
        // Wait briefly until it is really in front, so the next screenshot shows it.
        var front = false
        for _ in 0..<20 {
            if NSWorkspace.shared.frontmostApplication?.processIdentifier == app.processIdentifier { front = true; break }
            usleep(50_000)
        }
        if !front {
            // macOS refused our activation; /usr/bin/open asks LaunchServices, which it honours.
            let p = Process()
            p.executableURL = URL(fileURLWithPath: "/usr/bin/open")
            p.arguments = ["-a", url.path]
            try? p.run(); p.waitUntilExit()
            for _ in 0..<20 {
                if NSWorkspace.shared.frontmostApplication?.processIdentifier == app.processIdentifier { front = true; break }
                usleep(50_000)
            }
        }
        return ExecOutcome(ok: true, via: running == nil ? "launch" : "activate", postedAt: t,
                           observed: ["app": appName, "frontmost": front ? "1" : "0"])
    }

    /// An installed app's URL from a bundle id or a (case-insensitive) app name.
    static func appURL(_ name: String) -> URL? {
        let ws = NSWorkspace.shared
        if name.contains("."), !name.hasSuffix(".app"), let u = ws.urlForApplication(withBundleIdentifier: name) { return u }
        let want = name.lowercased().replacingOccurrences(of: ".app", with: "")
        let fm = FileManager.default
        let dirs = ["/Applications", "/System/Applications", "/System/Applications/Utilities", "/Applications/Utilities",
                    "/System/Volumes/Preboot/Cryptexes/App/System/Applications", NSHomeDirectory() + "/Applications"]
        for d in dirs {
            guard let items = try? fm.contentsOfDirectory(atPath: d) else { continue }
            if let hit = items.first(where: { $0.lowercased() == want + ".app" }) { return URL(fileURLWithPath: d).appendingPathComponent(hit) }
        }
        // Fuzzy: "chrome" -> "Google Chrome.app", "vs code" -> "Visual Studio Code.app" stays a miss.
        for d in dirs {
            guard let items = try? fm.contentsOfDirectory(atPath: d) else { continue }
            if let hit = items.filter({ $0.hasSuffix(".app") && $0.lowercased().contains(want) }).min(by: { $0.count < $1.count }) {
                return URL(fileURLWithPath: d).appendingPathComponent(hit)
            }
        }
        return nil
    }

    func postAll(_ evs: [OSEvent], to target: PostTarget) throws {
        do {
            for e in evs {
                try poster.post(e, to: target)
                if e.kind != .sleep { postedCount += 1 }
                // Track only events actually posted, including partial chords and drags.
                switch e.kind {
                case .keyDown:
                    if let key = e.key, !held.keys.contains(key) { held.keys.append(key) }
                case .keyUp: held.keys.removeAll { $0 == e.key }
                case .mouseDown: held.button = e.button
                case .mouseUp: held.button = nil
                default: break
                }
            }
        } catch {
            releaseAll()
            throw error
        }
    }

    func background(_ cmd: Command, planned: [OSEvent], planHeld: HeldState, cursor: CGPoint?) -> ExecOutcome {
        func fail(_ why: String) -> ExecOutcome { ExecOutcome(ok: false, error: why, via: "none", planned: planned, cursor: cursor) }

        switch cmd {
        case .say, .open, .quit, .insert, .replace, .done, .note, .taskAdd, .taskActivate, .taskDone:
            return ExecOutcome(ok: true, via: "noop", postedAt: clock.now(), planned: planned)
        case .wait(let ms):
            usleep(useconds_t(max(0, ms)) * 1000)
            return ExecOutcome(ok: true, via: "noop", postedAt: clock.now(), planned: planned)
        case .inspect:
            guard let p = cursor, let pid = targetPID(at: p) else { return fail("no_target_app") }
            let node = AXNode.application(pid: pid).element(at: p)
            return ExecOutcome(ok: true, via: "ax-read", postedAt: clock.now(), observed: node?.summary ?? [:], planned: planned, cursor: cursor)
        default:
            break
        }

        guard let pid = targetPID(at: cursor) else { return fail("no_target_app") }
        if !held.isEmpty && lastPID != pid {
            releaseAll()
            return fail("target_changed")
        }
        lastPID = pid
        let app = AXNode.application(pid: pid)
        // Without its page's elements, links can't be pressed and background mouse
        // events into web content are ignored.
        if WebPages.ask(pid) { usleep(300_000) }

        // AX first.
        switch preferAX ? cmd : .wait(ms: 0) {
        case .click(_, _, let button, let count) where button == .left && count == 1:
            if let p = cursor, Self.isChromium(pid), let under = app.covered(at: p) {
                let name = [under.title, under.label].first { !$0.isEmpty } ?? "it"
                return fail("covered: nothing was clicked, something lies on top of \"\(name)\" (a banner or a dialog). Deal with that first, then click it")
            }
            if let p = cursor, let hit = app.elementOrDeepest(at: p) {
                if let out = axClick(hit, planned: planned, cursor: p) { return out }
            }
        case .type(let text) where !Self.isChromium(pid):
            // Chromium omniboxes and web fields ignore AX-inserted text (Return then does
            // nothing), so those apps get real key events below.
            if let out = axType(text, app: app, planned: planned) { return out }
        case .press(let keys) where keys.count == 1:
            if let out = axPress(keys[0], app: app, planned: planned) { return out }
        default:
            break
        }

        // List rows, canvases and custom controls ignore events sent to a process
        // (Finder's sidebar reported "ok" and did nothing). In the app the user has
        // in front, click for real and put the pointer back.
        if let out = realClick(planned, pid: pid, cursor: cursor) { return out }

        // Fallback: events to the process; the real pointer stays put.
        let t = clock.now()
        do {
            try postAll(planned, to: .process(pid))
        } catch {
            return fail("\(error)")
        }
        var observed: [String: String] = ["pid": String(pid)]
        if let f = app.focused { observed.merge(f.summary.mapValues { $0 }, uniquingKeysWith: { a, _ in a }) }
        return ExecOutcome(ok: true, via: planned.isEmpty ? "noop" : "pid-events", postedAt: t, observed: observed, planned: planned, cursor: cursor)
    }

    /// A click or scroll through the real pointer, only where the front app is what
    /// is under that point (`pid`, from `targetPID(at:)`). nil = not possible here.
    func realClick(_ planned: [OSEvent], pid: pid_t, cursor: CGPoint?) -> ExecOutcome? {
        guard let p = cursor, planned.contains(where: { $0.kind == .mouseDown || $0.kind == .scroll }),
              targetApp == nil, frontPID() == pid, pidAt(p) == pid,
              !OwnWindows.snapshot().takingClicks.contains(where: { $0.contains(p) })
        else { return nil }
        let was = pointerLocation()
        let t = clock.now()
        do { try postAll(planned, to: .system) } catch { return nil }
        usleep(40_000)  // let the app take the click before the pointer leaves
        CGWarpMouseCursorPosition(CGPoint(x: was.x, y: was.y))
        CGAssociateMouseAndMouseCursorPosition(1)
        return ExecOutcome(ok: true, via: "pointer", postedAt: t, planned: planned, cursor: cursor)
    }

    /// The app a real click at a point would go to: another app's floating panel
    /// counts, the Dock's invisible full-screen window does not. Replaceable in tests.
    public lazy var pidAt: (CGPoint) -> pid_t? = { [ownPID] in Apps.pidAt($0, excluding: [ownPID], layers: 0..<20) }

    /// The app in front. Replaceable in tests.
    public var frontPID: () -> pid_t? = { Apps.frontmost?.processIdentifier }

    static var chromiumCache: [pid_t: Bool] = [:]
    var lastWasType = false
    /// Tandem's own recent text changes, newest last, for `undo`.
    var changes: [Change] = []
    /// Chrome, Edge, Brave, Arc, Vivaldi, Opera and Electron apps: their bundle ships a
    /// Chromium or Electron framework.
    static func isChromium(_ pid: pid_t) -> Bool {
        if let hit = chromiumCache[pid] { return hit }
        var hit = false
        if let app = NSRunningApplication(processIdentifier: pid) { hit = WebPages.flag(of: app) != nil }
        chromiumCache[pid] = hit
        return hit
    }

    /// Press a button-like element, or focus a text element.
    func axClick(_ hit: AXNode, planned: [OSEvent], cursor: CGPoint) -> ExecOutcome? {
        var node: AXNode? = hit
        for _ in 0..<4 {
            guard let n = node else { break }
            if n.isText {
                let t = clock.now()
                guard n.set(kAXFocusedAttribute, kCFBooleanTrue) else { return nil }
                lastFocused = n
                var obs = n.summary
                obs["focused"] = String(AXNode.application(pid: n.pid).focused.map { CFEqual($0.element, n.element) } ?? false)
                return ExecOutcome(ok: true, via: "ax-focus", postedAt: t, observed: obs, planned: planned, cursor: cursor)
            }
            // Chromium web links offer no AXPress (pressing reports success and does
            // nothing), and background clicks into web content are dropped. Focusing
            // the link and sending Return to the process follows it.
            if n.role == "AXLink", !n.actions.contains(kAXPressAction), Self.isChromium(n.pid) {
                let t = clock.now()
                guard n.set(kAXFocusedAttribute, kCFBooleanTrue) else { return nil }
                for e in [OSEvent(.keyDown, key: "return"), OSEvent(.keyUp, key: "return")] {
                    try? poster.post(e, to: .process(n.pid))
                }
                return ExecOutcome(ok: true, via: "ax-link", postedAt: t, observed: n.summary, planned: planned, cursor: cursor)
            }
            if AXNode.pressRoles.contains(n.role), n.actions.contains(kAXPressAction) {
                let t = clock.now()
                guard n.perform(kAXPressAction) else { return nil }
                return ExecOutcome(ok: true, via: "ax-press", postedAt: t, observed: n.summary, planned: planned, cursor: cursor)
            }
            node = n.parent
        }
        return nil
    }

    /// Insert text into the focused text element of the app.
    func axType(_ text: String, app: AXNode, planned: [OSEvent]) -> ExecOutcome? {
        let candidates = [app.focused, lastFocused].compactMap { $0 }.filter { $0.isText && $0.pid == app.pid }
        guard let field = candidates.first else { return nil }
        let before = field.value ?? ""
        let t = clock.now()
        // 1) Replace the selection (inserts at the caret, like typing).
        if field.isSettable(kAXSelectedTextAttribute), field.set(kAXSelectedTextAttribute, text as CFString) {
            let after = field.value ?? ""
            if after != before, after.contains(text) {
                var obs = field.summary
                if !field.isSecure { obs["value"] = after }
                return ExecOutcome(ok: true, via: "ax-insert", postedAt: t, observed: obs, planned: planned)
            }
        }
        // 2) Set the whole value.
        if field.isSettable(kAXValueAttribute), field.set(kAXValueAttribute, (before + text) as CFString) {
            let after = field.value ?? ""
            if after == before + text {
                var obs = field.summary
                if !field.isSecure { obs["value"] = after }
                return ExecOutcome(ok: true, via: "ax-value", postedAt: clock.now(), observed: obs, planned: planned)
            }
        }
        return nil
    }

    /// Return confirms and Escape cancels the focused element when it supports it.
    func axPress(_ key: String, app: AXNode, planned: [OSEvent]) -> ExecOutcome? {
        guard let f = app.focused else { return nil }
        let action: String
        switch key {
        case "return": action = kAXConfirmAction
        case "escape": action = kAXCancelAction
        default: return nil
        }
        guard f.actions.contains(action) else { return nil }
        let t = clock.now()
        guard f.perform(action) else { return nil }
        return ExecOutcome(ok: true, via: "ax-confirm", postedAt: t, observed: f.summary, planned: planned)
    }

    // MARK: - Stop

    /// Release every held key and button. Returns the names released
    /// (for `computer.input.nack.released`).
    @discardableResult
    public func releaseAll() -> [String] {
        let names = held.names
        guard !names.isEmpty else { return [] }
        let evs = EventPlanner.releaseAll(&held)
        switch mode {
        case .dryRun: break
        case .drive: for e in evs { try? poster.post(e, to: .system) }
        case .background:
            if let pid = lastPID { for e in evs { try? poster.post(e, to: .process(pid)) } }
        }
        return names
    }
}


/// Remembers the last app other than Tandem that was frontmost, so text
/// commands still reach the user's app when Tandem itself has been activated.
public enum TextContext {
    static let beforeChars = 2500, afterChars = 500, selectionChars = 2000, terminalChars = 3000

    /// The user's app (the frontmost one that is not Tandem), its window,
    /// and the text around the caret of its focused field. For a terminal:
    /// its last lines. Never the text of a password field.
    public static func snapshot() -> TextSnapshot? {
        _ = UserAppTracker.shared
        let own = ProcessInfo.processInfo.processIdentifier
        var pid = Executor.focusedAppPID() ?? NSWorkspace.shared.frontmostApplication?.processIdentifier
        if pid == own { pid = UserAppTracker.shared.lastPID }
        guard let pid, pid != own, let running = NSRunningApplication(processIdentifier: pid) else { return nil }
        let app = AXNode.application(pid: pid)
        var snap = TextSnapshot(app: running.localizedName ?? "the app", field: false)
        let win = app.node(kAXFocusedWindowAttribute)?.title ?? ""
        if !win.isEmpty { snap.window = String(win.prefix(200)) }
        let terminal = Executor.isTerminal(pid)
        guard let f = app.focused, !f.isSecure else { return snap }
        let isField = f.isText || f.isSettable(kAXSelectedTextAttribute)
        guard isField || terminal else { return snap }
        snap.field = true
        if terminal { snap.terminal = true }
        let n = (f.attr(kAXNumberOfCharactersAttribute) as? NSNumber)?.intValue ?? (f.value as NSString?)?.length ?? 0
        if terminal {
            let from = max(0, n - terminalChars)
            snap.before = text(of: f, CFRange(location: from, length: n - from))
            return snap
        }
        let sel = selectedRange(f) ?? CFRange(location: n, length: 0)
        let loc = min(max(0, sel.location), n), len = min(max(0, sel.length), n - loc)
        if len > 0 { snap.selection = text(of: f, CFRange(location: loc, length: min(len, selectionChars))) }
        let from = max(0, loc - beforeChars)
        if loc > from { snap.before = text(of: f, CFRange(location: from, length: loc - from)) }
        let end = loc + len
        if n > end { snap.after = text(of: f, CFRange(location: end, length: min(afterChars, n - end))) }
        return snap
    }

    static func selectedRange(_ f: AXNode) -> CFRange? {
        guard let raw = f.attr(kAXSelectedTextRangeAttribute), CFGetTypeID(raw) == AXValueGetTypeID() else { return nil }
        var c = CFRange()
        return AXValueGetValue(raw as! AXValue, .cfRange, &c) ? c : nil
    }

    /// Text in `range`: asked for by range (a terminal's whole buffer is
    /// large), else cut from the value.
    static func text(of f: AXNode, _ range: CFRange) -> String? {
        guard range.length > 0 else { return nil }
        var r = range
        if let v = AXValueCreate(.cfRange, &r) {
            var out: CFTypeRef?
            if AXUIElementCopyParameterizedAttributeValue(f.element, kAXStringForRangeParameterizedAttribute as CFString, v, &out) == .success,
               let s = out as? String { return s }
        }
        guard let value = f.value else { return nil }
        let ns = value as NSString
        let loc = min(range.location, ns.length)
        return ns.substring(with: NSRange(location: loc, length: min(range.length, ns.length - loc)))
    }
}

final class UserAppTracker {
    static let shared = UserAppTracker()
    private(set) var lastPID: pid_t?
    private var token: NSObjectProtocol?
    private init() {
        let own = ProcessInfo.processInfo.processIdentifier
        if let f = NSWorkspace.shared.frontmostApplication?.processIdentifier, f != own { lastPID = f }
        token = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main) { [weak self] n in
            guard let app = n.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication,
                  app.processIdentifier != own else { return }
            let pid = app.processIdentifier
            self?.lastPID = pid
            DispatchQueue.global(qos: .utility).async { WebPages.ask(pid) }  // its page is listed by the time you ask
        }
    }
}
