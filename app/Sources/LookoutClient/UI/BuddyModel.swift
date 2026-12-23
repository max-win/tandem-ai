import AppKit
import Combine
import QuartzCore
import SwiftUI

/// State of the companion and everything around it (label pill, bubble,
/// confirmation pill, ink). Positions are Quartz global points. Advanced at
/// 60 Hz by `OverlayController`; views read `pose` and the published fields.
public final class BuddyModel: ObservableObject {
    public struct Pose: Equatable {
        public var tip: CGPoint = .zero
        public var tilt: Double = 0
        public var scale: Double = 1
        public var trail: [TrailDot] = []
        public var shake: CGFloat = 0
        public var time: Double = 0
    }

    public struct TrailDot: Equatable, Identifiable {
        public var id: Int
        public var point: CGPoint
        public var size: CGFloat
        public var alpha: Double
    }

    public struct Bubble: Equatable {
        public enum Style: Equatable { case transcript, say }
        public var text: String
        public var style: Style
        public var start: Double
        /// Characters visible at `time` (type-on 22 ms per char, capped 0.9 s).
        public func visible(at time: Double) -> Int {
            guard style == .say else { return text.count }
            let per = min(0.022, 0.9 / Double(max(1, text.count)))
            return max(0, min(text.count, Int((time - start) / per)))
        }
        public func expired(at time: Double) -> Bool {
            guard style == .say else { return false }
            let typed = min(0.9, 0.022 * Double(text.count))
            let words = Double(text.split(separator: " ").count)
            return time > start + typed + 3 + 0.04 * words + Theme.Duration.slow
        }
        public func opacity(at time: Double) -> Double {
            guard style == .say else { return 1 }
            let typed = min(0.9, 0.022 * Double(text.count))
            let words = Double(text.split(separator: " ").count)
            let fadeStart = start + typed + 3 + 0.04 * words
            return time < fadeStart ? 1 : max(0, 1 - (time - fadeStart) / Theme.Duration.slow)
        }
    }

    /// The question (typed or heard) and the answer. `player` shows the answer
    /// one sentence at a time and ends it; under the pointer it shows in full.
    public struct Reply: Equatable {
        public var question: String?
        public var answer: String = ""
        public var start: Double
        public var answeredAt: Double?
        public var pausedFor: Double = 0
        public var hoverStart: Double?
        public func expired(at t: Double) -> Bool {
            if hoverStart != nil { return false }
            return answeredAt == nil && t - start > 30  // a question with no answer
        }
    }

    public struct Confirm: Equatable {
        public var id: String
        public var summary: String
        public var total: Double
        public var start: Double
        public var pausedFor: Double = 0
        public var hoverStart: Double?
        public func remaining(at time: Double) -> Double {
            let paused = pausedFor + (hoverStart.map { time - $0 } ?? 0)
            return max(0, total - (time - start - paused))
        }
    }

    public struct Ink: Identifiable, Equatable {
        public var id = UUID()
        public var shape: String
        public var rect: CGRect  // global points
        public var color: Color
        public var until: Double
        public var text: String?
    }

    @Published public var state: BuddyState = .idle
    @Published public var labelText: String = ""
    @Published public private(set) var pose = Pose()
    @Published public var bubble: Bubble?
    @Published public var confirm: Confirm?
    @Published public var reply: Reply? { didSet { if reply == nil { player = ReplyPlayer() } } }
    var player = ReplyPlayer()
    /// Replies go to the card under the top bar instead of the bubble by the buddy.
    @Published public var cardMode = false
    @Published public var micLevel: Double = 0
    @Published public var ink: [Ink] = []
    /// The step the user is being shown; stays until it is done.
    public struct Mark: Equatable {
        public var rect: CGRect  // global points
        public var step: Int?
        public var text: String?
        public var to: CGPoint?  // a drag ends here
    }
    @Published public var guide: Mark?
    /// Another app is in front of the one being shown: no marks over it.
    @Published public var guideHidden = false
    @Published public var visible = true
    /// A short tip (e.g. "Say “Computer” first") that hides itself after a few seconds.
    @Published public private(set) var hint: String?
    var hintUntil: Double = 0
    @Published public private(set) var burstStart: Double?
    @Published public private(set) var ripple: (point: CGPoint, time: Double)? {
        didSet {}
    }

    public var followPointer = true
    /// The arrow shows only where Tandem points or clicks: while it flies to a
    /// target, for a moment after landing, and until the task that moved it ends.
    var flightEnded: Double = 0
    var placed = false  // it was sent somewhere and has not returned to the user's pointer
    public var buddyShown: Bool { flight != nil || placed || Self.now - flightEnded < 2.5 }
    /// Global frame of the visible pill (for click routing), set by the view.
    public var pillRect: CGRect?
    public var onStop: (() -> Void)?
    public var onConfirm: ((String, Bool) -> Void)?

    var flight: Flight?
    var landing: [(Double, () -> Void)] = []
    var velocity = CGPoint.zero
    var lastAdvance: Double = 0
    var lastStateChange: Double = 0
    var errorStart: Double?
    var stateReset: Double?
    var rawLevel: Double = 0

    public init() {
        let p = Displays.pointer
        pose.tip = CGPoint(x: p.x + Theme.Buddy.restOffset.width, y: p.y + Theme.Buddy.restOffset.height)
    }

    public static var now: Double { CACurrentMediaTime() }

    // MARK: - Commands from the session

    public func setLabel(_ label: String, detail: String? = nil) {
        let s = BuddyState(label: label)
        set(state: s, text: s == .working ? String((detail ?? label).prefix(28)) : (s == .idle ? "" : label))
    }

    /// The mic is open but waits for the wake word: nothing may say "Listening".
    public var asleep = false { didSet { if asleep, state == .listening { set(state: .idle, text: "") } } }

    public func set(state asked: BuddyState, text: String? = nil) {
        let s = asleep && asked == .listening ? .idle : asked
        let text = s == asked ? text : ""
        let changed = s != state
        state = s
        labelText = text ?? s.word
        if changed {
            lastStateChange = Self.now
            Announcer.shared.announce("Tandem is \(labelText.isEmpty ? "idle" : labelText)")
        }
        errorStart = s == .error ? Self.now : nil
        if s == .done { burstStart = Self.now }
        stateReset = (s == .error || s == .done) ? Self.now + 4 : nil
        if s != .waiting { confirm = nil }
    }

    public func showHint(_ text: String) {
        guard cardMode else { bubble = Bubble(text: text, style: .say, start: Self.now); return }
        hint = text
        hintUntil = Self.now + 3
    }

    public func showError(_ text: String) { set(state: .error, text: String(text.prefix(40))) }

    public func say(_ text: String) {
        if let g = guide?.text, g == text { reply = nil; return }  // it is already next to the mark
        guard cardMode else { bubble = Bubble(text: text, style: .say, start: Self.now); return }
        let t = Self.now
        // The brain sends one answer several times (streamed text, the final
        // transcript, then `say`): the same or a longer copy updates the card
        // in place and keeps its question; different text is a new reply.
        let same: Bool = {
            guard let a = reply?.answer, !a.isEmpty, !text.isEmpty else { return false }
            return text.hasPrefix(a) || a.hasPrefix(text)
        }()
        var r = (reply?.answeredAt == nil || same ? reply : nil) ?? Reply(question: nil, start: t)
        if same, r.answer.count > text.count { return }
        player.set(text, fresh: !same)
        r.answer = text
        r.answeredAt = t
        r.pausedFor = 0
        reply = r
    }
    public func transcript(_ text: String) {
        guard cardMode else { bubble = Bubble(text: text, style: .transcript, start: Self.now); return }
        player.ask()
        reply = Reply(question: text, start: Self.now)
    }
    public func dismissReply() { reply = nil }
    public func hoverReply(_ inside: Bool) {
        guard var r = reply else { return }
        let t = Self.now
        if inside, r.hoverStart == nil { r.hoverStart = t }
        if !inside, let h = r.hoverStart { r.pausedFor += t - h; r.hoverStart = nil }
        reply = r
    }

    public func requestConfirm(id: String, summary: String, countdown: Double) {
        confirm = Confirm(id: id, summary: summary, total: max(1, countdown), start: Self.now)
        set(state: .waiting, text: "Waiting for you")
        Announcer.shared.announce("Tandem wants to \(summary.lowercased()) in \(Int(countdown)) seconds", high: true)
    }

    public func answerConfirm(_ approved: Bool) {
        guard let c = confirm else { return }
        confirm = nil
        onConfirm?(c.id, approved)
        set(state: approved ? .working : .idle)
    }

    public func hoverConfirm(_ inside: Bool) {
        guard var c = confirm else { return }
        let t = Self.now
        if inside, c.hoverStart == nil { c.hoverStart = t }
        if !inside, let h = c.hoverStart { c.pausedFor += t - h; c.hoverStart = nil }
        confirm = c
    }

    public func setMicLevel(_ level: Double) { rawLevel = min(1, max(0, level)) }

    public func draw(_ i: Ink) { ink.append(i) }

    /// Fly the tip to a global point; `then` runs 50 ms after landing (the click).
    public func fly(to target: CGPoint, then: (() -> Void)? = nil) {
        let t = Self.now
        placed = true
        if Theme.Motion.reduce {
            pose.tip = target
            flight = nil
            flightEnded = t
            if let then { landing.append((t + 0.15, then)) }
            return
        }
        flight = Flight.plan(from: pose.tip, to: target, at: t)
        if let then, let f = flight { landing.append((f.startTime + f.duration + 0.05, then)) }
    }

    /// Async variant for the executor: returns once the Drop has landed.
    public func flyAndLand(to target: CGPoint) async {
        await withCheckedContinuation { (c: CheckedContinuation<Void, Never>) in
            DispatchQueue.main.async { self.fly(to: target) { c.resume() } }
        }
    }

    public func clickRipple(at p: CGPoint) { ripple = (p, Self.now) }

    // MARK: - Frame step

    public func advance(pointer: CGPoint, now t: Double = BuddyModel.now) {
        let dt = lastAdvance == 0 ? 1.0 / 60 : min(0.05, t - lastAdvance)
        lastAdvance = t
        var p = pose
        p.time = t
        // mic level: 40 ms attack, 180 ms release
        let tau = rawLevel > micLevel ? 0.04 : 0.18
        let lv = micLevel + (rawLevel - micLevel) * (1 - exp(-dt / tau))
        if abs(lv - micLevel) > 0.002 { micLevel = lv }

        if let f = flight {
            let pz = f.pose(at: t)
            p.tip = pz.point
            p.tilt = pz.tilt
            p.scale = pz.scale
            p.trail = f.trail(at: t).enumerated().map { TrailDot(id: $0.offset, point: $0.element.0, size: $0.element.1, alpha: $0.element.2) }
            if f.finished(at: t) {
                flight = nil
                flightEnded = t
                p.trail = []
                p.tilt = 0
                p.scale = 1
                clickRipple(at: f.end)
            }
        } else if followPointer && state != .working && state != .waiting && t - flightEnded > 2.5 {
            placed = false  // out of sight, it keeps to the user's pointer so the next flight starts there
            // Critically-damped-ish spring toward pointer + rest offset.
            let target = CGPoint(x: pointer.x + Theme.Buddy.restOffset.width, y: pointer.y + Theme.Buddy.restOffset.height)
            let k = 120.0, damp = 2 * sqrt(k) * 0.72
            let ax = k * (target.x - p.tip.x) - damp * velocity.x
            let ay = k * (target.y - p.tip.y) - damp * velocity.y
            velocity = CGPoint(x: velocity.x + ax * dt, y: velocity.y + ay * dt)
            p.tip = CGPoint(x: p.tip.x + velocity.x * dt, y: p.tip.y + velocity.y * dt)
            p.trail = []
        }
        // landing callbacks
        if !landing.isEmpty {
            let due = landing.filter { $0.0 <= t }
            landing.removeAll { $0.0 <= t }
            due.forEach { $0.1() }
        }
        // error shake: 3 cycles, 6 pt, 0.4 s
        if let e = errorStart, t - e < 0.4, !Theme.Motion.reduce {
            p.shake = 6 * sin((t - e) / 0.4 * 3 * 2 * .pi) * (1 - (t - e) / 0.4)
        } else {
            p.shake = 0
        }
        if let r = stateReset, t > r { stateReset = nil; set(state: .idle, text: "") }
        if hint != nil, t > hintUntil { hint = nil }
        if let b = bubble, b.expired(at: t) { bubble = nil }
        if let r = reply {
            if r.hoverStart == nil {  // waits while the full reply is being read
                player.advance(dt, reduceMotion: Theme.Motion.reduce)
                player.settle(height: BubbleLayout(player.text, shown: player.shown).height, dt)
            }
            if r.expired(at: t) || player.phase == .gone { reply = nil }
        }
        if let c = confirm, c.remaining(at: t) <= 0 { answerConfirm(false) }  // time-out means no
        if ink.contains(where: { $0.until < t }) { ink.removeAll { $0.until < t } }
        if let r = ripple, t - r.time > 0.6 { ripple = nil }
        if let b = burstStart, t - b > 0.7 { burstStart = nil }
        pose = p
    }
}

/// VoiceOver announcements, throttled to one per 1.5 s (high priority skips the throttle).
public final class Announcer {
    public static let shared = Announcer()
    var last: Double = 0
    public func announce(_ text: String, high: Bool = false) {
        let t = CACurrentMediaTime()
        guard high || t - last > 1.5 else { return }
        last = t
        let priority: NSAccessibilityPriorityLevel = high ? .high : .medium
        NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested,
                             userInfo: [.announcement: text, .priority: priority.rawValue])
    }
}
