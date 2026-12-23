import Testing
@testable import LookoutClient

@Suite struct ReplyPlayerTests {
    func texts(_ s: String) -> [String] { Sentences.split(s).map(\.text) }

    /// Steps at 60 Hz and returns the order of sentences seen in the bubble.
    func play(_ p: inout ReplyPlayer, _ seconds: Double) -> [String] {
        var seen: [String] = []
        for _ in 0..<Int(seconds * 60) {
            p.advance(1.0 / 60)
            if p.phase == .typing, !p.text.isEmpty, seen.last != p.text { seen.append(p.text) }
        }
        return seen
    }

    @Test func splitsSentences() {
        #expect(texts("Done. All 10 tests pass! Next?") == ["Done.", "All 10 tests pass!", "Next?"])
        #expect(texts("I ran test_pal.py on Python 3.12 now.") == ["I ran test_pal.py on Python 3.12 now."])
        #expect(texts("Use a tool, e.g. ruff. OK.") == ["Use a tool, e.g. ruff.", "OK."])
        #expect(texts("好的。我已经打开了！“行。”还有吗？") == ["好的。", "我已经打开了！", "“行。”", "还有吗？"])
        #expect(texts("Two things:\n- **First** one\n1. Second `x`") == ["Two things:", "First one", "1. Second x"])
    }

    @Test func cutsDoNotMoveWhileStreaming() {
        let full = "This is a rather long sentence that keeps going on and on with many words in it, and then a clause, "
            + "and then yet more words that nobody needed. Short one. 3.5 is a number. 然后说中文，没问题。好。"
        let end = Sentences.split(full)
        for n in 1...full.count {
            for (i, p) in Sentences.split(String(full.prefix(n))).enumerated() where p.closed { #expect(p.text == end[i].text) }
        }
        #expect(end.allSatisfy { $0.text.count < 160 })
    }

    @Test func playsOneSentenceAtATimeThenLeaves() {
        var p = ReplyPlayer()
        p.set("Yes, I switched it. Anything else?", fresh: true)
        #expect(play(&p, 5) == ["Yes, I switched it.", "Anything else?"])
        #expect(p.phase == .rest)
        _ = play(&p, 8)
        #expect(p.phase == .gone)
    }

    @Test func streamedTextTypesOnWithoutStartingAgain() {
        var p = ReplyPlayer()
        p.ask()
        _ = play(&p, 1)
        #expect(p.phase == .dot)
        p.set("Yes, I", fresh: true)
        _ = play(&p, 0.5)
        let before = p.shown
        p.set("Yes, I can hear you.", fresh: false)
        _ = play(&p, 0.1)
        #expect(p.phase == .typing && p.shown > before)
        _ = play(&p, 1.5)
        #expect(p.phase == .rest && p.text == "Yes, I can hear you.")
    }

    @Test func aNewReplyWipesTheOldOne() {
        var p = ReplyPlayer()
        p.set("Old reply here.", fresh: true)
        _ = play(&p, 1)
        p.set("New reply.", fresh: true)
        #expect(p.phase == .wipe && p.text == "Old reply here.")
        #expect(play(&p, 2).last == "New reply.")
    }

    @Test func linesStayWithinTheBubble() {
        let s = "Yes, I switched it to the second ingest and then checked that all of them work."
        let l = BubbleLayout(s, shown: Double(s.count))
        #expect(l.lines.count > 1 && l.widest <= BubbleLayout.maxText)
        #expect(l.lines.joined() == s)
    }
}
