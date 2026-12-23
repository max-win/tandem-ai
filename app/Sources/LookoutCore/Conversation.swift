import Foundation

/// One question and its answer, spoken or typed, plus what Tandem said later
/// about the same request (watching an agent, a finished job).
public struct Exchange: Identifiable, Codable, Equatable {
    public var id = UUID()
    public var asked: Date
    public var question: String
    public var answer: String = ""
    public var spoken: Bool
    /// Optional so files written before this field still load.
    public var followUps: [String]?

    public init(asked: Date, question: String, answer: String = "", spoken: Bool, followUps: [String]? = nil) {
        self.asked = asked
        self.question = question
        self.answer = answer
        self.spoken = spoken
        self.followUps = followUps
    }

    public var title: String { question.isEmpty ? "Tandem" : question }

    /// Everything Tandem said, in order.
    public var said: String { ([answer] + (followUps ?? [])).filter { !$0.isEmpty }.joined(separator: "\n\n") }

    public func matches(_ query: String) -> Bool {
        question.localizedCaseInsensitiveContains(query) || said.localizedCaseInsensitiveContains(query)
    }

    mutating func add(_ text: String) {
        if answer.isEmpty { answer = text } else if text != answer, followUps?.last != text {
            followUps = Array(((followUps ?? []) + [text]).suffix(20))
        }
    }
}

/// The saved conversation, newest first.
public enum Conversation {
    /// How long after a question Tandem's words still belong to it.
    public static let followUpWindow: TimeInterval = 3600

    public static func answered(_ text: String, in list: [Exchange], now: Date = Date()) -> [Exchange] {
        var out = list
        if let first = out.first, now.timeIntervalSince(first.asked) < followUpWindow {
            out[0].add(text)
        } else {
            out.insert(Exchange(asked: now, question: "", answer: text, spoken: false), at: 0)
        }
        return out
    }

    /// Fold rows without a question, written by older versions, into the
    /// question they followed.
    public static func folded(_ list: [Exchange]) -> [Exchange] {
        var out: [Exchange] = []  // oldest first while folding
        for e in list.sorted(by: { $0.asked < $1.asked }) {
            if e.question.isEmpty, let last = out.last, e.asked.timeIntervalSince(last.asked) < followUpWindow {
                out[out.count - 1].add(e.answer)
                for f in e.followUps ?? [] { out[out.count - 1].add(f) }
            } else {
                out.append(e)
            }
        }
        return out.reversed()
    }
}
