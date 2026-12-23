import CoreGraphics
import Foundation
import Testing
@testable import LookoutClient
@testable import LookoutCore

@Suite struct MarkTests {
    let screen = CGSize(width: 1440, height: 900)

    @Test func wordsGoUnderTheBoxAndAboveItNearTheBottom() {
        let top = MarkLayout(rect: CGRect(x: 600, y: 100, width: 80, height: 20), screen: screen)
        #expect(top.below && top.label.minY > top.box.maxY)
        let low = MarkLayout(rect: CGRect(x: 600, y: 860, width: 80, height: 20), screen: screen)
        #expect(!low.below && low.label.maxY < low.box.minY)
    }

    @Test func wordsStayOnTheScreenAtTheSides() {
        for x in [0.0, 1420] {
            let l = MarkLayout(rect: CGRect(x: x, y: 300, width: 20, height: 20), screen: screen)
            #expect(l.label.minX >= 0 && l.label.maxX <= 1440)
        }
    }

    @Test func guideMessageDecodes() throws {
        let on = try JSONDecoder().decode(LiveGuide.self, from: Data(#"{"on":true,"step":2,"text":"Click","x":1,"y":2,"w":3,"h":4}"#.utf8))
        #expect(on.step == 2 && on.w == 3)
        #expect(try !JSONDecoder().decode(LiveGuide.self, from: Data(#"{"on":false}"#.utf8)).on)
    }

    @Test func aboutMeLosesOnlyTheLineTakenOut() throws {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("about-\(UUID().uuidString).txt")
        defer { try? FileManager.default.removeItem(at: url) }
        #expect(AboutMe.load(url).isEmpty)
        try Data("Short answers\n\nUses Chrome\n".utf8).write(to: url)
        AboutMe.remove("Short answers", url)
        #expect(AboutMe.load(url) == ["Uses Chrome"])
    }

    @Test func nothingSaysListeningWhileTheWakeWordIsNeeded() {
        let m = BuddyModel()
        m.asleep = true
        m.set(state: .listening)
        #expect(m.state == .idle && m.labelText.isEmpty)
        m.set(state: .thinking)
        #expect(m.state == .thinking)
        m.asleep = false
        m.set(state: .listening)
        #expect(m.state == .listening)
        m.asleep = true
        #expect(m.state == .idle)
    }

    @Test func theBarMayHideWhileTheOpenMicHearsNothing() {
        let b = TopBarModel()
        #expect(!b.inUse)
        b.live = true
        #expect(b.inUse)  // typed questions: the Stop button stays
        b.voice = true
        b.awake = false
        #expect(!b.inUse)
        b.hearing = true
        #expect(b.inUse)
        b.hearing = false
        b.awake = true
        #expect(b.inUse)
    }
}
