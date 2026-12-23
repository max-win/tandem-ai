import Foundation
import Testing
@testable import LookoutClient

@Suite struct SketchTests {
    func dns() throws -> Sketch {
        let f = URL(fileURLWithPath: #filePath).deletingLastPathComponent().appendingPathComponent("../../../docs/sketches/dns.json")
        return try Sketch.load(Data(contentsOf: f))
    }

    @Test func aSloppyScriptIsMadeSafe() throws {
        let s = try Sketch.load(Data(#"""
        {"nodes":[{"id":"a","label":"A"},{"id":"b","label":"B"},{"id":"never","label":"N"}],
         "steps":[{"say":"One.","draw":["a","a","ghost"],"tag":{"node":"a","text":""}},
                  {"say":"Two.","draw":["a"],"arrows":[["a","b"],["b","b"],["a","ghost"],["a"]],"moves":[{"from":"b","to":"ghost"}]}]}
        """#.utf8))
        #expect(s.steps[0].draw == ["a"] && s.steps[0].tag == nil)
        #expect(s.steps[1].draw == ["b"] && s.steps[1].arrows == [["a", "b"]] && s.steps[1].moves == [])
        #expect(s.nodes.map(\.id) == ["a", "b"])
    }

    @Test func boxesNeverOverlapAndStayOnTheScreen() throws {
        let size = CGSize(width: 1440, height: 900)
        for n in 1...7 {
            for ring in [false, true] {
                let ids = (0..<n).map { "n\($0)" }
                var arrows = zip(ids, ids.dropFirst()).map { [$0, $1] }
                if ring, n > 2 { arrows.append([ids[n - 1], ids[0]]) }
                let s = Sketch(title: nil, nodes: ids.map { .init(id: $0, label: "Something long", icon: "globe") }, steps: [.init(say: "x", draw: ids, arrows: arrows)])
                let boxes = Array(SketchLayout(s, size: size).boxes.values)
                #expect(boxes.count == n)
                for (i, b) in boxes.enumerated() {
                    #expect(CGRect(origin: .zero, size: size).contains(b))
                    for c in boxes[(i + 1)...] { #expect(!b.intersects(c)) }
                }
            }
        }
    }

    @Test func arrowsKeepTheirWordsClearOfEverything() throws {
        let raw = Data(#"""
        {"nodes":[{"id":"a","label":"A"},{"id":"b","label":"B"}],
         "steps":[{"say":"One.","draw":["a"]},{"say":"Two.","draw":["b"],"arrows":[["a","b","asks"],["b","a"]],"moves":[{"from":"b","to":"a","text":"yes"}]}]}
        """#.utf8)
        let two = try Sketch.load(raw).cleaned()  // cleaned again on its way to the screen
        #expect(two.steps[1].arrows == [["a", "b"], ["b", "a"]] && two.steps[1].labels == ["a>b": "asks", "b>a": "yes"])
        for n in 2...7 {
            for ring in [false, true] {
                let ids = (0..<n).map { "n\($0)" }
                var arrows = zip(ids, ids.dropFirst()).map { [$0, $1, "carries the heat out"] }
                if ring, n > 2 { arrows.append([ids[n - 1], ids[0], "starts over"]) }
                let s = Sketch(title: nil, nodes: ids.map { .init(id: $0, label: "Something", icon: "globe") }, steps: [.init(say: "x", draw: ids, arrows: arrows)]).cleaned()
                let l = SketchLayout(s, size: CGSize(width: 1440, height: 900))
                #expect(l.labels.count == arrows.count)
                for w in l.labels.values { #expect(!w.spots.contains { p in l.boxes.values.contains { $0.contains(p) } }, "\(n) \(ring)") }
            }
        }
    }

    @Test func theSentenceNeverCoversABoxAndThePenNeverJumps() throws {
        var p = SketchPlayer(try dns(), size: CGSize(width: 1440, height: 900))
        var last: CGPoint?, steps = Set<Int>(), seconds = 0.0
        while !p.finished, seconds < 90 {
            p.advance(1.0 / 60)
            seconds += 1.0 / 60
            steps.insert(p.step)
            if p.player.phase == .rest {
                let l = BubbleLayout(p.player.text, shown: 1e4), z = p.cameraTo.zoom
                let b = CGRect(x: p.bubbleAt.x, y: p.bubbleAt.y, width: (l.widest + 32) / z, height: l.height / z)
                #expect(!p.layout.boxes.values.contains { $0.intersects(b) }, "step \(p.step)")
            }
            let now = p.pen?.at
            if let now, let was = last { #expect(hypot(now.x - was.x, now.y - was.y) < 60) }
            last = now
        }
        #expect(p.finished && steps.count == p.sketch.steps.count && seconds < 50)
    }

    @Test func aLongSentenceStaysWhileItIsNeededAndTheDrawingEnds() throws {
        let long = "下次真的流感病毒進來，記憶細胞立刻啟動，抗體秒殺它，這就是整個過程的重點，你不會再生病。"
        let s = Sketch(title: nil, nodes: [.init(id: "a", label: "A", icon: nil)], steps: [.init(say: "x", draw: ["a"]), .init(say: long, whole: true)])
        var p = SketchPlayer(s, size: CGSize(width: 1440, height: 900)), seconds = 0.0
        while !(p.step == 1 && p.player.phase == .rest), seconds < 30 { p.advance(1.0 / 60); seconds += 1.0 / 60 }
        p.apply(LiveSketch(on: true, hold: true))  // the user talks for a long time
        for _ in 0..<(30 * 60) { p.advance(1.0 / 60); #expect(p.player.phase == .rest) }
        p.apply(LiveSketch(on: true, hold: false))
        for _ in 0..<(5 * 60) { p.advance(1.0 / 60) }
        #expect(p.finished)
    }

    @Test func stepsCanBeSkippedRepeatedAndClosed() throws {
        var p = SketchPlayer(try dns(), size: CGSize(width: 1440, height: 900))
        p.next(); p.next(); p.back()
        #expect(p.step == 1)
        p.paused = true
        let t = p.t
        p.advance(1)
        #expect(p.t == t)
        p.close()
        for _ in 0..<60 { p.advance(1.0 / 60) }
        #expect(p.finished)
    }
}
