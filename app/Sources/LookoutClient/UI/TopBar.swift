import AppKit
import Combine
import SwiftUI

/// What the top bar shows and what its buttons do. The app (or the headless
/// client) sets `live` and `voice` and handles the callbacks.
public final class TopBarModel: ObservableObject {
    /// A Live session is on (typed or spoken questions go to it).
    @Published public var live = false
    /// The mic is open in the Live session.
    @Published public var voice = false
    /// With the mic open: what you say is a request (false: the wake word comes first).
    @Published public var awake = true
    @Published public var wakeName = "Computer"
    /// The mic picks up a voice or another sound right now, addressed to Tandem or not.
    @Published public var hearing = false
    /// A session is on and there is something to see. An open mic that waits for
    /// the wake word in a quiet room is not: the bar may hide.
    public var inUse: Bool { live && (!voice || awake || hearing) }
    @Published public var draft = ""
    /// Put away with the chevron: out of sight until the pointer touches the top edge.
    @Published public var tucked = false
    /// The agent Tandem is keeping an eye on in the background ("Claude"), if any.
    @Published public var watching: String?
    /// Only the watching pill is in sight, without the bar.
    @Published public internal(set) var pillOnly = false
    /// Bumped to put the caret in the text field.
    @Published public var focusTick = 0

    public var onSend: (String) -> Void = { _ in }
    public var onVoice: (Bool) -> Void = { _ in }
    public var onStop: () -> Void = {}
    public var onStopWatching: () -> Void = {}

    public init() {}

    public func send() {
        let t = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        draft = ""
        onSend(t)
    }
}

/// Fixed sizes of the bar and card.
enum TopBarMetrics {
    static let width: CGFloat = 640
    static let barHeight: CGFloat = 52
    static let margin: CGFloat = 18  // room for the shadow around the content
}

/// The bar at the top centre and the reply card under it. Always light: dark
/// text on a near-white frosted surface, whatever the system appearance.
struct TopBarRoot: View {
    @ObservedObject var bar: TopBarModel
    @ObservedObject var buddy: BuddyModel

    var body: some View {
        VStack(spacing: 8) {
            if !bar.pillOnly {
                TopBarView(bar: bar, state: buddy.state, micLevel: buddy.micLevel, hint: buddy.hint)
            }
            if let agent = bar.watching {
                WatchingPill(agent: agent) { bar.onStopWatching() }.transition(.opacity)
            }
        }
        .animation(Theme.Motion.snappy, value: bar.watching)
        .padding(TopBarMetrics.margin)
        .fixedSize()
        .environment(\.colorScheme, .light)
    }
}

/// Light frosted surface used by the bar and the card.
struct LightSurface<S: Shape>: ViewModifier {
    let shape: S
    func body(content: Content) -> some View {
        let solid = Theme.Accessibility.reduceTransparency || Theme.Accessibility.increaseContrast
            || ProcessInfo.processInfo.environment["LOOKOUT_SOLID"] == "1"
        content
            .background {
                if solid {
                    shape.fill(Color.white)
                } else {
                    shape.fill(.regularMaterial).overlay(shape.fill(Color.white.opacity(0.80)))
                }
            }
            .overlay(shape.stroke(Color.black.opacity(Theme.Accessibility.increaseContrast ? 0.35 : 0.08), lineWidth: 0.75))
            .shadow(color: .black.opacity(0.18), radius: 14, y: 6)
            .shadow(color: .black.opacity(0.08), radius: 1, y: 1)
    }
}

extension View {
    func lightSurface<S: Shape>(_ shape: S) -> some View { modifier(LightSurface(shape: shape)) }
}

struct TopBarView: View {
    @ObservedObject var bar: TopBarModel
    let state: BuddyState
    let micLevel: Double
    var hint: String? = nil
    /// Drawing a film: seconds since it began. Text fields and clocks do not work there.
    var filmed: Double? = nil
    @FocusState private var focused: Bool
    @State private var hovering = false
    static let prompt = "Ask about your screen…"

    var body: some View {
        HStack(spacing: 10) {
            if filmed != nil {
                Text(Self.prompt).font(.system(size: 18)).foregroundStyle(Color.black.opacity(0.25)).frame(maxWidth: .infinity, alignment: .leading)
            } else {
                TextField(Self.prompt, text: $bar.draft)
                    .textFieldStyle(.plain)
                    .font(.system(size: 18))
                    .foregroundStyle(Color(nsColor: NSColor(hex: 0x15171C)))
                    .focused($focused)
                    .onSubmit { bar.send(); focused = true }
                    .onExitCommand { if bar.draft.isEmpty { focused = false } else { bar.draft = "" } }
            }
            if state == .thinking {
                ThinkingDots().transition(.opacity)
            }
            if let hint {
                Text(hint).font(.system(size: 15.5, weight: .semibold)).foregroundStyle(Theme.Palette.canopy)
                    .lineLimit(1).fixedSize().transition(.opacity)
            } else if bar.voice && !bar.awake {
                Image(systemName: "moon.zzz.fill").font(.system(size: 11)).foregroundStyle(Color.black.opacity(0.35))
                Text("Say “\(bar.wakeName)”").font(.system(size: 15.5, weight: .medium)).foregroundStyle(Color.black.opacity(0.45))
                    .lineLimit(1).fixedSize()
            } else if bar.voice {
                Waveform(level: micLevel, filmed: filmed)
                Text("Listening").font(.system(size: 15.5, weight: .medium)).foregroundStyle(Color.black.opacity(0.55))
            }
            if !bar.draft.isEmpty {
                RoundButton(symbol: "arrow.up", fill: Theme.Palette.canopy, help: "Send") { bar.send() }
            } else if !bar.voice {
                RoundButton(symbol: "mic.fill", fill: Theme.Palette.canopy, help: "Listen continuously") { bar.onVoice(true) }
            }
            if bar.live {
                StopButton(help: "Stop") { bar.onStop() }
            }
            if hovering && !bar.live {
                Button { focused = false; bar.tucked = true } label: {
                    Image(systemName: "chevron.up").font(.system(size: 10, weight: .bold)).foregroundStyle(Color.black.opacity(0.4))
                        .frame(width: 18, height: 18)
                }
                .buttonStyle(.plain)
                .help("Hide until you move the pointer to the top edge")
                .accessibilityLabel("Hide the bar")
            }
        }
        .padding(.leading, 18)
        .padding(.trailing, 8)
        .frame(width: TopBarMetrics.width, height: TopBarMetrics.barHeight)
        .lightSurface(Capsule())
        .onHover { hovering = $0 }
        .animation(Theme.Motion.snappy, value: bar.voice)
        .animation(Theme.Motion.snappy, value: bar.awake)
        .animation(Theme.Motion.snappy, value: hint)
        .animation(Theme.Motion.snappy, value: bar.live)
        .animation(Theme.Motion.snappy, value: bar.draft.isEmpty)
        .onChange(of: bar.focusTick) { focused = true }
    }
}

struct RoundButton: View {
    let symbol: String
    let fill: Color
    let help: String
    let action: () -> Void
    var body: some View {
        Button(action: action) {
            Image(systemName: symbol).font(.system(size: 13, weight: .bold)).foregroundStyle(.white)
                .frame(width: 30, height: 30)
                .background(Circle().fill(fill))
        }
        .buttonStyle(.plain)
        .help(help)
        .accessibilityLabel(help)
    }
}

struct StopButton: View {
    let help: String
    let action: () -> Void
    var body: some View {
        Button(action: action) {
            RoundedRectangle(cornerRadius: 2.5).fill(.white).frame(width: 10, height: 10)
                .frame(width: 30, height: 30)
                .background(Circle().fill(Color(nsColor: NSColor(hex: 0x15171C))))
        }
        .buttonStyle(.plain)
        .help(help)
        .accessibilityLabel(help)
    }
}

/// Five bars that follow the mic level.
struct Waveform: View {
    let level: Double
    var filmed: Double? = nil
    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 30)) { ctx in
            let t = filmed ?? ctx.date.timeIntervalSinceReferenceDate
            HStack(spacing: 2.5) {
                ForEach(0..<5, id: \.self) { i in
                    let wobble = 0.5 + 0.5 * sin(t * 9 + Double(i) * 1.3)
                    let h = 4 + 16 * min(1, level * 1.6) * (0.45 + 0.55 * wobble)
                    Capsule().fill(Theme.Palette.canopy).frame(width: 3, height: h)
                }
            }
            .frame(height: 20)
        }
    }
}

struct ThinkingDots: View {
    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 30)) { ctx in
            let t = ctx.date.timeIntervalSinceReferenceDate
            HStack(spacing: 4) {
                ForEach(0..<3, id: \.self) { i in
                    Circle().fill(Theme.Palette.sky)
                        .frame(width: 6, height: 6)
                        .opacity(0.3 + 0.7 * max(0, sin(t * 5 - Double(i) * 0.7)))
                }
            }
        }
        .accessibilityLabel("Thinking")
    }
}

enum ReplyMetrics {
    static let width: CGFloat = 460
    static let edge: CGFloat = 16  // gap from the right edge of the screen
}

/// The reply: one sentence at a time in a small bubble, and under the pointer
/// the whole conversation (question, full answer, copy). Lives in its own panel
/// at the middle of the right edge.
struct ReplyRoot: View {
    @ObservedObject var buddy: BuddyModel
    let maxHeight: CGFloat
    static let questionHeight: CGFloat = 146
    /// Fixed, so the panel does not resize while the bubble types.
    static let playingSize = CGSize(width: ReplyBubble.size.width, height: questionHeight + ReplyBubble.size.height)

    var body: some View {
        ZStack {
            if let r = buddy.reply {
                if r.hoverStart != nil {
                    ReplyCard(reply: r, maxHeight: maxHeight, onClose: { buddy.dismissReply() })
                        .padding(TopBarMetrics.margin)
                } else {
                    playing(r)
                }
            }
        }
        .fixedSize()
        .environment(\.colorScheme, .light)
    }

    func playing(_ r: BuddyModel.Reply) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            ZStack(alignment: .bottomLeading) {
                Color.clear
                if let q = r.question, !q.isEmpty {
                    Text(q)
                        .font(.system(size: 17))
                        .lineLimit(4)
                        .foregroundStyle(.white)
                        .modifier(WrapWidth(max: BubbleLayout.maxWidth - 26))
                        .padding(.horizontal, 13).padding(.vertical, 8)
                        .background(MessageShape(mine: true).fill(Theme.Palette.canopy))
                        .opacity(buddy.player.onFirst ? 1 : 0)
                        .animation(.easeOut(duration: 0.2), value: buddy.player.onFirst)
                }
            }
            .padding(.leading, ReplyBubble.inset)
            .padding(.bottom, -ReplyBubble.inset + 8)
            .frame(width: Self.playingSize.width, height: Self.questionHeight)
            ReplyBubble(player: buddy.player, time: buddy.pose.time)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(r.answer)
    }
}

/// Sizes text to its natural width up to `max`, wrapping beyond it: a chat
/// bubble hugs a short line and wraps a long one, even when the enclosing panel
/// asks for its ideal (unconstrained) size.
struct CapWidth: Layout {
    let max: CGFloat
    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard let v = subviews.first else { return .zero }
        let w = Swift.min(v.sizeThatFits(.unspecified).width, max, proposal.width ?? .infinity)
        return v.sizeThatFits(ProposedViewSize(width: w, height: nil))
    }
    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        subviews.first?.place(at: bounds.origin, proposal: ProposedViewSize(width: bounds.width, height: bounds.height))
    }
}

struct WrapWidth: ViewModifier {
    let max: CGFloat
    func body(content: Content) -> some View { CapWidth(max: max) { content } }
}

struct ReplyCard: View {
    let reply: BuddyModel.Reply
    let maxHeight: CGFloat
    let onClose: () -> Void
    /// Hover comes from the controller's pointer poll (see `replyHoverCheck`).
    var hovering: Bool { reply.hoverStart != nil }
    @State private var copied = false

    func copyAnswer() {
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(reply.answer, forType: .string)
        copied = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { copied = false }
    }

    static let ink = Color(nsColor: NSColor(hex: 0x1F2126))

    var answerText: Text {
        let opts = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        return Text((try? AttributedString(markdown: reply.answer, options: opts)) ?? AttributedString(reply.answer))
    }

    var content: some View {
        VStack(alignment: .trailing, spacing: 6) {
            if let q = reply.question, !q.isEmpty {
                Text(q)
                    .font(.system(size: 17))
                    .foregroundStyle(.white)
                    .modifier(WrapWidth(max: ReplyMetrics.width * 0.8 - 26))
                    .padding(.horizontal, 13).padding(.vertical, 8)
                    .background(MessageShape(mine: true).fill(Theme.Palette.canopy))
            }
            Group {
                if reply.answer.isEmpty {
                    ThinkingDots().padding(.vertical, 5).padding(.horizontal, 2)
                } else {
                    answerText
                        .font(.system(size: 18))
                        .lineSpacing(3)
                        .foregroundStyle(Self.ink)
                        .textSelection(.enabled)
                        .modifier(WrapWidth(max: ReplyMetrics.width - 28))
                }
            }
            .padding(.horizontal, 14).padding(.vertical, 10)
            .background(MessageSurface())
            .overlay(alignment: .bottomTrailing) {
                if hovering && !reply.answer.isEmpty {
                    Button(action: copyAnswer) {
                        Image(systemName: copied ? "checkmark" : "doc.on.doc")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(copied ? Theme.Palette.canopy : Color.black.opacity(0.6))
                            .frame(width: 22, height: 22)
                            .background(Circle().fill(.regularMaterial))
                            .overlay(Circle().stroke(Color.black.opacity(0.1), lineWidth: 0.5))
                            .contentShape(Circle())
                    }
                    .buttonStyle(.plain)
                    .offset(x: 6, y: 8)
                    .help(copied ? "Copied" : "Copy reply")
                    .accessibilityLabel("Copy reply")
                    .transition(.opacity)
                }
            }
        }
        .padding(.top, 2)
    }

    var body: some View {
        ViewThatFits(in: .vertical) {
            content
            ScrollView(.vertical) { content.padding(.vertical, 4) }.scrollIndicators(.never).frame(height: maxHeight)
        }
        .frame(maxHeight: maxHeight)
        .overlay(alignment: .topLeading) {
            if hovering {
                Button(action: onClose) {
                    Image(systemName: "xmark").font(.system(size: 9, weight: .bold)).foregroundStyle(Color.black.opacity(0.6))
                        .frame(width: 20, height: 20)
                        .background(Circle().fill(.regularMaterial))
                        .overlay(Circle().stroke(Color.black.opacity(0.1), lineWidth: 0.5))
                }
                .buttonStyle(.plain)
                .offset(x: -8, y: -8)
                .help("Close")
                .transition(.opacity)
            }
        }
        .animation(Theme.Motion.snappy, value: hovering)
        .accessibilityElement(children: .combine)
    }
}

/// A rounded message bubble with a flatter corner on the speaker's side.
struct MessageShape: Shape {
    var mine: Bool
    func path(in rect: CGRect) -> Path {
        let big: CGFloat = 18, small: CGFloat = 6
        return UnevenRoundedRectangle(
            topLeadingRadius: big,
            bottomLeadingRadius: mine ? big : small,
            bottomTrailingRadius: mine ? small : big,
            topTrailingRadius: big,
            style: .continuous
        ).path(in: rect)
    }
}

/// The answer bubble: light frosted glass with a crisp hairline edge.
struct MessageSurface: View {
    var body: some View {
        let solid = Theme.Accessibility.reduceTransparency || Theme.Accessibility.increaseContrast
            || ProcessInfo.processInfo.environment["LOOKOUT_SOLID"] == "1"
        let shape = MessageShape(mine: false)
        ZStack {
            if solid {
                shape.fill(Color.white)
            } else {
                shape.fill(.regularMaterial)
                shape.fill(Color.white.opacity(0.82))
            }
        }
        .overlay(shape.stroke(Color.black.opacity(Theme.Accessibility.increaseContrast ? 0.35 : 0.09), lineWidth: 0.5))
        .shadow(color: .black.opacity(0.14), radius: 10, y: 4)
        .shadow(color: .black.opacity(0.06), radius: 1, y: 0.5)
    }
}

/// "Watching Claude · Stop": shown for as long as Tandem follows an agent's work.
struct WatchingPill: View {
    let agent: String
    let onStop: () -> Void
    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: "binoculars.fill").font(.system(size: 11, weight: .semibold)).foregroundStyle(Theme.Palette.canopy)
            Text("Watching \(agent)").font(.system(size: 15.5, weight: .medium)).foregroundStyle(Color(nsColor: NSColor(hex: 0x15171C)))
            Button(action: onStop) {
                Text("Stop").font(.system(size: 14, weight: .semibold)).foregroundStyle(.white)
                    .padding(.horizontal, 11).frame(height: 25)
                    .background(Capsule().fill(Color(nsColor: NSColor(hex: 0x15171C))))
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Stop watching \(agent)")
        }
        .padding(.leading, 12).padding(.trailing, 5)
        .frame(height: 32)
        .lightSurface(Capsule())
    }
}

/// A panel that can take typing without activating Tandem (like Spotlight).
final class TopBarPanel: NSPanel {
    init() {
        super.init(contentRect: NSRect(x: 0, y: 0, width: 600, height: 90),
                   styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        isOpaque = false
        backgroundColor = .clear
        hasShadow = false
        isReleasedWhenClosed = false
        hidesOnDeactivate = false
        isFloatingPanel = true
        level = .statusBar  // after isFloatingPanel, which sets a lower one
        becomesKeyOnlyIfNeeded = true
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        sharingType = .none
        isMovableByWindowBackground = false
    }
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

/// Owns the top bar panel: keeps it at the top centre of the screen with the
/// pointer, on every Space, sized to its content.
public final class TopBarController {
    public let bar: TopBarModel
    let buddy: BuddyModel
    var panel: TopBarPanel?
    var host: NSHostingView<TopBarRoot>?
    var replyPanel: TopBarPanel?
    var replyHost: NSHostingView<ReplyRoot>?
    var timer: Timer?
    var screenID: CGDirectDisplayID?
    var cancellables: Set<AnyCancellable> = []
    /// Keep the bar out of sight until the pointer touches the top edge above it,
    /// Tandem is in use or hears something, or the user is typing.
    public var autoHide = true { didSet { revealCheck() } }
    var revealed = true
    var lastWanted: Double = 0
    /// The sentence bubble in screen coordinates; null when there is none.
    var bubbleOnScreen: NSRect = .null

    public init(bar: TopBarModel = TopBarModel(), buddy: BuddyModel) {
        self.bar = bar
        self.buddy = buddy
    }

    public var windowNumber: Int? { panel?.windowNumber }
    public var replyWindowNumber: Int? { replyPanel?.windowNumber }

    public func show() {
        if panel == nil {
            let p = TopBarPanel()
            panel = p
            replyPanel = TopBarPanel()
            buddy.cardMode = true
            // Re-fit whenever what is shown changes.
            buddy.objectWillChange.merge(with: bar.objectWillChange)
                .debounce(for: .milliseconds(10), scheduler: RunLoop.main)
                .sink { [weak self] in self?.layout() }
                .store(in: &cancellables)
        }
        place(force: true)
        panel?.orderFrontRegardless()
        replyPanel?.orderFrontRegardless()
        timer?.invalidate()
        let t = Timer(timeInterval: 0.1, repeats: true) { [weak self] _ in
            self?.place(force: false)
            self?.revealCheck()
            self?.replyHoverCheck()
        }
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    public func hide() {
        timer?.invalidate()
        timer = nil
        panel?.orderOut(nil)
        replyPanel?.orderOut(nil)
        buddy.cardMode = false
    }

    public func setVisibleToCapture(_ on: Bool) {
        panel?.sharingType = on ? .readOnly : .none
        replyPanel?.sharingType = on ? .readOnly : .none
    }

    /// The reply stays while the pointer is over it; its time runs on once the
    /// pointer leaves. Polled, because hover events are unreliable in a panel
    /// that is not key.
    func replyHoverCheck() {
        guard let rp = replyPanel, let r = buddy.reply else { bubbleOnScreen = .null; return }
        let m = NSEvent.mouseLocation
        let hovering = r.hoverStart != nil
        if !hovering {
            let b = ReplyBubble.frame(buddy.player)
            bubbleOnScreen = b.isNull ? .null : NSRect(x: rp.frame.minX + b.minX, y: rp.frame.minY + ReplyBubble.size.height - b.maxY,
                                                       width: b.width, height: b.height)
        }
        // The card may not cover the bubble it opened from, so both count.
        let inside = bubbleOnScreen.contains(m)
            || (hovering && rp.frame.insetBy(dx: TopBarMetrics.margin, dy: TopBarMetrics.margin).contains(m))
        if inside != hovering { buddy.hoverReply(inside) }
    }

    /// Put the caret in the text field (the panel becomes key without activating Tandem).
    public func focus() {
        bar.tucked = false
        panel?.makeKeyAndOrderFront(nil)
        revealCheck()
        bar.focusTick += 1
    }

    /// The pointer touches the top edge above the bar.
    func atTopEdge() -> Bool {
        guard let screen = currentScreen() else { return false }
        let m = NSEvent.mouseLocation
        return abs(m.x - screen.frame.midX) < TopBarMetrics.width / 2 + 40 && m.y >= screen.visibleFrame.maxY - 6
    }

    /// Whether the bar should be in sight now.
    func wantsReveal() -> Bool {
        guard let panel else { return true }
        if bar.tucked { return bar.inUse || atTopEdge() }
        if !autoHide || bar.inUse || buddy.hint != nil || panel.isKeyWindow || !bar.draft.isEmpty { return true }
        if revealed, !bar.pillOnly, NSMouseInRect(NSEvent.mouseLocation, panel.frame.insetBy(dx: -24, dy: -24), false) { return true }
        return atTopEdge()
    }

    func revealCheck() {
        guard let panel else { return }
        let now = ProcessInfo.processInfo.systemUptime
        let want = wantsReveal()
        if want {
            lastWanted = now
            if bar.tucked { bar.tucked = false }
        } else if bar.tucked {
            lastWanted = 0
            if panel.isKeyWindow { panel.resignKey() }
        }
        // Show at once; hide after a short grace so a pass over the edge does not flicker,
        // and with the mic open after a longer one so it does not blink between sentences.
        let showBar = want || now - lastWanted < (bar.voice ? 2.5 : 0.7)
        let pillOnly = !showBar && bar.watching != nil
        // While it fades out the content stays as it is.
        if (showBar || pillOnly), bar.pillOnly != pillOnly { bar.pillOnly = pillOnly }
        let show = showBar || pillOnly
        guard show != revealed else { return }
        revealed = show
        panel.ignoresMouseEvents = !show
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = show ? 0.15 : 0.3
            panel.animator().alphaValue = show ? 1 : 0
        }
    }

    func currentScreen() -> NSScreen? {
        let m = NSEvent.mouseLocation
        return NSScreen.screens.first { NSMouseInRect(m, $0.frame, false) } ?? NSScreen.main
    }

    func place(force: Bool) {
        guard let panel, let screen = currentScreen() else { return }
        let id = (screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.uint32Value
        // Stay put while the user types; follow the pointer to another screen otherwise.
        if !force, id == screenID { return }
        if !force, panel.isKeyWindow, !bar.draft.isEmpty { return }
        screenID = id
        let root = TopBarRoot(bar: bar, buddy: buddy)
        if let host { host.rootView = root } else {
            let h = NSHostingView(rootView: root)
            h.sizingOptions = [.intrinsicContentSize]
            panel.contentView = h
            host = h
        }
        let replyRoot = ReplyRoot(buddy: buddy, maxHeight: (screen.visibleFrame.height * 0.7).rounded())
        if let replyHost { replyHost.rootView = replyRoot } else if let rp = replyPanel {
            let h = NSHostingView(rootView: replyRoot)
            h.sizingOptions = [.intrinsicContentSize]
            rp.contentView = h
            replyHost = h
        }
        layout()
    }

    func layout() {
        guard let panel, let host, let screen = NSScreen.screens.first(where: {
            ($0.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.uint32Value == screenID
        }) ?? currentScreen() else { return }
        let size = host.fittingSize
        let top = screen.visibleFrame.maxY + TopBarMetrics.margin - 6
        let frame = NSRect(x: (screen.frame.midX - size.width / 2).rounded(), y: (top - size.height).rounded(),
                           width: size.width, height: size.height)
        if panel.frame != frame { panel.setFrame(frame, display: true) }

        // The reply: by the right edge. The sentence bubble keeps its left edge and
        // first line in place; the full card is vertically centred.
        if let rp = replyPanel, let rh = replyHost {
            let vf = screen.visibleFrame
            let hovering = buddy.reply?.hoverStart != nil
            let rs = hovering ? rh.fittingSize : ReplyRoot.playingSize
            let left = vf.maxX - ReplyRoot.playingSize.width
            let right = vf.maxX - rs.width + TopBarMetrics.margin - ReplyMetrics.edge
            let firstLine = ReplyBubble.size.height - ReplyBubble.inset - BubbleLayout.oneLine / 2
            let rf = NSRect(x: min(left, right).rounded(), y: (vf.midY - (hovering ? rs.height / 2 : firstLine)).rounded(),
                            width: rs.width, height: rs.height)
            if rp.frame != rf { rp.setFrame(rf, display: true) }
            rp.ignoresMouseEvents = !hovering
        }
    }
}
