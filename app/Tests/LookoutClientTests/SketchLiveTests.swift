import Foundation
import Testing
@testable import LookoutClient

/// A drawing whose script is still coming in, and questions while it is up.
@Suite struct SketchLiveTests {
    let size = CGSize(width: 1440, height: 900)
    let nodes = [Sketch.Node(id: "a", label: "A", icon: nil), .init(id: "b", label: "B", icon: nil), .init(id: "c", label: "C", icon: nil)]
    let links = [["a", "b"], ["b", "c"]]
    var steps: [Sketch.Step] { [.init(say: "First.", draw: ["a"]), .init(say: "Second.", draw: ["b"], arrows: [["a", "b"]]), .init(say: "Third.", draw: ["c"], arrows: [["b", "c"]])] }
    func event(_ s: [Sketch.Step], more: Bool, now: Bool? = nil, extra: Bool = false) -> LiveSketch {
        LiveSketch(on: true, id: 1, sketch: Sketch(nodes: s.isEmpty ? [] : nodes + (extra ? [.init(id: "x", label: "X", icon: nil, extra: true)] : []),
                                                   links: s.isEmpty ? [] : links, steps: s), more: more, now: now)
    }
    /// Runs it, checking that the pen never jumps on the screen.
    func run(_ p: inout SketchPlayer, _ seconds: Double, until done: (SketchPlayer) -> Bool = { _ in false }) {
        var last = p.pen.map { p.camera.toScreen($0.at, size) }
        for _ in 0..<Int(seconds * 60) where !p.finished && !done(p) {
            p.advance(1.0 / 60)
            let now = p.pen.map { p.camera.toScreen($0.at, size) }
            if let now, let was = last { #expect(hypot(now.x - was.x, now.y - was.y) < 90, "step \(p.step) t \(p.t)") }
            last = now
        }
    }

    @Test func itStartsBeforeTheScriptIsDoneAndWaitsForTheRest() {
        var p = SketchPlayer(Sketch(nodes: [], links: [], steps: []), size: size)
        p.origin = CGPoint(x: 1200, y: 700)
        run(&p, 1)
        #expect(p.waiting && p.pen != nil && !p.finished)
        p.apply(event([steps[0]], more: true))
        let a = p.layout.boxes["a"]
        run(&p, 12)
        #expect(p.step == 0 && !p.finished)  // waits
        p.apply(event(steps, more: false))
        #expect(p.layout.boxes["a"] == a)
        run(&p, 40)
        #expect(p.finished && p.step == 2)
    }

    @Test func anAnswerComesNextWithItsOwnBoxAndNothingMoves() {
        var p = SketchPlayer(event(steps, more: false).sketch!.cleaned(), size: size)
        p.apply(event(steps, more: false))
        run(&p, 20) { $0.step == 1 && $0.player.phase == .typing }
        let before = p.layout.boxes
        p.apply(LiveSketch(on: true, id: 1, hold: true))
        run(&p, 10)
        #expect(p.step == 1)  // listens
        p.apply(LiveSketch(on: true, id: 1, heard: "why?"))
        #expect(p.heard == "why?")
        var s = steps
        s.insert(.init(say: "Because.", draw: ["x"], arrows: [["b", "x"]]), at: 2)
        p.apply(event(s, more: false, now: true, extra: true))
        #expect(p.heard == nil)
        run(&p, 3) { $0.step == 2 }
        #expect(p.step == 2 && p.sketch.steps[2].say == "Because.")
        for (k, r) in before { #expect(p.layout.boxes[k] == r) }
        let x = p.layout.boxes["x"]!
        #expect(!before.values.contains { $0.intersects(x) })
        p.apply(LiveSketch(on: true, id: 1, hold: false))
        run(&p, 40)
        #expect(p.finished && p.step == 3)
    }

    @Test func anAnswerThatLandsOnTheShownStepIsPlayedNotMixedIn() {
        var p = SketchPlayer(event(steps, more: false).sketch!.cleaned(), size: size)
        run(&p, 30) { $0.step == 2 && $0.t > 0.5 }
        var s = steps
        s.insert(.init(say: "Because.", at: "b"), at: 2)
        p.apply(event(s, more: false, now: true))
        #expect(p.step == 2 && p.sketch.steps[2].say == "Because.")
        run(&p, 40)
        #expect(p.finished && p.step == 3)
    }

    @Test func sayingWhatToDo() {
        var p = SketchPlayer(event(steps, more: false).sketch!.cleaned(), size: size)
        run(&p, 5) { $0.player.phase == .typing }
        #expect(p.step == 0)
        p.apply(LiveSketch(on: true, do: "go_on")); run(&p, 1)
        #expect(p.step == 1)
        p.apply(LiveSketch(on: true, do: "pause")); run(&p, 20)
        #expect(p.step == 1)
        p.apply(LiveSketch(on: true, do: "back"))
        #expect(p.step == 0 && !p.paused)
        p.apply(LiveSketch(on: true, do: "go_on")); run(&p, 1)
        p.apply(LiveSketch(on: true, do: "again"))
        #expect(p.step == 0)
        run(&p, 40)
        #expect(p.finished)
    }
}
