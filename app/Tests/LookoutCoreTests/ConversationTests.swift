import Foundation
import Testing
@testable import LookoutCore

@Suite struct ConversationTests {
    let t0 = Date(timeIntervalSince1970: 1_000_000)

    @Test func laterWordsJoinTheQuestionTheyFollow() {
        var list = [Exchange(asked: t0, question: "Ask Claude to fix the tests", spoken: true)]
        for (i, a) in ["On it.", "Claude is done.", "Claude is done.", "All tests pass."].enumerated() {
            list = Conversation.answered(a, in: list, now: t0.addingTimeInterval(Double(i) * 60))
        }
        #expect(list.count == 1)
        #expect(list[0].answer == "On it." && list[0].followUps == ["Claude is done.", "All tests pass."])
        #expect(list[0].said == "On it.\n\nClaude is done.\n\nAll tests pass." && list[0].matches("ALL TESTS"))
    }

    @Test func wordsLongAfterAQuestionStandAlone() {
        let list = Conversation.answered("Still here.", in: [Exchange(asked: t0, question: "Hi", answer: "Hi.", spoken: true)], now: t0.addingTimeInterval(4000))
        #expect(list.count == 2 && list[0].title == "Tandem")
    }

    @Test func oldRowsWithoutAQuestionAreFolded() throws {
        // Newest first, as saved by older versions (no followUps key).
        let json = """
        [{"id":"\(UUID())","asked":1120,"question":"","answer":"Round 2 done.","spoken":false},
         {"id":"\(UUID())","asked":1060,"question":"","answer":"Round 1 done.","spoken":false},
         {"id":"\(UUID())","asked":1000,"question":"Watch Claude","answer":"Watching.","spoken":true}]
        """
        let list = Conversation.folded(try JSONDecoder().decode([Exchange].self, from: Data(json.utf8)))
        #expect(list.count == 1 && list[0].followUps == ["Round 1 done.", "Round 2 done."])
        #expect(Conversation.folded(list) == list)
    }
}
