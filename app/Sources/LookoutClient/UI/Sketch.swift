import AppKit
import SwiftUI

/// An explanation drawn on the screen one idea at a time: what to draw and what
/// to say, step by step. Where things go is worked out by `SketchLayout`.
public struct Sketch: Codable, Equatable {
    public struct Node: Codable, Equatable { 
        public var id: String, label: String, icon: String?
        /// Came in with an answer: it finds a free place beside what is already drawn.
        public var extra: Bool?
    }
    /// Something that travels from one box to another, with a word or two on it.
    public struct Move: Codable, Equatable { public var from: String, to: String, text: String? }
    public struct Tag: Codable, Equatable { public var node: String, text: String }
    public struct Step: Codable, Equatable {
        public var say: String
        public var draw: [String]?
        /// [from, to], and as it is written a third: the words that stay beside the arrow.
        public var arrows: [[String]]?
        /// Those words by arrow, "a>b" (filled in by `cleaned`).
        public var labels: [String: String]?
        public var moves: [Move]?
        public var tag: Tag?
        /// The box the sentence is about, when nothing new is drawn.
        public var at: String?
        /// The closing step: everything is bright and the moves run at full speed.
        public var whole: Bool?
    }
    public var title: String?
    public var nodes: [Node]
    /// Every arrow of the finished drawing, so that places are known before all steps are written.
    public var links: [[String]]?
    public var steps: [Step]

    public static func load(_ data: Data) throws -> Sketch { try JSONDecoder().decode(Sketch.self, from: data).cleaned() }

    /// Without anything that names a box that does not exist; boxes no step draws come in when first used.
    func cleaned() -> Sketch {
        var s = self
        let ids = Set(nodes.map(\.id))
        var drawn = Set<String>()
        for i in s.steps.indices {
            let written = (s.steps[i].arrows ?? []).filter { $0.count >= 2 && $0[0] != $0[1] && ids.isSuperset(of: $0[..<2]) }
            let arrows = written.map { Array($0[..<2]) }
            let moves = (s.steps[i].moves ?? []).filter { $0.from != $0.to && ids.contains($0.from) && ids.contains($0.to) }
            var draw: [String] = []
            for id in s.steps[i].draw ?? [] where ids.contains(id) && !drawn.contains(id) && !draw.contains(id) { draw.append(id) }
            for id in arrows.flatMap({ $0 }) + moves.flatMap({ [$0.from, $0.to] }) where !drawn.contains(id) && !draw.contains(id) { draw.append(id) }
            drawn.formUnion(draw)
            s.steps[i].draw = draw
            s.steps[i].arrows = arrows
            s.steps[i].moves = moves
            var labels = s.steps[i].labels ?? [:]
            for a in written {  // without words of its own, it keeps what went along it
                let key = "\(a[0])>\(a[1])"
                let text = a.count > 2 ? a[2] : labels[key] ?? moves.first { $0.from == a[0] && $0.to == a[1] }?.text ?? ""
                labels[key] = text.trimmingCharacters(in: .whitespacesAndNewlines)
            }
            s.steps[i].labels = labels.filter { !$0.value.isEmpty }
            if let t = s.steps[i].tag, !drawn.contains(t.node) || t.text.trimmingCharacters(in: .whitespaces).isEmpty { s.steps[i].tag = nil }
            if let a = s.steps[i].at, !drawn.contains(a) { s.steps[i].at = nil }
        }
        s.links = links?.filter { $0.count == 2 && $0[0] != $0[1] && ids.isSuperset(of: $0) }
        if links == nil { s.nodes = nodes.filter { drawn.contains($0.id) } }
        return s
    }
}

/// `live.sketch`: a drawing to show, more of it, or what to do with it.
public struct LiveSketch: Codable, Equatable {
    public var on: Bool
    public var id: Int?
    public var sketch: Sketch?
    public var more: Bool?
    /// An answer is in: go there as soon as this sentence is wiped.
    public var now: Bool?
    public var hold: Bool?
    public var heard: String?
    /// pause, go_on, back or again.
    public var `do`: String?
}

/// Where the boxes, arrows and sentences go.
struct SketchLayout {
    static let labelFont = NSFont.systemFont(ofSize: 20, weight: .semibold)
    let size: CGSize
    private(set) var boxes: [String: CGRect] = [:]
    /// Arrows as points from edge to edge, keyed "a>b".
    private(set) var lines: [String: [CGPoint]] = [:]

    /// Words that stay beside an arrow: along it when it is flat enough to read, else upright.
    struct Label {
        var text: String, at: CGPoint, angle: Double, size: CGSize
        /// Points all over it, to see what it would cover.
        var spots: [CGPoint] {
            (0...8).flatMap { i in [-0.5, 0, 0.5].map { v in
                let x = (Double(i) / 8 - 0.5) * (size.width + 8), y = v * (size.height + 4)
                return CGPoint(x: at.x + x * cos(angle) - y * sin(angle), y: at.y + x * sin(angle) + y * cos(angle))
            } }
        }
    }
    private(set) var labels: [String: Label] = [:]
    static let wordsSize: CGFloat = 19

    static func boxSize(_ n: Sketch.Node) -> CGSize {
        let w = (n.label as NSString).size(withAttributes: [.font: labelFont]).width
        return CGSize(width: min(260, max(150, w + (n.icon == nil ? 48 : 86))), height: 80)
    }

    init(_ all: Sketch, size: CGSize) {
        self.size = size
        var s = all
        s.nodes.removeAll { $0.extra == true }
        defer { extend(all) }
        guard let first = s.nodes.first else { return }
        let known = Set(s.nodes.map(\.id))
        let arrows = (s.links ?? s.steps.flatMap { $0.arrows ?? [] }).filter { known.isSuperset(of: $0) }
        // Columns: how many arrows away from the first box.
        var depth = [first.id: 0], queue = [first.id]
        while !queue.isEmpty {
            let a = queue.removeFirst()
            for e in arrows where e[0] == a && depth[e[1]] == nil { depth[e[1]] = depth[a]! + 1; queue.append(e[1]) }
        }
        for n in s.nodes where depth[n.id] == nil { depth[n.id] = (depth.values.max() ?? 0) + 1 }
        let count = (depth.values.max() ?? 0) + 1
        var columns = (0..<count).map { d in s.nodes.filter { depth[$0.id] == d } }
        let area = CGRect(x: 60, y: 90, width: size.width - 120, height: size.height - 200)
        var at: [String: CGPoint] = [:]
        let chain = columns.allSatisfy { $0.count == 1 }
        if chain, count > 2, arrows.contains([s.nodes.last { depth[$0.id] == count - 1 }!.id, first.id]) {  // a cycle: in a ring
            for (i, c) in columns.enumerated() {
                let a = -Double.pi / 2 + 2 * .pi * Double(i) / Double(count)
                at[c[0].id] = CGPoint(x: area.midX + min(430, area.width * 0.36) * cos(a), y: area.midY + min(270, area.height * 0.40) * sin(a))
            }
        } else {
            if chain, count > 4 {  // a long row goes on underneath, back the other way
                let per = (count + 1) / 2
                let flat = columns.map { $0[0] }
                columns = (0..<per).map { i in [flat[i]] + (2 * per - 1 - i < count ? [flat[2 * per - 1 - i]] : []) }
            }
            let gapX = columns.count > 1 ? min(430, (area.width - 230) / CGFloat(columns.count - 1)) : 0
            for (i, c) in columns.enumerated() {
                let x = area.midX + (CGFloat(i) - CGFloat(columns.count - 1) / 2) * gapX
                let gapY = c.count > 1 ? min(c.count == 2 ? 290 : 235, (area.height - 90) / CGFloat(c.count - 1)) : 0
                for (j, n) in c.enumerated() { at[n.id] = CGPoint(x: x, y: area.midY + (CGFloat(j) - CGFloat(c.count - 1) / 2) * gapY) }
            }
        }
        for n in s.nodes {
            let b = Self.boxSize(n), p = at[n.id]!
            boxes[n.id] = CGRect(x: p.x - b.width / 2, y: p.y - b.height / 2, width: b.width, height: b.height)
        }
    }

    /// Adds what is new; what has a place keeps it.
    mutating func extend(_ s: Sketch) {
        for n in s.nodes where boxes[n.id] == nil {
            let b = Self.boxSize(n)
            let near = ((s.links ?? []) + s.steps.flatMap { $0.arrows ?? [] }).first { $0.contains(n.id) }?.first { $0 != n.id }
            let r = near.flatMap { boxes[$0] } ?? boxes.values.reduce(CGRect.null) { $0.union($1) }
            guard !r.isNull else { continue }
            var best = CGRect.zero, least = Double.infinity
            for far in [1.0, 1.4, 1.9, 2.6] {
                for (dx, dy) in [(0.0, 1.0), (0, -1), (1, 0), (-1, 0), (1, 1), (-1, 1), (1, -1), (-1, -1)] {
                    let c = CGPoint(x: r.midX + dx * 270 * far, y: r.midY + dy * 170 * far)
                    let f = CGRect(x: c.x - b.width / 2, y: c.y - b.height / 2, width: b.width, height: b.height)
                    let room = f.insetBy(dx: -34, dy: -44)
                    var cost = hypot(c.x - r.midX, c.y - r.midY) + 0.3 * hypot(c.x - size.width / 2, c.y - size.height / 2)
                    if boxes.values.contains(where: { $0.intersects(room) }) { cost += 9000 }
                    cost += 6 * Double(lines.values.reduce(0) { $0 + $1.filter(room.contains).count })
                    if cost < least { least = cost; best = f }
                }
            }
            boxes[n.id] = best
        }
        for e in s.steps.flatMap({ ($0.arrows ?? []) + ($0.moves ?? []).map { [$0.from, $0.to] } }) where line(e[0], e[1]) == nil && boxes[e[0]] != nil && boxes[e[1]] != nil {
            lines["\(e[0])>\(e[1])"] = route(e[0], e[1])
        }
        // Lines still to come count too: a label never moves out of their way later.
        let coming = (s.links ?? []).filter { line($0[0], $0[1]) == nil && boxes[$0[0]] != nil && boxes[$0[1]] != nil }.map { route($0[0], $0[1]) }
        for st in s.steps {
            for e in st.arrows ?? [] {
                let key = "\(e[0])>\(e[1])"
                if labels[key] == nil, let text = st.labels?[key], let pts = lines[key] { labels[key] = label(text, key, pts, coming) }
            }
        }
    }

    private func label(_ text: String, _ key: String, _ pts: [CGPoint], _ coming: [[CGPoint]]) -> Label {
        let font = NSFont.systemFont(ofSize: Self.wordsSize, weight: .medium)
        let rounded = font.fontDescriptor.withDesign(.rounded).flatMap { NSFont(descriptor: $0, size: Self.wordsSize) } ?? font
        func measure(_ w: CGFloat) -> CGSize {
            let r = (text as NSString).boundingRect(with: CGSize(width: w, height: 200), options: .usesLineFragmentOrigin, attributes: [.font: rounded])
            return CGSize(width: ceil(r.width) + 3, height: ceil(r.height))
        }
        let long = SketchPlayer.length(pts)
        let word = text.split(separator: " ").map { min(220, ceil((String($0) as NSString).size(withAttributes: [.font: rounded]).width) + 2) }.max() ?? 0
        var best: Label?, least = Double.infinity
        for t in [0.5, 0.42, 0.58, 0.34, 0.66, 0.26, 0.74] {
            let i = min(pts.count - 2, max(1, Int(Double(pts.count - 1) * t)))
            let p = pts[i], u = pts[max(0, i - 4)], v = pts[min(pts.count - 1, i + 4)]
            var a = atan2(v.y - u.y, v.x - u.x)
            if a > .pi / 2 { a -= .pi } else if a <= -.pi / 2 { a += .pi }
            let flat = abs(a) < 0.62  // 35 degrees
            for w in [260.0, 130] {
                let m = measure(max(word, flat ? min(w, max(90, long - 24)) : min(w, 190)))
                for side in [-1.0, 1] {
                    let n = CGPoint(x: -sin(a) * side, y: cos(a) * side)
                    let d = flat ? m.height / 2 + 9 : abs(n.x) * m.width / 2 + abs(n.y) * m.height / 2 + 9
                    let l = Label(text: text, at: CGPoint(x: p.x + n.x * d, y: p.y + n.y * d), angle: flat ? a : 0, size: m)
                    let spots = l.spots
                    var cost = abs(t - 0.5) * 60 + (side > 0 ? 6 : 0) + Double(m.height)
                    cost += 200 * Double(spots.filter { q in boxes.values.contains { $0.insetBy(dx: -6, dy: -6).contains(q) } }.count)
                    // A tag hangs below its box.
                    cost += 12 * Double(spots.filter { q in boxes.values.contains { CGRect(x: $0.midX - 80, y: $0.maxY, width: 160, height: 20).contains(q) } }.count)
                    cost += 150 * Double(spots.filter { q in labels.values.contains { $0.spots.contains { hypot($0.x - q.x, $0.y - q.y) < 15 } } }.count)
                    for (k, other) in lines where k != key { cost += 25 * Double(spots.filter { q in other.contains { hypot($0.x - q.x, $0.y - q.y) < 9 } }.count) }
                    for other in coming { cost += 25 * Double(spots.filter { q in other.contains { hypot($0.x - q.x, $0.y - q.y) < 9 } }.count) }
                    if cost < least { least = cost; best = l }
                }
            }
        }
        return best!
    }

    /// The line from a to b, also when it was drawn from b to a.
    func line(_ a: String, _ b: String) -> [CGPoint]? { lines["\(a)>\(b)"] ?? lines["\(b)>\(a)"].map { $0.reversed() } }

    /// A slightly bent line that keeps clear of the other boxes.
    private func route(_ a: String, _ b: String) -> [CGPoint] {
        let ra = boxes[a]!, rb = boxes[b]!
        let p = CGPoint(x: ra.midX, y: ra.midY), q = CGPoint(x: rb.midX, y: rb.midY)
        var best: [CGPoint] = [], fewest = Int.max
        for bow in [0.07, -0.07, 0.25, -0.25, 0.45, -0.45] {
            let c = CGPoint(x: (p.x + q.x) / 2 - (q.y - p.y) * bow, y: (p.y + q.y) / 2 + (q.x - p.x) * bow)
            let pts = (0...80).map { i -> CGPoint in
                let t = Double(i) / 80, u = 1 - t
                return CGPoint(x: u * u * p.x + 2 * u * t * c.x + t * t * q.x, y: u * u * p.y + 2 * u * t * c.y + t * t * q.y)
            }.filter { !ra.insetBy(dx: -10, dy: -10).contains($0) && !rb.insetBy(dx: -14, dy: -14).contains($0) }
            let hits = pts.filter { x in boxes.contains { $0.key != a && $0.key != b && $0.value.insetBy(dx: -14, dy: -14).contains(x) } }.count
            if hits < fewest, pts.count > 1 { best = pts; fewest = hits }
        }
        return best.isEmpty ? [p, q] : best
    }

    /// The view that holds these boxes with room for a sentence: its centre and how close it is.
    func view(of ids: [String]) -> SketchCamera {
        let r = ids.compactMap { boxes[$0] }.reduce(CGRect.null) { $0.union($1) }
        guard !r.isNull else { return SketchCamera(at: CGPoint(x: size.width / 2, y: size.height / 2), zoom: 1) }
        let z = min((size.width - 300) / r.width, (size.height - 330) / r.height)
        return SketchCamera(at: CGPoint(x: r.midX, y: r.midY), zoom: min(1.6, max(0.62, z)))
    }

    /// The top left of a sentence of this size: next to `id`, clear of boxes, tags and lines.
    func bubble(near id: String?, _ b: CGSize, moving: [String], in seen: CGRect) -> CGPoint {
        let r = id.flatMap { boxes[$0] } ?? CGRect(x: size.width / 2, y: size.height / 2, width: 0, height: 0)
        var spots: [CGPoint] = []
        for gap in [18.0, 44, 80] {
            for dx in [0.0, -60, 60, -130, 130] {
                spots.append(CGPoint(x: r.midX - b.width / 2 + dx, y: r.maxY + gap))
                spots.append(CGPoint(x: r.midX - b.width / 2 + dx, y: r.minY - gap - b.height))
            }
            for dy in [0.0, -45, 45] {
                spots.append(CGPoint(x: r.maxX + gap, y: r.midY - b.height / 2 + dy))
                spots.append(CGPoint(x: r.minX - gap - b.width, y: r.midY - b.height / 2 + dy))
            }
        }
        spots.append(CGPoint(x: seen.midX - b.width / 2, y: seen.maxY - b.height - 12))
        func cost(_ p: CGPoint) -> Double {
            let f = CGRect(origin: p, size: b).insetBy(dx: -10, dy: -10)
            var c = 0.0
            if !seen.contains(f) { c += 5000 }
            for (_, box) in boxes where f.intersects(box) { c += 2000 }
            for (k, pts) in lines {
                let n = pts.filter { f.insetBy(dx: -6, dy: -14).contains($0) }.count
                if n > 0 { c += (moving.contains(k) ? 500 : 90) + Double(n) * 3 }
            }
            for l in labels.values where l.spots.contains(where: f.contains) { c += 700 }
            return c + hypot(f.midX - r.midX, f.midY - r.midY) * 0.4
        }
        return spots.min { cost($0) < cost($1) }!
    }
}

/// Follows the drawing: close on the first box, and further back as it grows.
struct SketchCamera: Equatable {
    var at: CGPoint, zoom: Double
    func toScreen(_ p: CGPoint, _ size: CGSize) -> CGPoint { CGPoint(x: (p.x - at.x) * zoom + size.width / 2, y: (p.y - at.y) * zoom + size.height / 2) }
    func fromScreen(_ p: CGPoint, _ size: CGSize) -> CGPoint { CGPoint(x: (p.x - size.width / 2) / zoom + at.x, y: (p.y - size.height / 2) / zoom + at.y) }
    /// The part of the drawing on the screen, without its edges.
    func seen(_ size: CGSize) -> CGRect {
        let w = (size.width - 40) / zoom, h = (size.height - 90) / zoom
        return CGRect(x: at.x - w / 2, y: at.y - h / 2, width: w, height: h)
    }
    static func between(_ a: Self, _ b: Self, _ k: Double) -> Self {
        Self(at: CGPoint(x: a.at.x + (b.at.x - a.at.x) * k, y: a.at.y + (b.at.y - a.at.y) * k), zoom: a.zoom + (b.zoom - a.zoom) * k)
    }
}

/// Plays a sketch. The dot of the reply bubble is the pen: it draws, then opens
/// into the sentence, and the wiped sentence leaves the dot to draw the next thing.
struct SketchPlayer {
    typealias P = CGPoint
    struct Stroke { var points: [P], start: Double, time: Double, node: String?, arrow: String? }
    struct Trip { var points: [P], start: Double, time: Double, text: String?, from: String, to: String }

    static let ring: CGFloat = 15, inset = ReplyBubble.inset
    static let penIn = 0.32, boxTime = 0.55, arrowTime = 0.42, hop = 0.16, land = 0.3

    private(set) var sketch: Sketch
    private(set) var layout: SketchLayout
    /// More steps are still being written: after the last one, wait.
    private(set) var more = false
    /// The user is talking, or is being answered: finish the sentence and wait.
    private(set) var hold = false, holdTime = 0.0
    /// What they said, shown until the answer begins.
    private(set) var heard: String?
    /// The box under the pointer.
    var pointed: String?
    /// Where the pen comes from: the pointer, in the middle's coordinates.
    var origin: P?
    private(set) var step = 0
    /// Seconds in this step, and since the start.
    private(set) var t = 0.0, clock = 0.0
    private(set) var player = ReplyPlayer()
    var paused = false
    /// Seconds since the end; nil while it plays.
    private(set) var ending: Double?

    private(set) var strokes: [Stroke] = []
    private(set) var trips: [Trip] = []
    private(set) var bubbleAt = P.zero
    private var talkAt = 0.0, leaving = false, spoken = 0.0
    private(set) var penFrom: P?
    private(set) var cameraFrom: SketchCamera, cameraTo: SketchCamera
    static let cameraTime = 0.9
    var camera: SketchCamera { .between(cameraFrom, cameraTo, ReplyBubble.smooth(max(0, t) / Self.cameraTime)) }

    static let intro = 0.55, outro = 0.45

    init(_ s: Sketch, size: CGSize) {
        sketch = s
        layout = SketchLayout(s, size: size)
        cameraTo = layout.view(of: s.steps.first?.draw ?? [])
        cameraFrom = cameraTo
        if s.steps.isEmpty { more = true; return }
        begin(0)
        cameraFrom.zoom *= 0.94
    }

    /// Nothing to draw yet: the pen waits in the middle.
    var waiting: Bool { sketch.steps.isEmpty }

    /// More of the script, or an answer put in after this step.
    mutating func update(_ s: Sketch, more: Bool, now: Bool = false) {
        let was = sketch
        sketch = s
        self.more = more
        guard ending == nil, !s.steps.isEmpty else { return }
        if was.steps.isEmpty {
            layout = SketchLayout(s, size: layout.size)
            cameraTo = layout.view(of: s.steps[0].draw ?? [])
            let from = pen?.at ?? .zero, old = cameraFrom
            penFrom = cameraTo.fromScreen(old.toScreen(from, layout.size), layout.size)
            begin(0)
            cameraFrom = cameraTo
            return
        }
        layout.extend(s)
        if step >= s.steps.count || Array(s.steps[...step]) != Array(was.steps[...step]) {  // it came in where we just got to
            step = min(step, s.steps.count - 1)
            restart(step)
        } else if now { hurry() }
    }

    mutating func apply(_ e: LiveSketch) {
        if let s = e.sketch { update(s.cleaned(), more: e.more ?? false, now: e.now ?? false); if e.now == true { heard = nil } }
        if let h = e.heard { heard = h }
        if let h = e.hold, h != hold { hold = h; holdTime = 0; if !h { heard = nil } }
        switch e.do {
        case "pause": paused = true
        case "go_on": paused = false; hurry()
        case "back": paused = false; back()
        case "again": paused = false; restart(0)
        default: break
        }
    }

    /// On to the next step without a jump: a sentence is wiped first.
    mutating func hurry() {
        guard step + 1 < sketch.steps.count else { return }
        paused = false
        if player.phase == .typing || player.phase == .rest { leaving = true; player.clear() } else if player.phase != .wipe { next() }
    }

    private mutating func restart(_ i: Int) {
        guard ending == nil, !waiting else { return }
        penFrom = pen?.at ?? caret
        player = ReplyPlayer()
        begin(i)
    }

    var finished: Bool { (ending ?? 0) >= Self.outro }
    /// 0…1: how dim the screen behind is.
    var veil: Double { ReplyBubble.smooth(clock / Self.intro) * (1 - ReplyBubble.smooth((ending ?? 0) / Self.outro)) }

    private mutating func begin(_ i: Int) {
        step = i
        t = i == 0 && clock == 0 ? -Self.intro * 0.6 : 0
        leaving = false
        spoken = 0
        strokes = []; trips = []
        let st = sketch.steps[i]
        cameraFrom = cameraTo
        cameraTo = layout.view(of: sketch.steps[...i].flatMap { $0.draw ?? [] })
        let z = cameraTo.zoom, seen = cameraTo.seen(layout.size)
        var hand = penFrom, at = 0.0
        /// Time for the hand to get to the next line: longer when it is far.
        func reach(_ q: P, atLeast: Double) -> Double {
            defer { hand = q }
            return hand.map { max(atLeast, min(0.75, hypot(q.x - $0.x, q.y - $0.y) / 900)) } ?? atLeast
        }
        func add(_ points: [P], _ time: Double, node: String? = nil, arrow: String? = nil) {
            at += reach(points[0], atLeast: strokes.isEmpty ? Self.penIn : Self.hop)
            strokes.append(Stroke(points: points, start: at, time: time, node: node, arrow: arrow))
            at += time
            hand = points.last
        }
        func addArrow(_ e: [String]) { if let pts = layout.line(e[0], e[1]) { add(pts, Self.arrowTime, arrow: "\(e[0])>\(e[1])") } }
        for id in st.draw ?? [] {
            add(Self.outline(layout.boxes[id]!, seed: id), Self.boxTime, node: id)
            for e in st.arrows ?? [] where e.contains(id) && !strokes.contains(where: { $0.arrow == "\(e[0])>\(e[1])" }) && drawn(e, by: strokes) {
                addArrow(e)
            }
        }
        for e in st.arrows ?? [] where !strokes.contains(where: { $0.arrow == "\(e[0])>\(e[1])" }) { addArrow(e) }
        let near = st.at ?? st.draw?.last ?? st.tag?.node ?? st.moves?.last?.to ?? st.arrows?.last?.last
        let widest = Sentences.split(st.say).map { BubbleLayout($0.text, shown: 1e4) }
        // The sentence keeps its size on the screen, so it takes less of a drawing seen from close by.
        let size = CGSize(width: ((widest.map(\.widest).max() ?? 0) + 2 * BubbleLayout.padX + 24) / z, height: (widest.map(\.height).max() ?? 42) / z)
        let moving = (st.moves ?? []).flatMap { ["\($0.from)>\($0.to)", "\($0.to)>\($0.from)"] }
        bubbleAt = layout.bubble(near: st.whole == true ? nil : near, size, moving: moving, in: seen)
        if st.whole == true {  // under the whole picture
            let low = layout.boxes.values.map(\.maxY).max() ?? 0
            bubbleAt = P(x: seen.midX - size.width / 2, y: min(low + 46, seen.maxY - size.height))
        }
        talkAt = at + reach(P(x: bubbleAt.x + Self.ring / z, y: bubbleAt.y + BubbleLayout.oneLine / 2 / z), atLeast: Self.land)
        var go = talkAt + 0.35
        let fast = st.whole == true
        for m in st.moves ?? [] {
            guard let pts = layout.line(m.from, m.to) else { continue }
            let d = fast ? 0.42 : min(1.05, max(0.7, Self.length(pts) / 300))
            trips.append(Trip(points: pts, start: go, time: d, text: fast ? nil : m.text, from: m.from, to: m.to))
            go += d + (fast ? 0.05 : 0.22)
        }
    }

    /// When an arrow's words come: after what goes along it, which has words of its own.
    func labelAt(_ e: [String]) -> Double {
        let gone = trips.last { [$0.from, $0.to] == e || [$0.to, $0.from] == e }.map { $0.start + $0.time }
        return (gone ?? strokes.first { $0.arrow == "\(e[0])>\(e[1])" }.map { $0.start + $0.time } ?? 0) + 0.12
    }

    private func drawn(_ e: [String], by s: [Stroke]) -> Bool {
        e.allSatisfy { id in s.contains { $0.node == id } || sketch.steps[..<step].contains { ($0.draw ?? []).contains(id) } }
    }

    mutating func advance(_ dt: Double) {
        if hold { holdTime += dt }
        guard !paused || ending != nil else { return }
        clock += dt
        if ending != nil { ending! += dt; return }
        t += dt
        if waiting { return }
        if !leaving, player.phase == .gone, t >= talkAt - ReplyPlayer.dotTime { player.set(sketch.steps[step].say, fresh: false) }
        player.stays = true
        player.advance(dt)
        if player.phase == .typing || player.phase == .rest || player.phase == .wipe {
            player.settle(height: BubbleLayout(player.text, shown: player.shown).height, dt)
        }
        spoken = player.phase == .typing || player.phase == .rest ? spoken + dt : (player.phase == .dot ? 0 : spoken)
        let last = trips.last.map { $0.start + $0.time + 0.65 } ?? 0
        // After the last sentence the picture stays a little longer: time to look, or to ask.
        let end = step == sketch.steps.count - 1
        if !leaving, player.phase == .rest, spoken >= (end ? 4.0 : 1.0) + 0.2 * Sentences.words(player.text), t >= last, !hold, !(end && more) { leaving = true; player.clear() }
        if leaving, player.phase == .gone { next() }
    }

    mutating func next() { jump(step + 1) }
    mutating func back() { jump(max(0, step - 1)) }
    private mutating func jump(_ i: Int) {
        guard ending == nil, !waiting, i < sketch.steps.count || !more else { return }
        penFrom = pen?.at ?? caret
        player = ReplyPlayer()
        if i < sketch.steps.count { begin(i) } else { ending = 0 }
    }
    mutating func close() { if ending == nil { ending = 0; paused = false } }

    /// Where the bubble's dot rests after the last word.
    var caret: P {
        let l = BubbleLayout(player.text, shown: 1e4)
        return P(x: bubbleAt.x + (l.widest + 2 * BubbleLayout.padX + 8 + BubbleLayout.caret / 2) / cameraTo.zoom,
                 y: bubbleAt.y + (BubbleLayout.oneLine / 2 + CGFloat(max(0, l.lines.count - 1)) * BubbleLayout.lineHeight) / cameraTo.zoom)
    }

    /// The pen, while it is not part of the bubble; its size from 0 to 1.
    var pen: (at: P, scale: Double)? {
        if waiting {
            guard ending == nil else { return nil }
            let mid = P(x: cameraFrom.at.x, y: cameraFrom.at.y)
            return (Self.glide(origin ?? mid, mid, clock / 0.7), ReplyBubble.smooth(clock / 0.25) * (1 + 0.16 * sin(max(0, clock - 0.7) * 4)))
        }
        guard ending == nil, t >= 0, player.phase == .gone || player.phase == .dot, !leaving else { return nil }
        let land = P(x: bubbleAt.x + Self.ring / cameraTo.zoom, y: bubbleAt.y + BubbleLayout.oneLine / 2 / cameraTo.zoom)
        var from = penFrom ?? strokes.first?.points.first ?? land, left = 0.0
        let grow = penFrom == nil ? ReplyBubble.smooth(t / 0.2) : 0.5 + 0.5 * ReplyBubble.smooth(t / 0.2)  // it leaves the bubble as its small dot
        for s in strokes {
            if t < s.start { return (Self.glide(from, s.points[0], (t - left) / max(0.01, s.start - left)), grow) }
            if t < s.start + s.time { return (Self.point(s.points, ReplyBubble.smooth((t - s.start) / s.time)), grow) }
            from = s.points.last!
            left = s.start + s.time
        }
        return (Self.glide(from, land, (t - left) / max(0.01, talkAt - left)), grow)
    }

    // MARK: Geometry

    /// From a to b in a shallow arc, the way a hand moves.
    static func glide(_ a: P, _ b: P, _ x: Double) -> P {
        let k = ReplyBubble.smooth(x), lift = min(40, hypot(b.x - a.x, b.y - a.y) * 0.12) * sin(.pi * k)
        return P(x: a.x + (b.x - a.x) * k, y: a.y + (b.y - a.y) * k - lift)
    }
    static func length(_ p: [P]) -> Double { zip(p, p.dropFirst()).reduce(0) { $0 + hypot($1.1.x - $1.0.x, $1.1.y - $1.0.y) } }
    /// The first part of a line, up to a fraction of its length.
    static func part(_ p: [P], _ k: Double) -> [P] {
        guard k < 1, p.count > 1 else { return p }
        var left = length(p) * max(0, k), out = [p[0]]
        for (a, b) in zip(p, p.dropFirst()) {
            let d = hypot(b.x - a.x, b.y - a.y)
            if d >= left { let f = d == 0 ? 0 : left / d; out.append(P(x: a.x + (b.x - a.x) * f, y: a.y + (b.y - a.y) * f)); break }
            out.append(b); left -= d
        }
        return out
    }
    static func point(_ p: [P], _ k: Double) -> P { part(p, k).last ?? .zero }

    /// A rounded box drawn by hand: a little uneven, and the ends cross.
    static func outline(_ r: CGRect, seed: String) -> [P] {
        let h = Double(seed.unicodeScalars.reduce(7) { ($0 &* 31 &+ Int($1.value)) % 9973 })
        let c = 20.0, w = r.width, he = r.height
        let sides = [w - 2 * c, .pi / 2 * c, he - 2 * c, .pi / 2 * c, w - 2 * c, .pi / 2 * c, he - 2 * c, .pi / 2 * c]
        let round = sides.reduce(0, +)
        func at(_ d0: Double) -> P {
            var d = d0.truncatingRemainder(dividingBy: round), i = 0
            while d > sides[i] { d -= sides[i]; i += 1 }
            func arc(_ cx: Double, _ cy: Double, _ a: Double) -> P { P(x: cx + c * cos(a + d / c), y: cy + c * sin(a + d / c)) }
            switch i {
            case 0: return P(x: r.minX + c + d, y: r.minY)
            case 1: return arc(r.maxX - c, r.minY + c, -.pi / 2)
            case 2: return P(x: r.maxX, y: r.minY + c + d)
            case 3: return arc(r.maxX - c, r.maxY - c, 0)
            case 4: return P(x: r.maxX - c - d, y: r.maxY)
            case 5: return arc(r.minX + c, r.maxY - c, .pi / 2)
            case 6: return P(x: r.minX, y: r.maxY - c - d)
            default: return arc(r.minX + c, r.minY + c, .pi)
            }
        }
        let n = 150, over = 14.0
        return (0...n).map { i in
            let d = (round + over) * Double(i) / Double(n), k = Double(i) / Double(n)
            let p = at(d)
            return P(x: p.x + 1.3 * sin(d / 47 + h) + 0.8 * sin(d / 19 + 2 * h), y: p.y + 1.3 * cos(d / 53 + 3 * h) + 2.4 * (k - 0.5))
        }
    }
}

/// Draws the player's current moment.
struct SketchView: View {
    let player: SketchPlayer
    static let ink = Color(nsColor: NSColor(hex: 0xF6F4EF)), hot = Color(nsColor: NSColor(hex: 0xFF7246))
    static let warm = Color(nsColor: NSColor(hex: 0xFFC9AE))
    static let quiet = 0.30

    var body: some View {
        Canvas { ctx, _ in draw(&ctx) }.frame(width: player.layout.size.width, height: player.layout.size.height)
    }

    /// How bright a part is: full while it is talked about, faded after.
    func light(_ uses: (Sketch.Step) -> Bool) -> Double {
        let steps = player.sketch.steps
        func level(_ i: Int) -> Double { i < 0 ? 1 : steps[i].whole == true || uses(steps[i]) ? 1 : Self.quiet }
        let k = ReplyBubble.smooth(player.t / 0.45)
        return level(player.step - 1) + (level(player.step) - level(player.step - 1)) * k
    }

    static func uses(_ s: Sketch.Step, node id: String) -> Bool {
        (s.draw ?? []).contains(id) || s.at == id || (s.arrows ?? []).contains { $0.contains(id) } || s.tag?.node == id
            || (s.moves ?? []).contains { $0.from == id || $0.to == id }
    }

    func draw(_ ctx: inout GraphicsContext) {
        let p = player, steps = p.sketch.steps
        ctx.opacity = p.ending.map { 1 - ReplyBubble.smooth($0 / (SketchPlayer.outro * 0.8)) } ?? 1
        let screen = ctx, cam = p.camera, size = p.layout.size
        ctx.translateBy(x: size.width / 2, y: size.height / 2)
        ctx.scaleBy(x: cam.zoom, y: cam.zoom)
        ctx.translateBy(x: -cam.at.x, y: -cam.at.y)
        // Arrows, then boxes.
        for (i, s) in steps.enumerated() where i <= p.step {
            for e in s.arrows ?? [] {
                let key = "\(e[0])>\(e[1])"
                guard let pts = p.layout.line(e[0], e[1]) else { continue }
                var k = 1.0
                if i == p.step { guard let st = p.strokes.first(where: { $0.arrow == key }) else { continue }; k = ReplyBubble.smooth((p.t - st.start) / st.time) }
                guard k > 0 else { continue }
                arrow(ctx, pts, k, light { s in (s.arrows ?? []).contains(e) || (s.moves ?? []).contains { ($0.from == e[0] && $0.to == e[1]) || ($0.from == e[1] && $0.to == e[0]) } })
            }
        }
        for (i, s) in steps.enumerated() where i <= p.step {
            for id in s.draw ?? [] {
                guard let n = p.sketch.nodes.first(where: { $0.id == id }), let r = p.layout.boxes[id] else { continue }
                var k = 2.0
                if i == p.step { let st = p.strokes.first { $0.node == id }!; k = (p.t - st.start) / st.time }
                if k > 0 { box(ctx, n, r, k, light { Self.uses($0, node: id) }, bump(id)) }
            }
            if let g = s.tag, let r = p.layout.boxes[g.node] {
                let since = i < p.step ? 9 : p.t - (p.trips.last { $0.to == g.node }.map { $0.start + $0.time } ?? (p.strokes.last.map { $0.start + $0.time } ?? 0) + 0.5)
                if since > 0, i == p.step || !steps[(i + 1)...p.step].contains(where: { $0.tag?.node == g.node }) { tag(ctx, g.text, CGPoint(x: r.midX, y: r.maxY + 2), pop(since), max(0.55, light { $0.tag == g || Self.uses($0, node: g.node) })) }
            }
        }
        for (i, s) in steps.enumerated() where i <= p.step {
            for e in s.arrows ?? [] {
                let key = "\(e[0])>\(e[1])"
                guard s.labels?[key] != nil, let l = p.layout.labels[key] else { continue }
                let k = i < p.step ? 1 : (p.t - p.labelAt(e)) / 0.5
                if k > 0 { words(ctx, l, k, max(0.6, light { ($0.arrows ?? []).contains(e) || ($0.moves ?? []).contains { [$0.from, $0.to] == e || [$0.to, $0.from] == e } })) }
            }
        }
        for trip in p.trips { packet(ctx, trip) }
        if let id = p.pointed, let r = p.layout.boxes[id], p.ending == nil {
            ctx.stroke(path(SketchPlayer.outline(r.insetBy(dx: -9, dy: -9), seed: id + "!")), with: .color(Self.hot), style: StrokeStyle(lineWidth: 2.6, lineCap: .round, lineJoin: .round))
        }
        listening(screen)
        // The sentence, and the pen that becomes it.
        if let pen = p.pen { dot(screen, cam.toScreen(pen.at, size), pen.scale) }
        if p.player.phase == .typing || p.player.phase == .rest || p.player.phase == .wipe {
            var b = screen
            let at = cam.toScreen(p.bubbleAt, size)
            b.translateBy(x: at.x - ReplyBubble.inset, y: at.y - ReplyBubble.inset)
            ReplyBubble(player: p.player, time: p.clock).draw(&b, ReplyBubble.size)
        }
    }

    /// At the foot of the screen: that it hears you, then what it heard.
    func listening(_ c: GraphicsContext) {
        let p = player, show = p.hold ? ReplyBubble.smooth((p.holdTime - 0.3) / 0.25) : 0
        guard show > 0 else { return }
        var c = c
        c.opacity *= show
        let at = CGPoint(x: p.layout.size.width / 2, y: p.layout.size.height - 64)
        let text = p.heard.map { c.resolve(Text($0).font(.system(size: 19, weight: .medium, design: .rounded)).foregroundStyle(Self.ink)) }
        let m = text?.measure(in: CGSize(width: 640, height: 60)) ?? .zero
        let w = m.width + (text == nil ? 0 : 16) + 34
        let r = CGRect(x: at.x - w / 2 - 18, y: at.y - max(44, m.height + 20) / 2, width: w + 36, height: max(44, m.height + 20))
        c.fill(Path(roundedRect: r, cornerRadius: min(22, r.height / 2)), with: .color(.white.opacity(0.13)))
        for i in 0..<3 {
            let k = 0.5 + 0.5 * sin(p.holdTime * 7 - Double(i) * 0.9), d = 5 + 4 * k
            c.fill(Path(ellipseIn: CGRect(x: r.minX + 18 + Double(i) * 13 + 4 - d / 2, y: at.y - d / 2, width: d, height: d)), with: .color(Self.hot.opacity(0.55 + 0.45 * k)))
        }
        if let text { c.draw(text, in: CGRect(x: r.maxX - 18 - m.width, y: at.y - m.height / 2, width: m.width + 1, height: m.height)) }
    }

    /// 0…1 with a small overshoot.
    func pop(_ s: Double) -> Double { s <= 0 ? 0 : 1 - exp(-9 * s) * cos(11 * s) }

    /// A box gives a little when something arrives.
    func bump(_ id: String) -> Double {
        player.trips.filter { $0.to == id }.map { trip in
            let s = player.t - trip.start - trip.time
            return s > 0 && s < 1 ? 0.06 * exp(-6 * s) * sin(16 * s) : 0
        }.reduce(0, +)
    }

    func path(_ pts: [CGPoint]) -> Path { var q = Path(); q.addLines(pts); return q }

    func box(_ c: GraphicsContext, _ n: Sketch.Node, _ r: CGRect, _ k: Double, _ light: Double, _ bump: Double) {
        var c = c
        c.translateBy(x: r.midX, y: r.midY); c.scaleBy(x: 1 + bump, y: 1 + bump); c.translateBy(x: -r.midX, y: -r.midY)
        let pts = SketchPlayer.outline(r, seed: n.id)
        let fill = min(1, max(0, (k - 0.6) / 0.6))
        c.fill(path(pts), with: .color(.white.opacity(0.07 * fill * light)))
        c.opacity *= light
        c.stroke(path(SketchPlayer.part(pts, ReplyBubble.smooth(k))), with: .color(Self.ink), style: StrokeStyle(lineWidth: 3.2, lineCap: .round, lineJoin: .round))
        let show = ReplyBubble.smooth((k - 0.45) / 0.75)
        guard show > 0 else { return }
        // The words write on from the left.
        let text = c.resolve(Text(n.label).font(.system(size: 20, weight: .semibold, design: .rounded)).foregroundStyle(Self.ink))
        let icon = n.icon.flatMap { NSImage(systemSymbolName: $0, accessibilityDescription: nil) != nil ? $0 : nil }
        let room = CGSize(width: r.width - (icon == nil ? 28 : 66), height: r.height - 12)
        let ts = text.measure(in: room), iw: CGFloat = icon == nil ? 0 : 38
        let x = r.midX - (ts.width + iw) / 2
        var w = c
        w.clip(to: Path(CGRect(x: x - 4, y: r.minY, width: (ts.width + iw + 8) * show, height: r.height)))
        if let icon {
            w.draw(Text(Image(systemName: icon)).font(.system(size: 22, weight: .medium)).foregroundStyle(Self.ink), at: CGPoint(x: x + 13, y: r.midY))
        }
        w.draw(text, in: CGRect(x: x + iw, y: r.midY - ts.height / 2, width: ts.width + 1, height: ts.height))
    }

    func arrow(_ c: GraphicsContext, _ pts: [CGPoint], _ k: Double, _ light: Double) {
        var c = c
        c.opacity *= light
        let part = SketchPlayer.part(pts, k)
        let style = StrokeStyle(lineWidth: 3, lineCap: .round, lineJoin: .round)
        c.stroke(path(part), with: .color(Self.ink), style: style)
        let head = ReplyBubble.smooth((k - 0.8) / 0.2)
        guard head > 0, let tip = part.last, part.count > 6 else { return }
        let b = part[part.count - 6], a = atan2(tip.y - b.y, tip.x - b.x)
        for s in [2.6, -2.6] { c.stroke(path([tip, CGPoint(x: tip.x + 15 * head * cos(a + s), y: tip.y + 15 * head * sin(a + s))]), with: .color(Self.ink), style: style) }
    }

    /// They write on from the left, like the names in the boxes.
    func words(_ c: GraphicsContext, _ l: SketchLayout.Label, _ k: Double, _ light: Double) {
        var c = c
        c.opacity *= light
        c.translateBy(x: l.at.x, y: l.at.y); c.rotate(by: .radians(l.angle))
        let r = CGRect(x: -l.size.width / 2, y: -l.size.height / 2, width: l.size.width, height: l.size.height)
        c.clip(to: Path(CGRect(x: r.minX - 2, y: r.minY - 4, width: (r.width + 4) * ReplyBubble.smooth(k), height: r.height + 8)))
        let text = c.resolve(Text(l.text).font(.system(size: SketchLayout.wordsSize, weight: .medium, design: .rounded)).foregroundStyle(Self.warm))
        let m = text.measure(in: CGSize(width: r.width + 2, height: 200))
        c.draw(text, in: CGRect(x: -m.width / 2, y: -m.height / 2, width: m.width + 1, height: m.height))
    }

    func capsule(_ c: GraphicsContext, _ s: String, _ at: CGPoint, size: CGFloat = 16) {
        let text = c.resolve(Text(s).font(.system(size: size, weight: .bold, design: .rounded)).foregroundStyle(.white))
        let m = text.measure(in: CGSize(width: 300, height: 40))
        let r = CGRect(x: at.x - m.width / 2 - 12, y: at.y - m.height / 2 - 6, width: m.width + 24, height: m.height + 12)
        var g = c
        g.addFilter(.shadow(color: Self.hot.opacity(0.55), radius: 12))
        g.fill(Path(roundedRect: r, cornerRadius: r.height / 2), with: .color(Color(nsColor: NSColor(hex: 0xE8501F))))
        c.draw(text, at: at)
    }

    func tag(_ c: GraphicsContext, _ s: String, _ at: CGPoint, _ k: Double, _ light: Double) {
        var c = c
        c.opacity *= light * min(1, k)
        c.translateBy(x: at.x, y: at.y); c.scaleBy(x: k, y: k)
        capsule(c, s, .zero, size: 15)
    }

    func packet(_ c: GraphicsContext, _ trip: SketchPlayer.Trip) {
        let s = player.t - trip.start
        guard s > 0, s < trip.time + 0.18 else { return }
        let k = ReplyBubble.smooth(s / trip.time)
        for i in 1...10 {  // a fading tail
            let q = ReplyBubble.smooth((s - Double(i) * 0.018) / trip.time)
            guard q > 0 else { continue }
            let p = SketchPlayer.point(trip.points, q), r = 6.0 * (1 - Double(i) / 11)
            c.fill(Path(ellipseIn: CGRect(x: p.x - r, y: p.y - r, width: 2 * r, height: 2 * r)), with: .color(Self.hot.opacity(0.5 * (1 - Double(i) / 11))))
        }
        var c = c
        let at = SketchPlayer.point(trip.points, k)
        let size = min(1, pop(s)) * (1 - ReplyBubble.smooth((s - trip.time) / 0.18))
        c.translateBy(x: at.x, y: at.y); c.scaleBy(x: max(0.01, size), y: max(0.01, size))
        if let t = trip.text, !t.isEmpty { capsule(c, t, .zero) } else {
            c.addFilter(.shadow(color: Self.hot, radius: 10))
            c.fill(Path(ellipseIn: CGRect(x: -9, y: -9, width: 18, height: 18)), with: .color(Self.hot))
        }
    }

    /// The same dot the bubble opens from.
    func dot(_ c: GraphicsContext, _ at: CGPoint, _ k: Double) {
        func circle(_ r: CGFloat) -> Path { Path(ellipseIn: CGRect(x: at.x - r, y: at.y - r, width: 2 * r, height: 2 * r)) }
        var s = c
        s.addFilter(.shadow(color: .black.opacity(0.3), radius: 7, y: 3))
        s.fill(circle(SketchPlayer.ring * k), with: .color(.white))
        c.fill(circle(BubbleLayout.caret / 2 * k), with: .color(Color(nsColor: NSColor(hex: 0x0B0C0E))))
    }
}
