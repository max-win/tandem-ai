import SwiftUI

/// What was asked and answered before a drawing, for a film of it: the bar, the
/// question and the reply bubble, drawn by the views the app shows.
/// `asked` ("What is ...?") is answered after `wait` seconds; `then` asks for the
/// drawing, which opens after `thenWait`.
public struct Talk: Codable {
    public var asked: String, answer: String, wait: Double, then: String, thenWait: Double
}

@MainActor final class TalkFilm {
    private let talk: Talk, bar = TopBarModel(), buddy = BuddyModel()
    private let t0 = BuddyModel.now
    private var now = 0.0, said = 0, answered = 0.0
    private static let wake = 0.8, speaking = 1.9, reading = 1.2

    init(_ t: Talk) {
        talk = t
        buddy.cardMode = true
        buddy.followPointer = false
        bar.live = true; bar.voice = true; bar.awake = false
    }

    /// One frame on. True once the drawing opens.
    func advance(_ dt: Double) -> Bool {
        now += dt
        let first = Self.wake + Self.speaking
        var talking = now > Self.wake && now < first
        if talking { bar.awake = true }
        if said == 0, now >= first { buddy.transcript(talk.asked); said = 1 }
        if said == 1, now >= first + talk.wait { buddy.say(talk.answer); said = 2 }
        if said == 2, answered == 0, buddy.player.phase == .rest { answered = now + Self.reading }
        if said >= 2, answered > 0 {
            talking = now > answered && now < answered + Self.speaking
            if said == 2, now >= answered + Self.speaking { buddy.transcript(talk.then); said = 3 }
        }
        buddy.setMicLevel(talking ? 0.35 + 0.3 * abs(sin(now * 5.3)) * abs(sin(now * 1.9 + 1)) : 0.02)
        buddy.advance(pointer: .zero, now: t0 + now)
        guard said == 3, now >= answered + Self.speaking + max(talk.thenWait, 0.9) else { return false }  // time to read the question
        return true
    }

    func view(_ size: CGSize) -> some View {
        let reply = ReplyRoot.playingSize
        let firstLine = ReplyBubble.size.height - ReplyBubble.inset - BubbleLayout.oneLine / 2
        return ZStack(alignment: .topLeading) {
            Color.clear
            TopBarView(bar: bar, state: .idle, micLevel: buddy.micLevel, filmed: now)
                .offset(x: (size.width - TopBarMetrics.width) / 2, y: 34)
            if said > 0, said < 4 {
                ReplyRoot(buddy: buddy, maxHeight: size.height * 0.7)
                    .offset(x: size.width - reply.width, y: size.height / 2 + firstLine - reply.height)
            }
        }
        .frame(width: size.width, height: size.height)
        .environment(\.colorScheme, .light)
    }

    /// The drawing is up: it covers the reply.
    func covered() { said = 4 }
}
