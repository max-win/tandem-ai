import AppKit
import SwiftUI

/// Transparent panel covering one screen at screen-saver level. Click-through
/// everywhere except over a pill (stop, cancel, now): `OverlayController`
/// turns mouse events on only while the pointer is over one. Never activates
/// Tandem. `sharingType = .none` keeps it out of ScreenCaptureKit unless the
/// user lets the model see Tandem.
final class OverlayPanel: NSPanel {
    let displayID: CGDirectDisplayID

    init(screen: NSScreen, displayID: CGDirectDisplayID) {
        self.displayID = displayID
        super.init(contentRect: screen.frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        level = .screenSaver
        isOpaque = false
        backgroundColor = .clear
        hasShadow = false
        ignoresMouseEvents = true
        isReleasedWhenClosed = false
        hidesOnDeactivate = false
        becomesKeyOnlyIfNeeded = true
        collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        sharingType = .none
        setFrame(screen.frame, display: false)
    }
    /// Drive mode lets clicks through this window only while it ignores mouse events.
    override var ignoresMouseEvents: Bool {
        didSet { OwnWindows.set(windowNumber, ignoresMouseEvents: ignoresMouseEvents) }
    }
    override var canBecomeKey: Bool { true }  // Return / Esc on the confirmation pill
    override var canBecomeMain: Bool { false }
}

struct PillFrameKey: PreferenceKey {
    static var defaultValue: CGRect = .null
    static func reduce(value: inout CGRect, nextValue: () -> CGRect) {
        let n = nextValue()
        if !n.isNull { value = n }
    }
}

/// Everything drawn on one screen: ink, trail, ripple, buddy, bubble, pill.
struct OverlayRootView: View {
    @ObservedObject var model: BuddyModel
    /// Quartz origin of this screen (global points, top-left).
    let origin: CGPoint
    let size: CGSize

    func local(_ p: CGPoint) -> CGPoint { CGPoint(x: p.x - origin.x, y: p.y - origin.y) }

    var body: some View {
        let pose = model.pose
        let tip = local(pose.tip)
        let center = CGPoint(x: tip.x + Theme.Buddy.tipToCenter.width, y: tip.y + Theme.Buddy.tipToCenter.height)
        let onThisScreen = CGRect(origin: .zero, size: size).insetBy(dx: -60, dy: -60).contains(tip)
        ZStack(alignment: .topLeading) {
            Color.clear
            ForEach(model.ink) { i in
                if i.shape == "mark" { MarkView(mark: .init(rect: i.rect), origin: origin, size: size, time: pose.time) }
                else { InkView(ink: i, origin: origin) }
            }
            if let g = model.guide, !model.guideHidden { MarkView(mark: g, origin: origin, size: size, time: pose.time) }
            if !pose.trail.isEmpty && !Theme.Motion.reduce {
                Canvas { ctx, _ in
                    for d in pose.trail {
                        let p = local(d.point)
                        ctx.fill(Path(ellipseIn: CGRect(x: p.x - d.size / 2, y: p.y - d.size / 2, width: d.size, height: d.size)),
                                 with: .color(Theme.Palette.canopy.opacity(d.alpha)))
                    }
                }
                .allowsHitTesting(false)
            }
            if let r = model.ripple {
                let k = (pose.time - r.time) / 0.6
                Circle().stroke(Theme.Palette.canopy, lineWidth: 2)
                    .frame(width: 26, height: 26)
                    .scaleEffect(0.4 + 1.2 * k)
                    .opacity(max(0, 0.7 * (1 - k)))
                    .position(local(r.point))
                    .allowsHitTesting(false)
            }
            if model.visible && onThisScreen {
                BuddyView(state: model.state, burst: model.burstStart.map { pose.time - $0 })
                    .opacity(model.buddyShown ? 1 : 0)
                    .animation(.easeOut(duration: 0.25), value: model.buddyShown)
                    .scaleEffect(pose.scale, anchor: UnitPoint(x: 3 / 28, y: 3 / 28))
                    .rotationEffect(.degrees(pose.tilt), anchor: UnitPoint(x: 3 / 28, y: 3 / 28))
                    .position(x: tip.x - 3 + 14 + pose.shake, y: tip.y - 3 + 14)
                    .allowsHitTesting(false)
                if let b = model.bubble {
                    let flip = center.x + 24 + 240 > size.width
                    let w: CGFloat = 340
                    // Tail tip sits 16 pt from the body centre (bubble edge 24 pt).
                    let x = flip ? center.x - 16 - w / 2 : center.x + 16 + w / 2
                    SpeechBubble(bubble: b, time: pose.time, tailOnLeft: !flip)
                        .environment(\.colorScheme, .light)
                        .frame(width: w, alignment: flip ? .trailing : .leading)
                        .fixedSize(horizontal: false, vertical: true)
                        .position(x: x, y: center.y)
                        .allowsHitTesting(false)
                }
                // Pill: centred on the body centre, its centre 22 pt + half height below it.
                PillContent(model: model, time: pose.time)
                    .background(GeometryReader { g in
                        Color.clear.preference(key: PillFrameKey.self, value: g.frame(in: .named("overlay")))
                    })
                    .frame(width: 600, height: 60)
                    .position(x: center.x, y: center.y + Theme.Buddy.pillGap + 15)
            }
        }
        .coordinateSpace(name: "overlay")
        .frame(width: size.width, height: size.height)
        .onPreferenceChange(PillFrameKey.self) { r in
            model.pillRect = r.isNull ? nil : r.offsetBy(dx: origin.x, dy: origin.y)
        }
        .accessibilityHidden(model.confirm == nil)
    }
}

/// Where the pieces of a mark go on one screen (local points).
struct MarkLayout: Equatable {
    static let gap: CGFloat = 34, labelWidth: CGFloat = 310, labelHeight: CGFloat = 50
    let box: CGRect
    /// The words and the arrow are under the box, or above it near the bottom edge.
    let below: Bool
    let arrowX: CGFloat
    let label: CGRect

    init(rect: CGRect, screen: CGSize) {
        let all = CGRect(origin: .zero, size: screen)
        let b = rect.insetBy(dx: -5, dy: -5).intersection(all.insetBy(dx: 2, dy: 2))
        box = b.isNull ? rect : b
        below = box.maxY + Self.gap + Self.labelHeight + 8 < screen.height
        arrowX = min(max(box.midX, 20), screen.width - 20)
        let x = min(max(arrowX - Self.labelWidth / 2, 12), max(12, screen.width - Self.labelWidth - 12))
        label = CGRect(x: x, y: below ? box.maxY + Self.gap : max(4, box.minY - Self.gap - Self.labelHeight),
                       width: Self.labelWidth, height: Self.labelHeight)
    }
}

/// A box around one element with an arrow to it, and for a walkthrough the
/// step's number and what to do.
struct MarkView: View {
    let mark: BuddyModel.Mark
    let origin: CGPoint
    let size: CGSize
    let time: Double

    var body: some View {
        let rect = mark.rect.offsetBy(dx: -origin.x, dy: -origin.y)
        if CGRect(origin: .zero, size: size).intersects(rect) {
            let to = mark.to.map { CGPoint(x: $0.x - origin.x, y: $0.y - origin.y) }
            // For a drag the words stand where it ends, so they do not cover what to pick up.
            let l = MarkLayout(rect: rect, screen: size)
            let w = to.map { MarkLayout(rect: CGRect(x: $0.x - 8, y: $0.y - 8, width: 16, height: 16), screen: size) } ?? l
            let nudge = Theme.Motion.reduce ? 0 : 3 * CGFloat(sin(time * 4))
            ZStack(alignment: .topLeading) {
                RoundedRectangle(cornerRadius: 8).stroke(.white.opacity(0.9), lineWidth: 5)
                    .frame(width: l.box.width, height: l.box.height).position(x: l.box.midX, y: l.box.midY)
                RoundedRectangle(cornerRadius: 8).stroke(Theme.Palette.canopy, lineWidth: 3)
                    .frame(width: l.box.width, height: l.box.height).position(x: l.box.midX, y: l.box.midY)
                if let to { DragLine(from: CGPoint(x: l.box.midX, y: l.box.midY), to: to, time: time) }
                else { Image(systemName: l.below ? "arrow.up" : "arrow.down")
                    .font(.system(size: 22, weight: .heavy)).foregroundStyle(Theme.Palette.canopy)
                    .shadow(color: .white, radius: 1.5)
                    .position(x: l.arrowX, y: (l.below ? l.box.maxY + 18 : l.box.minY - 18) + nudge) }
                if let text = mark.text {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        if let n = mark.step {
                            Text("\(n)").font(.system(size: 16, weight: .bold)).foregroundStyle(Theme.Palette.canopyDeep)
                                .frame(minWidth: 24, minHeight: 24).background(Circle().fill(.white))
                        }
                        Text(text).font(.system(size: 16, weight: .semibold)).foregroundStyle(.white).lineLimit(3)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.horizontal, 12).padding(.vertical, 8)
                    .background(RoundedRectangle(cornerRadius: 12).fill(Theme.Palette.canopyDeep))
                    .shadow(color: .black.opacity(0.25), radius: 6, y: 2)
                    .frame(width: w.label.width, height: 140, alignment: w.below ? .top : .bottom)
                    .position(x: w.label.midX, y: w.below ? w.label.minY + 70 : w.label.maxY - 70)
                }
            }
            .frame(width: size.width, height: size.height, alignment: .topLeading)
            .allowsHitTesting(false)
        }
    }
}

/// From what to pick up to where to drop it, with a dot that travels along.
struct DragLine: View {
    let from: CGPoint, to: CGPoint, time: Double
    var body: some View {
        Canvas { ctx, _ in
            var line = Path()
            line.move(to: from)
            line.addLine(to: to)
            ctx.stroke(line, with: .color(.white.opacity(0.9)), style: StrokeStyle(lineWidth: 6, lineCap: .round))
            ctx.stroke(line, with: .color(Theme.Palette.canopy), style: StrokeStyle(lineWidth: 3, lineCap: .round, dash: [8, 7]))
            let a = atan2(to.y - from.y, to.x - from.x)
            var head = Path()
            head.move(to: to)
            for s in [2.6, -2.6] { head.addLine(to: CGPoint(x: to.x + 18 * cos(a + s), y: to.y + 18 * sin(a + s))) }
            head.closeSubpath()
            ctx.fill(head, with: .color(Theme.Palette.canopy))
            ctx.stroke(head, with: .color(.white), lineWidth: 1.5)
            if !Theme.Motion.reduce {
                let k = (time / 1.6).truncatingRemainder(dividingBy: 1)
                let p = CGPoint(x: from.x + (to.x - from.x) * k, y: from.y + (to.y - from.y) * k)
                ctx.fill(Path(ellipseIn: CGRect(x: p.x - 7, y: p.y - 7, width: 14, height: 14)), with: .color(Theme.Palette.canopy))
                ctx.stroke(Path(ellipseIn: CGRect(x: p.x - 7, y: p.y - 7, width: 14, height: 14)), with: .color(.white), lineWidth: 2)
            }
        }
    }
}

struct InkView: View {
    let ink: BuddyModel.Ink
    let origin: CGPoint
    var body: some View {
        let r = ink.rect.offsetBy(dx: -origin.x, dy: -origin.y)
        Group {
            switch ink.shape {
            case "circle":
                Circle().stroke(ink.color, lineWidth: 2.5).frame(width: r.width, height: r.height)
            case "text":
                Text(ink.text ?? "").font(Theme.Typography.headline).foregroundStyle(ink.color)
            default:
                RoundedRectangle(cornerRadius: 6).stroke(ink.color, style: StrokeStyle(lineWidth: 2, dash: [6, 4]))
                    .frame(width: r.width, height: r.height)
            }
        }
        .position(x: r.midX, y: r.midY)
        .allowsHitTesting(false)
    }
}

/// Confirmation pill when a confirm is pending, else the label pill.
struct PillContent: View {
    @ObservedObject var model: BuddyModel
    let time: Double
    var body: some View {
        Group {
            if let c = model.confirm {
                ConfirmPill(summary: c.summary, remaining: c.remaining(at: time), total: c.total, hovering: c.hoverStart != nil,
                            onApprove: { model.answerConfirm(true) }, onCancel: { model.answerConfirm(false) })
                    .onHover { model.hoverConfirm($0) }
            } else if model.state != .idle && !model.labelText.isEmpty && !model.cardMode {  // the top bar shows state
                LabelPill(state: model.state, text: model.labelText, time: time, onStop: { model.onStop?() })
            }
        }
        .animation(Theme.Motion.snappy, value: model.state)
    }
}

/// Owns the overlay windows and steps the model at 60 Hz.
public final class OverlayController {
    public let model: BuddyModel
    var panels: [OverlayPanel] = []
    var timer: Timer?
    var observer: NSObjectProtocol?

    public init(model: BuddyModel = BuddyModel()) {
        self.model = model
    }

    public func show() {
        rebuild()
        timer?.invalidate()
        let t = Timer(timeInterval: 1.0 / 60, repeats: true) { [weak self] _ in self?.step() }
        RunLoop.main.add(t, forMode: .common)
        timer = t
        if observer == nil {
            observer = NotificationCenter.default.addObserver(
                forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
            ) { [weak self] _ in self?.rebuild() }
        }
    }

    public func hide() {
        timer?.invalidate()
        timer = nil
        panels.forEach { $0.orderOut(nil) }
        OwnWindows.setTakingClicks([])
    }

    /// Let the model see Tandem: include the overlay in screen capture.
    public func setVisibleToCapture(_ on: Bool) {
        visibleToCapture = on
        panels.forEach { $0.sharingType = on ? .readOnly : .none }
    }

    /// True when the user lets the model see Tandem: then anything on the
    /// pill can reach the model through a frame.
    public private(set) var visibleToCapture = false

    /// Window numbers to exclude from capture by id (belt and braces).
    public var windowNumbers: [Int] { panels.map(\.windowNumber) }

    func rebuild() {
        for p in panels {
            p.orderOut(nil)
            OwnWindows.set(p.windowNumber, ignoresMouseEvents: false)  // the number may go to another window of ours
        }
        panels = NSScreen.screens.map { screen in
            let id = (screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.uint32Value ?? CGMainDisplayID()
            let p = OverlayPanel(screen: screen, displayID: id)
            let b = CGDisplayBounds(id)
            let host = NSHostingView(rootView: OverlayRootView(model: model, origin: b.origin, size: b.size))
            p.contentView = host
            p.orderFrontRegardless()
            OwnWindows.set(p.windowNumber, ignoresMouseEvents: p.ignoresMouseEvents)
            return p
        }
    }

    func step() {
        let pointer = Displays.pointer
        model.advance(pointer: pointer)
        // Clicks pass through except over a pill.
        let pill = model.pillRect?.insetBy(dx: -2, dy: -2)
        // The pill takes clicks once the pointer reaches it, so drive mode
        // treats it as a window on top even while the panel lets clicks through.
        OwnWindows.setTakingClicks(pill.map { [$0] } ?? [])
        let overPill = pill?.contains(pointer) ?? false
        for p in panels where p.ignoresMouseEvents == overPill {
            p.ignoresMouseEvents = !overPill
        }
    }
}
