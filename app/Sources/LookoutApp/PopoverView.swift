import LookoutClient
import LookoutCore
import SwiftUI

/// Menu-bar popover: the mic, computer use and the last few questions. Width 340.
struct PopoverView: View {
    @ObservedObject var state: AppState
    var openSettings: () -> Void = {}
    var openHistory: () -> Void = {}

    var body: some View {
        VStack(spacing: 0) {
            header.padding(.horizontal, 14).padding(.top, 12).padding(.bottom, 10)
            if let note = state.brainNote, state.status != .connected {
                brainProblem(note).padding(.horizontal, 14).padding(.bottom, 10)
            }
            listenButton.padding(.horizontal, 14)
            Text(hint).font(T.caption).foregroundStyle(P.ink3)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 16).padding(.top, 6).padding(.bottom, 12)
            if state.wakeWord {
                Divider().overlay(P.hairline)
                keepListening.padding(.horizontal, 14).padding(.vertical, 8)
            }
            Divider().overlay(P.hairline)
            computerUse.padding(.horizontal, 14).padding(.vertical, 10)
            Divider().overlay(P.hairline)
            recent.padding(14)
            Divider().overlay(P.hairline)
            footer.padding(.horizontal, 14).padding(.vertical, 9)
        }
        .frame(width: 390)
        .background(P.surface.opacity(Theme.Accessibility.reduceTransparency ? 1 : 0))
    }

    var statusText: (String, Color) {
        if state.reconnecting { return ("Reconnecting", P.hold) }
        switch state.status {
        case .off: return ("Not connected", P.ink2)
        case .connecting: return ("Connecting", P.hold)
        case .unreachable: return ("Not reachable", P.cutaway)
        case .connected:
            let s = state.label
            if s == .idle { return !state.liveVoice ? ("Ready", P.ink2) : state.awake ? ("Listening", P.canopy) : ("Waiting for “\(AppState.shownName(state.wakeName))”", P.ink2) }
            return (s.word, s.usesCanopy ? P.ink2 : s.dot)
        }
    }

    var hint: String {
        if state.liveVoice {
            return state.awake ? "Ask anything about your screen." : "Say “\(AppState.shownName(state.wakeName))” before a question."
        }
        return "Or type your question in the bar at the top."
    }

    /// Why the brain is not there, in plain words, with a retry.
    func brainProblem(_ note: String) -> some View {
        let failed: Bool = { if case .unreachable = state.status { return true }; return false }()
        return HStack(alignment: .top, spacing: 8) {
            if failed && !state.reconnecting {
                Image(systemName: "exclamationmark.triangle.fill").font(.system(size: 11)).foregroundStyle(P.cutaway)
            } else {
                ProgressView().controlSize(.mini)
            }
            Text(state.reconnecting ? (state.live ? "Lost the brain. Trying again; the mic stays on." : "Lost the brain. Trying again.") : note)
                .font(T.callout).foregroundStyle(P.ink2).fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
            Spacer(minLength: 0)
            if failed { Button("Retry") { state.cancelReconnect(); state.connect() }.buttonStyle(LinkButton()) }
        }
        .accessibilityElement(children: .combine)
    }

    var header: some View {
        HStack(spacing: 8) {
            LookoutMark(size: 20, active: state.liveVoice)
            Text("Tandem").font(T.headline).foregroundStyle(P.ink)
            Spacer()
            Text(statusText.0).font(T.caption).foregroundStyle(statusText.1)
        }
    }

    /// The one big control: the mic stays open until this is clicked again.
    var listenButton: some View {
        let on = state.liveVoice
        return Button { state.setVoice(!on) } label: {
            HStack(spacing: 10) {
                ZStack {
                    Circle().fill(on ? Color.white.opacity(0.22) : P.canopySoft)
                    Image(systemName: on ? "mic.fill" : "mic").font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(on ? Color.white : P.canopy)
                }
                .frame(width: 30, height: 30)
                VStack(alignment: .leading, spacing: 1) {
                    Text(!on ? "Start listening" : state.awake ? "Listening" : "Mic on, waiting for “\(AppState.shownName(state.wakeName))”").font(T.headline)
                        .foregroundStyle(on ? Color.white : P.ink)
                    Text(on ? "Click to stop. Stays on until you do." : "Tandem hears you and sees your screen.")
                        .font(T.caption).foregroundStyle(on ? Color.white.opacity(0.85) : P.ink2)
                }
                Spacer()
                if on {
                    RoundedRectangle(cornerRadius: 2).fill(Color.white).frame(width: 9, height: 9)
                        .padding(8).background(Circle().fill(Color.white.opacity(0.22)))
                }
            }
            .padding(.horizontal, 10)
            .frame(height: 56)
            .background(
                RoundedRectangle(cornerRadius: Theme.Radius.card)
                    .fill(on ? AnyShapeStyle(LinearGradient(colors: [P.canopyHi, P.canopy], startPoint: .top, endPoint: .bottom))
                             : AnyShapeStyle(P.surfaceSunken)))
            .overlay(RoundedRectangle(cornerRadius: Theme.Radius.card).stroke(on ? Color.clear : P.hairline, lineWidth: 0.5))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .animation(Theme.Motion.snappy, value: on)
        .accessibilityLabel(on ? "Stop listening" : "Start listening")
    }

    var computerUse: some View {
        VStack(alignment: .leading, spacing: 4) {
            Toggle(isOn: $state.computerUse) {
                HStack(spacing: 8) {
                    Image(systemName: "cursorarrow.click.2").font(.system(size: 11.5)).foregroundStyle(P.ink2).frame(width: 16)
                    Text("Computer use").font(T.body).foregroundStyle(P.ink)
                }
            }
            .toggleStyle(CanopySwitch())
            .frame(height: 25)
            Text(state.computerUse ? "Clicks and types when you ask. Press Esc twice to stop it." : "Off: it looks, points and writes text, but never clicks.")
                .font(T.caption).foregroundStyle(P.ink3).padding(.leading, 24)
        }
    }

    /// How long follow-ups need no wake word.
    var keepListening: some View {
        HStack(spacing: 8) {
            Image(systemName: "timer").font(.system(size: 11.5)).foregroundStyle(P.ink2).frame(width: 16)
            Text("Keep listening for").font(T.body).foregroundStyle(P.ink)
            Spacer()
            Picker("Keep listening for", selection: $state.wakeIdle) {
                ForEach(AppState.wakeIdleChoices, id: \.self) { Text(AppState.wakeIdleName($0)).tag($0) }
            }
            .labelsHidden().pickerStyle(.menu).fixedSize()
        }
        .frame(height: 25)
        .help("After an answer, follow-ups don't need the wake word for this long.")
    }

    var recent: some View {
        VStack(alignment: .leading, spacing: 8) {
            SectionHeader(text: "Recent", trailing: state.exchanges.isEmpty ? nil
                          : AnyView(Button("See all", action: openHistory).buttonStyle(LinkButton())))
            if state.exchanges.isEmpty {
                Text("Nothing yet. Turn on the mic and ask about what is on your screen.")
                    .font(T.callout).foregroundStyle(P.ink2).fixedSize(horizontal: false, vertical: true)
            }
            ForEach(state.exchanges.prefix(3)) { e in
                VStack(alignment: .leading, spacing: 2) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Image(systemName: e.spoken ? "mic" : "keyboard").font(.system(size: 9)).foregroundStyle(P.ink3).frame(width: 12)
                        Text(e.title)
                            .font(T.headline).foregroundStyle(P.ink).lineLimit(1).truncationMode(.tail)
                        Spacer()
                        Text(ago(e.asked)).font(T.caption).foregroundStyle(P.ink3)
                    }
                    if !e.answer.isEmpty {
                        Text(e.answer).font(T.callout).foregroundStyle(P.ink2).lineLimit(2)
                            .padding(.leading, 18)
                    }
                }
                .accessibilityElement(children: .combine)
            }
        }
    }

    var footer: some View {
        HStack(spacing: 14) {
            Button("Settings", action: openSettings).buttonStyle(LinkButton())
            Spacer()
            Button("Quit") { NSApp.terminate(nil) }.buttonStyle(LinkButton())
        }
    }

    func ago(_ d: Date) -> String {
        let s = Date().timeIntervalSince(d)
        if s < 60 { return "now" }
        if s < 3600 { return "\(Int(s / 60)) m" }
        if s < 86400 { return "\(Int(s / 3600)) h" }
        let f = DateFormatter()
        f.dateFormat = "EEE"
        return f.string(from: d)
    }
}
