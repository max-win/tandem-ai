import AppKit
import CoreText
import SwiftUI

/// Cuts a reply into the sentences shown one after another. Works on text that
/// is still streaming in: a cut, once made, does not move when more text comes.
enum Sentences {
    struct Piece: Equatable {
        var text: String
        /// More text follows, so this sentence can no longer grow.
        var closed: Bool
    }

    private static let closers: Set<Character> = ["\"", "'", ")", "]", "”", "’", "」", "』", "）", "*", "`"]
    private static let abbreviation = #/(?i)(^|[\s(])(\d{1,3}|e\.g|i\.e|mr|mrs|ms|dr|vs|no|approx)\.$/#

    static func wide(_ c: Character) -> Bool {
        guard let v = c.unicodeScalars.first?.value else { return false }
        return (0x2E80...0x9FFF).contains(v) || (0xAC00...0xD7AF).contains(v) || (0xFF00...0xFF60).contains(v)
    }

    static func split(_ text: String) -> [Piece] {
        var out: [Piece] = []
        var cur = ""
        var weight = 0  // a wide (Chinese) character counts as two
        var ended = false  // cur ends in a full stop, maybe with closing quotes
        var endedWide = false  // the same, for a Chinese full stop

        func cut() {
            let p = plain(cur)
            if !p.isEmpty { out.append(Piece(text: p, closed: true)) }
            cur = ""; weight = 0; ended = false; endedWide = false
        }
        for c in text {
            if c.isNewline { cut(); continue }
            if let last = cur.last {
                if endedWide {  // no space follows a Chinese full stop
                    if !closers.contains(c), !"。！？".contains(c) { cut() }
                } else if c.isWhitespace {
                    if ended && (cur.firstMatch(of: abbreviation) == nil) { cut() }
                    else if weight >= 90, ",;:—".contains(last) { cut() }  // a long sentence breaks at a clause
                    else if weight >= 140 { cut() }
                } else if weight >= 70, "，；：、".contains(last) { cut() }
                else if weight >= 140, wide(last) { cut() }
            }
            if cur.isEmpty && c.isWhitespace { continue }
            cur.append(c)
            weight += wide(c) ? 2 : 1
            endedWide = "。！？".contains(c) || (endedWide && closers.contains(c))
            ended = ".!?…。！？".contains(c) || (ended && closers.contains(c))
        }
        let rest = plain(cur)
        if !rest.isEmpty { out.append(Piece(text: rest, closed: false)) }
        return out
    }

    /// Without markdown marks: the bubble types plain words.
    static func plain(_ s: String) -> String {
        var t = s.trimmingCharacters(in: .whitespaces)
        if t.hasPrefix("```") { return "" }
        t = t.replacing(#/^(#{1,6}|[-*•])\s+/#, with: "")
        t = t.replacing(#/\[([^\]]+)\]\([^)]+\)/#) { String($0.1) }
        return t.replacingOccurrences(of: "**", with: "").replacingOccurrences(of: "`", with: "")
    }

    /// Words, with two Chinese characters counted as one.
    static func words(_ s: String) -> Double {
        let w = s.filter(wide).count
        return Double(s.split(separator: " ").count) + Double(w) / 2
    }
}

/// Plays a reply one sentence at a time: a dot grows, opens into a bubble, the
/// words type on behind a round caret, and the bubble is wiped away before the
/// next sentence. After the last one the caret pops out and rests beside it.
/// Stepped by `BuddyModel.advance`; `ReplyBubble` draws it.
struct ReplyPlayer {
    enum Phase: Equatable { case gone, dot, typing, rest, wipe }

    static let dotTime = 0.28, wipeTime = 0.24, popTime = 0.32
    static let charsPerSecond = 55.0

    /// The last sentence stays until it is cleared (in a drawing), else it goes by itself.
    var stays = false
    private(set) var phase: Phase = .gone
    /// Seconds in the current phase.
    private(set) var t = 0.0
    private(set) var pieces: [Sentences.Piece] = []
    private(set) var index = 0
    /// Characters typed so far (fractional, so the caret glides).
    private(set) var shown = 0.0
    /// What the bubble holds; kept through a wipe even when a new reply is in.
    private(set) var text = ""
    private(set) var height = 0.0
    private var onScreen = 0.0  // seconds since this sentence started
    private var quiet = 0.0  // seconds since the text last grew
    private var next: Int?  // sentence after the wipe; nil ends the reply

    /// True until the first sentence of this reply has been wiped.
    var onFirst: Bool { index == 0 && !(phase == .wipe && next != 0) }

    /// A question went out: clear what is shown, then wait as a dot.
    mutating func ask() {
        if phase == .dot && pieces.isEmpty { return }
        pieces = []
        restart()
    }

    /// The reply so far. `fresh` when it is a new reply and not a longer copy.
    mutating func set(_ full: String, fresh: Bool) {
        let p = Sentences.split(full)
        if p != pieces { quiet = 0 }
        pieces = p
        if phase == .gone || fresh { restart() }
    }

    /// Wipe what is shown and end.
    mutating func clear() { pieces = [] }

    private mutating func restart() {
        switch phase {
        case .typing, .rest: next = 0; go(.wipe)
        case .wipe: next = 0
        case .dot: index = 0
        case .gone: index = 0; go(.dot)
        }
    }

    private mutating func go(_ p: Phase) {
        phase = p
        t = 0
        if p == .dot { text = ""; shown = 0; onScreen = 0; height = 0 }
    }

    mutating func advance(_ dt: Double, reduceMotion: Bool = false) {
        guard phase != .gone, dt > 0 else { return }
        t += dt
        quiet += dt
        let piece = index < pieces.count ? pieces[index] : nil
        switch phase {
        case .gone: break
        case .dot:
            if t >= (reduceMotion ? 0 : Self.dotTime), piece != nil { go(.typing) }
        case .typing, .rest:
            onScreen += dt
            guard let piece else { next = nil; go(.wipe); return }
            text = piece.text
            // Hold back a word that is still arriving, so it is not wrapped twice.
            var ready = text.count
            if !piece.closed, quiet < 0.3, let last = text.last, last.isLetter || last.isNumber, !Sentences.wide(last) {
                ready = text.lastIndex(of: " ").map { text.distance(from: text.startIndex, to: $0) } ?? 0
            }
            if phase == .rest, Double(ready) > shown { go(.typing) }
            shown = min(max(shown, Double(ready)), reduceMotion ? Double(ready) : shown + Self.charsPerSecond * dt)
            shown = min(shown, Double(text.count))
            guard shown >= Double(text.count) else { return }
            if index + 1 < pieces.count {
                // Long enough to read; about the pace it is spoken at.
                if onScreen >= 0.9 + 0.27 * Sentences.words(text) { next = index + 1; go(.wipe) }
            } else if phase == .typing {
                let ends = text.last.map { ".!?…。！？".contains($0) } ?? false
                if quiet > (ends ? 0.35 : 0.9) { go(.rest) }
            } else if !stays, t > max(6, 2 + 0.3 * Sentences.words(text)) {
                next = nil
                go(.wipe)
            }
        case .wipe:
            guard t >= Self.wipeTime else { return }
            if let n = next { index = n; go(.dot) } else { go(.gone) }
        }
    }

    /// Ease the bubble's height toward what the text needs.
    mutating func settle(height target: Double, _ dt: Double) {
        height = height == 0 ? target : height + (target - height) * (1 - exp(-dt / 0.045))
    }
}

/// Where the lines, the caret and the edges of the bubble are.
struct BubbleLayout {
    static let maxText: CGFloat = 326
    static let padX: CGFloat = 16, lineHeight: CGFloat = 25, oneLine: CGFloat = 42, caret: CGFloat = 15
    static let maxWidth = maxText + 2 * padX
    static let font = NSFont.systemFont(ofSize: 18, weight: .medium)

    var lines: [String] = []
    var widest: CGFloat = 0
    /// Width of the last visible line, up to the caret.
    var last: CGFloat = 0
    var height: CGFloat { Self.oneLine + CGFloat(max(0, lines.count - 1)) * Self.lineHeight }

    static func width(_ s: String) -> CGFloat {
        s.isEmpty ? 0 : CGFloat(CTLineGetTypographicBounds(
            CTLineCreateWithAttributedString(NSAttributedString(string: s, attributes: [.font: font])), nil, nil, nil))
    }

    /// Lines are broken for the whole sentence, so no word jumps while it is typed.
    init(_ text: String, shown: Double) {
        guard !text.isEmpty else { return }
        let ns = text as NSString
        let setter = CTTypesetterCreateWithAttributedString(NSAttributedString(string: text, attributes: [.font: Self.font]))
        var left = shown
        var at = 0
        while at < ns.length, left > 0 || at == 0 {
            let n = max(1, CTTypesetterSuggestLineBreak(setter, at, Double(Self.maxText)))
            let line = Array(ns.substring(with: NSRange(location: at, length: n)))
            let k = min(line.count, Int(left))
            let s = String(line[0..<k])
            var w = Self.width(s)
            if k < line.count { w += (Self.width(s + String(line[k])) - w) * (left - Double(k)) }
            lines.append(s)
            widest = max(widest, min(w, Self.maxText))
            last = min(w, Self.maxText)
            left -= Double(line.count)
            at += n
        }
    }
}

/// Draws the player. The bubble's top left is at `inset` from the view's.
struct ReplyBubble: View {
    let player: ReplyPlayer
    let time: Double
    static let inset: CGFloat = TopBarMetrics.margin
    static let size = CGSize(width: BubbleLayout.maxWidth + 30 + 2 * inset, height: 226)

    static func smooth(_ x: Double) -> Double { let k = min(1, max(0, x)); return k * k * (3 - 2 * k) }

    /// The bubble's frame in the view (for the pointer check).
    static func frame(_ p: ReplyPlayer) -> CGRect {
        guard p.phase == .typing || p.phase == .rest else { return .null }
        let l = BubbleLayout(p.text, shown: p.shown)
        return CGRect(x: inset, y: inset, width: l.widest + 2 * BubbleLayout.padX, height: l.height)
    }

    var body: some View {
        Canvas { ctx, size in draw(&ctx, size) }
            .frame(width: Self.size.width, height: Self.size.height)
            .allowsHitTesting(false)
    }

    func draw(_ ctx: inout GraphicsContext, _ size: CGSize) {
        typealias L = BubbleLayout
        let still = Theme.Motion.reduce
        let x0 = Self.inset, mid = Self.inset + L.oneLine / 2
        let white = Color.white, black = Color(nsColor: NSColor(hex: 0x0B0C0E))
        func circle(_ c: CGPoint, _ r: CGFloat) -> Path {
            Path(ellipseIn: CGRect(x: c.x - r, y: c.y - r, width: 2 * r, height: 2 * r))
        }
        func fill(_ path: Path) {
            var s = ctx
            s.addFilter(.shadow(color: .black.opacity(0.22), radius: 7, y: 3))
            s.addFilter(.shadow(color: .black.opacity(0.18), radius: 0.8))
            s.fill(path, with: .color(white))
        }
        let ring: CGFloat = 15  // radius of the full dot

        if player.phase == .gone { return }
        if player.phase == .dot {
            let k = Self.smooth(still ? 1 : player.t / ReplyPlayer.dotTime)
            let pulse = still || player.t < ReplyPlayer.dotTime ? 0 : 0.5 - 0.5 * cos((player.t - ReplyPlayer.dotTime) * 4.5)
            let c = CGPoint(x: x0 + ring, y: mid)
            fill(circle(c, ring * (0.55 + 0.45 * k)))
            ctx.fill(circle(c, L.caret / 2 * k * (1 - 0.35 * pulse)), with: .color(black))
            return
        }

        let l = L(player.text, shown: player.shown)
        let resting = player.phase == .rest || player.phase == .wipe
        let pop = player.phase == .rest ? Self.smooth(still ? 1 : player.t / ReplyPlayer.popTime) : (resting ? 1 : 0)
        let r = L.caret / 2
        let settled = l.widest + 2 * L.padX
        // While typing, the bubble makes room for the caret, up to its widest.
        let typing = min(L.maxWidth, max(settled, L.padX + l.last + 2 + 2 * r + 9))
        let open = player.phase == .typing ? Self.smooth(min(1, player.shown / 3)) : 1
        let w = max(2 * ring, 2 * ring + (typing + (settled - typing) * pop - 2 * ring) * open)
        let h = 2 * ring + (max(L.oneLine, player.height) - 2 * ring) * open
        let top = mid - (2 * ring + (L.oneLine - 2 * ring) * open) / 2
        let rect = CGRect(x: x0, y: top, width: w, height: h)
        let lineY = mid + CGFloat(max(0, l.lines.count - 1)) * L.lineHeight

        // The caret: rides after the last letter, then pops out to the right.
        // On a short last line there is no edge to pop through, so it shrinks away.
        let inside = l.last + 2 + 2 * r < l.widest
        let caretX = x0 + ring + (L.padX + l.last + 2 + r - ring) * open
        let outX = x0 + settled + 8 + r
        let c = CGPoint(x: inside ? caretX : caretX + (outX - caretX) * pop, y: lineY)

        if player.phase == .wipe {
            let k = still ? 1 : Self.smooth(player.t / ReplyPlayer.wipeTime)
            if still { ctx.opacity = 1 - player.t / ReplyPlayer.wipeTime }
            else { ctx.clip(to: Path(CGRect(x: x0 + (w + 30) * k - (k == 0 ? 20 : 0), y: 0, width: size.width, height: size.height))) }
        }

        var shape = Path(roundedRect: rect, cornerRadius: min(21, h / 2), style: .continuous)
        if player.phase != .wipe, !inside, c.x + r + 3 > rect.maxX {
            // A nub around the caret, stretched to a neck that snaps as it leaves.
            shape = shape.union(circle(c, r + 2.5 * (1 - pop)))
            if pop < 0.75 {
                let a = rect.maxX - 12, thin = 1 - pop / 0.75
                let hw = (min(L.oneLine, h) / 2 - 3) * thin, hr = (r + 1.5) * thin
                var neck = Path()
                neck.move(to: CGPoint(x: a, y: lineY - hw))
                neck.addQuadCurve(to: CGPoint(x: c.x, y: lineY - hr), control: CGPoint(x: rect.maxX, y: lineY - hr))
                neck.addLine(to: CGPoint(x: c.x, y: lineY + hr))
                neck.addQuadCurve(to: CGPoint(x: a, y: lineY + hw), control: CGPoint(x: rect.maxX, y: lineY + hr))
                neck.closeSubpath()
                shape = shape.union(neck)
            }
        }
        fill(shape)

        for (i, s) in l.lines.enumerated() where !s.isEmpty {
            ctx.draw(Text(s).font(.system(size: 18, weight: .medium)).foregroundStyle(black),
                     at: CGPoint(x: x0 + L.padX, y: mid + CGFloat(i) * L.lineHeight), anchor: .leading)
        }
        if player.phase != .wipe { ctx.fill(circle(c, r * (1 - pop)), with: .color(black)) }
    }
}
