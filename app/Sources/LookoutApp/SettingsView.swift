import LookoutClient
import LookoutCore
import ServiceManagement
import SwiftUI

/// Settings: 700 x 520, sidebar with three pages of grouped forms.
struct SettingsView: View {
    enum Pane: String, CaseIterable, Identifiable {
        case general = "General", voice = "Voice", memory = "Memory", privacy = "Privacy"
        var id: String { rawValue }
        var icon: (String, Color) {
            switch self {
            case .general: return ("gearshape.fill", .gray)
            case .voice: return ("mic.fill", P.canopy)
            case .memory: return ("text.book.closed.fill", P.sky)
            case .privacy: return ("lock.fill", P.landed)
            }
        }
    }

    @ObservedObject var state: AppState
    @StateObject var perms = PermissionsModel()
    @State var pane: Pane? = .general
    @State var mics: [MicDevice] = []
    @State var remembered: [String] = []

    var body: some View {
        NavigationSplitView {
            List(Pane.allCases, selection: $pane) { p in
                Label {
                    Text(p.rawValue).font(T.body)
                } icon: {
                    Image(systemName: p.icon.0).font(.system(size: 10, weight: .semibold)).foregroundStyle(.white)
                        .frame(width: 20, height: 20)
                        .background(RoundedRectangle(cornerRadius: 5).fill(p.icon.1.opacity(0.85)))
                }
                .tag(p)
            }
            .navigationSplitViewColumnWidth(170)
        } detail: {
            Group {
                switch pane ?? .general {
                case .general: general
                case .voice: voice
                case .memory: memory
                case .privacy: privacy
                }
            }
            .formStyle(.grouped)
            .toggleStyle(CanopySwitch())
            .safeAreaInset(edge: .top, spacing: 0) {
                Text((pane ?? .general).rawValue).font(T.title).foregroundStyle(P.ink)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 20).padding(.top, 14)
            }
        }
        .tint(P.canopy)
        .font(T.body)
        .frame(width: 780, height: 600)
    }

    /// A title with an explanation under it.
    func label(_ title: String, _ note: String, color: Color = P.ink2) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
            Text(note).font(T.callout).foregroundStyle(color)
        }
    }

    // MARK: - General

    var general: some View {
        Form {
            Section(header: FormHeader("Startup")) {
                Toggle(isOn: Binding(get: { state.launchAtLogin }, set: { state.setLaunchAtLogin($0) })) {
                    if state.loginNeedsApproval {
                        label("Open Tandem at login", "Waiting for you to allow it in System Settings → Login Items.", color: P.hold)
                    } else {
                        label("Open Tandem at login", "Tandem starts in the menu bar with the mic off.")
                    }
                }
                if state.loginNeedsApproval {
                    Button("Open Login Items") { SMAppService.openSystemSettingsLoginItems() }
                }
            }
            Section(header: FormHeader("Computer use")) {
                Toggle(isOn: $state.computerUse) {
                    label("Let Tandem click and type when I ask",
                          state.computerUse ? "Risky steps are cancelled unless you approve them. Esc twice stops it."
                              : "Off: it looks, points, writes text and opens apps, but never clicks.")
                }
            }
            Section(header: FormHeader("Bar at the top of the screen")) {
                Toggle("Show the bar", isOn: $state.showTopBar)
                if state.showTopBar {
                    Toggle(isOn: $state.autoHideTopBar) {
                        label("Hide it until I need it", "It comes back when the pointer touches the top edge, and when Tandem hears something.")
                    }
                }
            }
            Section {
                HStack(spacing: 12) {
                    LookoutMark(size: 36)
                    label("Tandem \(Lookout.version)", brainStatus)
                    Spacer()
                    if case .unreachable = state.status { Button("Retry") { state.cancelReconnect(); state.connect() } }
                }
            }
        }
        .onAppear { state.refreshLoginItem() }
    }

    var brainStatus: String {
        if let note = state.brainNote { return note }
        switch state.status {
        case .connected: return "Connected"
        case .connecting: return "Connecting"
        case .unreachable(let why): return "Not reachable: \(why)"
        case .off: return "Not connected"
        }
    }

    // MARK: - Voice

    var voice: some View {
        Form {
            Section(header: FormHeader("Listening")) {
                Toggle(isOn: Binding(get: { state.liveVoice }, set: { state.setVoice($0) })) {
                    label("Microphone on", "Stays on until you turn it off. If the sound device changes or the Mac sleeps, Tandem opens it again by itself.")
                }
                Toggle(isOn: $state.wakeWord) {
                    label("Use a wake word", "Only speech that starts with it is answered.")
                }
                if state.wakeWord {
                    TextField(text: $state.wakeName, prompt: Text("Computer")) {
                        label("Wake word", "Two or more syllables work best.")
                    }
                    Picker(selection: $state.wakeIdle) {
                        ForEach(AppState.wakeIdleChoices, id: \.self) { Text(AppState.wakeIdleName($0)).tag($0) }
                    } label: {
                        label("Keep listening for", "After an answer, follow-ups don't need the wake word for this long.")
                    }
                }
                Picker("Microphone", selection: $state.micUID) {
                    Text("System default").tag("")
                    ForEach(mics) { Text($0.name).tag($0.uid) }
                    if !state.micUID.isEmpty, !mics.contains(where: { $0.uid == state.micUID }) {
                        Text("Not connected (using system default)").tag(state.micUID)
                    }
                }
            }
            Section(header: FormHeader("Keys")) {
                LabeledContent("Stop computer use") { Keycap(text: "Esc Esc") }
            }
        }
        .onAppear { mics = MicDevice.all() }
        .onReceive(Timer.publish(every: 3, on: .main, in: .common).autoconnect()) { _ in
            let now = MicDevice.all()
            if now != mics { mics = now }
        }
    }

    // MARK: - Memory

    var memory: some View {
        Form {
            Section(header: FormHeader("What Tandem remembers about you")) {
                if remembered.isEmpty {
                    label("Nothing yet", "Say \u{201C}remember that I like short answers\u{201D} or \u{201C}remember I use Chrome for work\u{201D}.")
                }
                ForEach(remembered, id: \.self) { line in
                    HStack {
                        Text(line).textSelection(.enabled)
                        Spacer()
                        Button { AboutMe.remove(line); remembered = AboutMe.load() } label: { Image(systemName: "trash") }
                            .buttonStyle(.borderless).help("Forget this").accessibilityLabel("Forget: \(line)")
                    }
                }
            }
            Section {
                Text("Kept in a file on this Mac until you remove it, and used in every answer. Passwords and card numbers are never kept.")
                    .font(T.callout).foregroundStyle(P.ink2)
            }
        }
        .onAppear { remembered = AboutMe.load() }
        .onReceive(Timer.publish(every: 2, on: .main, in: .common).autoconnect()) { _ in
            let now = AboutMe.load()
            if now != remembered { remembered = now }
        }
    }

    // MARK: - Privacy

    var privacy: some View {
        Form {
            Section(header: FormHeader("Permissions")) {
                permissionRow("Screen Recording", perms.screen, "Privacy_ScreenCapture")
                permissionRow("Accessibility", perms.accessibility, "Privacy_Accessibility")
                permissionRow("Microphone", perms.microphone, "Privacy_Microphone")
                if !perms.screen {
                    Text("Not in the list? Click + under Screen & System Audio Recording and choose \(Bundle.main.bundlePath). After you turn it on, relaunch Tandem.")
                        .font(T.callout).foregroundStyle(P.ink2).textSelection(.enabled)
                    Button("Relaunch Tandem") { PermissionsModel.relaunch() }
                }
            }
            .onAppear { perms.refresh(); perms.poll() }
            .onDisappear { perms.timer?.invalidate() }
            Section(header: FormHeader("Screen capture")) {
                Toggle(isOn: $state.letModelSeeLookout) {
                    label("Show Tandem in screenshots and recordings", "Off: its bar and replies are hidden from all screen capture, and from the model.")
                }
            }
        }
    }

    func permissionRow(_ name: String, _ ok: Bool, _ pane: String) -> some View {
        LabeledContent(name) {
            HStack {
                Image(systemName: ok ? "checkmark.circle.fill" : "circle").foregroundStyle(ok ? P.landed : P.ink3)
                Button("Open") { PermissionsModel.open(pane) }
            }
        }
    }
}
