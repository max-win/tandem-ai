import AppKit
import AVFoundation
import Combine
import LookoutClient
import LookoutCore
import ScreenCaptureKit
import ServiceManagement

enum ConnectionStatus: Equatable { case off, connecting, connected, unreachable(String) }

/// App-wide state. Settings persist in UserDefaults, the conversation in
/// Application Support.
final class AppState: ObservableObject {
    static let shared = AppState()

    /// Open at login (SMAppService); `loginNeedsApproval` when macOS wants a yes in Login Items.
    @Published var launchAtLogin = SMAppService.mainApp.status == .enabled
    @Published var loginNeedsApproval = SMAppService.mainApp.status == .requiresApproval
    /// Open mic answers only speech that starts (or ends) with the wake word.
    @Published var wakeWord: Bool { didSet { Self.writeSwitch(Self.wakeOffFile, on: wakeWord) } }
    @Published var wakeName: String {
        didSet {
            Self.writeWakeName(wakeName)
            topBar.bar.wakeName = Self.shownName(wakeName)
        }
    }
    /// After an answer, follow-ups need no wake word for this many seconds.
    @Published var wakeIdle: Int { didSet { Self.writeWakeIdle(wakeIdle) } }
    static let wakeIdleChoices = [10, 20, 30, 60, 120, 300]
    static func wakeIdleName(_ s: Int) -> String { s < 60 ? "\(s) seconds" : s == 60 ? "1 minute" : "\(s / 60) minutes" }
    /// Computer use: Tandem may click, type and press keys when asked (through the
    /// safety gate). Off, it only looks, points, writes text and opens apps.
    @Published var computerUse: Bool {
        didSet {
            defaults.set(computerUse, forKey: "computerUse")
            if computerUse != oldValue { restartLive() }
        }
    }
    /// Set while Live is restarted on purpose, so its "off" is not taken for a drop.
    var liveRestarting = false
    @Published var autoHideTopBar: Bool { didSet { defaults.set(autoHideTopBar, forKey: "autoHideTopBar"); topBar.autoHide = autoHideTopBar } }
    /// The microphone to use (Core Audio UID); empty = whatever macOS uses.
    @Published var micUID: String {
        didSet {
            defaults.set(micUID, forKey: "micUID")
            guard micUID != oldValue else { return }
            MicEngine.shared.deviceUID = micUID.isEmpty ? nil : micUID
            if liveVoice { mic.recover("microphone changed in Settings") }
        }
    }
    @Published var letModelSeeLookout: Bool {
        didSet {
            defaults.set(letModelSeeLookout, forKey: "seeLookout")
            if letModelSeeLookout != oldValue, status == .connected { connect() }  // the capture filter is set per session
        }
    }
    @Published var onboarded: Bool { didSet { defaults.set(onboarded, forKey: "onboarded") } }

    @Published var status: ConnectionStatus = .off
    @Published var label: BuddyState = .idle
    /// Questions and answers, newest first (Application Support/Lookout/conversations.json).
    @Published var exchanges: [Exchange] = []
    /// Live is on but the brain is gone: trying again with backoff.
    @Published var reconnecting = false
    var retryDelay: Double = 2
    var retryWork: DispatchWorkItem?
    @Published var live = false
    /// The mic is open in the Live session (Live can also run for typed questions only).
    @Published var liveVoice = false
    /// With the mic open: what you say is a request (false: the wake word comes first).
    @Published var awake = true
    /// The brain confirmed the Live session; typed questions wait for this.
    var liveReady = false
    var liveQueued: [String] = []
    @Published var showTopBar: Bool { didSet { defaults.set(showTopBar, forKey: "showTopBar"); applyTopBar() } }
    /// One line about the brain: who runs it, or what went wrong, in plain words.
    @Published var brainNote: String?

    let defaults = UserDefaults.standard
    /// Where the brain is. Not in the UI: `defaults write ai.lookout.app brainURL ...` for development.
    var brainURL: String { defaults.string(forKey: "brainURL") ?? Lookout.defaultBrainURL }
    static let wakeOffFile = ConversationStore.folder.appendingPathComponent("wake-off")
    /// The brain reads this file each time, so a change applies at once.
    static let wakeIdleFile = ConversationStore.folder.appendingPathComponent("wake-idle-seconds")
    static let wakeWordFile = ConversationStore.folder.appendingPathComponent("wake-word")
    static func shownName(_ s: String) -> String {
        let name = s.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        return name.isEmpty ? "Computer" : String(name.prefix(40))
    }
    static func writeWakeName(_ s: String) {
        try? FileManager.default.createDirectory(at: wakeWordFile.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? Data("\(shownName(s))\n".utf8).write(to: wakeWordFile, options: .atomic)
    }
    static func writeWakeIdle(_ s: Int) {
        try? FileManager.default.createDirectory(at: wakeIdleFile.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? Data("\(s)\n".utf8).write(to: wakeIdleFile, options: .atomic)
    }
    static func readWakeIdle() -> Int {
        let s = (try? String(contentsOf: wakeIdleFile, encoding: .utf8)).flatMap { Int($0.trimmingCharacters(in: .whitespacesAndNewlines)) }
        return s.flatMap { wakeIdleChoices.contains($0) ? $0 : nil } ?? 30
    }
    /// A feature is on unless its "-off" file exists (the brain reads the same file).
    static func writeSwitch(_ offFile: URL, on: Bool) {
        let fm = FileManager.default
        if on {
            try? fm.removeItem(at: offFile)
        } else {
            try? fm.createDirectory(at: offFile.deletingLastPathComponent(), withIntermediateDirectories: true)
            fm.createFile(atPath: offFile.path, contents: Data())
        }
    }
    let overlay = OverlayController()
    lazy var topBar: TopBarController = {
        let c = TopBarController(buddy: overlay.model)
        c.autoHide = autoHideTopBar
        c.bar.wakeName = Self.shownName(wakeName)
        c.bar.onSend = { [weak self] t in self?.askLive(t) }
        c.bar.onVoice = { [weak self] on in self?.setVoice(on) }
        c.bar.onStop = { [weak self] in self?.endLive(notify: true) }
        c.bar.onStopWatching = { [weak self] in
            self?.topBar.bar.watching = nil
            self?.session?.stopWatching()
        }
        return c
    }()
    let brain = BrainProcess()
    var session: ClientSession?
    let mic = MicStreamer()
    var audioSeq: UInt32 = 0

    init() {
        let d = UserDefaults.standard
        wakeWord = !FileManager.default.fileExists(atPath: Self.wakeOffFile.path)
        wakeIdle = Self.readWakeIdle()
        wakeName = Self.shownName((try? String(contentsOf: Self.wakeWordFile, encoding: .utf8)) ?? "")
        computerUse = d.bool(forKey: "computerUse")
        autoHideTopBar = d.object(forKey: "autoHideTopBar") as? Bool ?? true
        micUID = d.string(forKey: "micUID") ?? ""
        letModelSeeLookout = d.bool(forKey: "seeLookout")
        onboarded = d.bool(forKey: "onboarded")
        showTopBar = d.object(forKey: "showTopBar") as? Bool ?? true
        MicEngine.shared.deviceUID = micUID.isEmpty ? nil : micUID
        exchanges = ConversationStore.load()
        mic.onRecover = { why, ok in audioLog("mic \(ok ? "reopened" : "reopen failed"): \(why)") }
        NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.didWakeNotification, object: nil, queue: .main) { [weak self] _ in
            self?.didWake()
        }
    }

    // MARK: - Launch at login

    func setLaunchAtLogin(_ on: Bool) {
        do {
            if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
        } catch {
            NSLog("Tandem: login item: %@", "\(error)")
        }
        refreshLoginItem()
        if on && loginNeedsApproval { SMAppService.openSystemSettingsLoginItems() }
    }

    func refreshLoginItem() {
        let st = SMAppService.mainApp.status
        launchAtLogin = st == .enabled
        loginNeedsApproval = st == .requiresApproval
    }

    // MARK: - Staying up

    /// The Mac woke: the audio device and the brain connection may both be stale.
    func didWake() {
        audioLog("woke from sleep (live \(live), mic \(liveVoice))")
        if liveVoice { mic.recover("woke from sleep") }
        if live && status != .connected { retryDelay = 2; reconnectSoon(after: 1) }
    }

    /// Live is on and the brain went away: reconnect, waiting 2, 4, 8 ... 30 s.
    func reconnectSoon(after delay: Double? = nil) {
        guard retryWork == nil else { return }
        reconnecting = true
        let wait = delay ?? retryDelay
        retryDelay = min(retryDelay * 2, 30)
        audioLog("brain: retrying in \(Int(wait)) s")
        let w = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.retryWork = nil
            if self.status == .connected {
                // The session is up; Live may not be.
                if self.live { self.session?.startLive(act: self.computerUse) } else { self.reconnecting = false }
            } else {  // also with Live off: typing must work the next time
                self.connect()
            }
        }
        retryWork = w
        DispatchQueue.main.asyncAfter(deadline: .now() + wait, execute: w)
    }

    func cancelReconnect() {
        retryWork?.cancel()
        retryWork = nil
        reconnecting = false
        retryDelay = 2
    }

    // MARK: - Conversation

    func recordQuestion(_ text: String, spoken: Bool) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        exchanges.insert(Exchange(asked: Date(), question: t, spoken: spoken), at: 0)
        ConversationStore.save(exchanges)
    }

    func recordAnswer(_ text: String) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        exchanges = Conversation.answered(t, in: exchanges)
        ConversationStore.save(exchanges)
    }

    func clearConversations() {
        exchanges.removeAll()
        ConversationStore.save(exchanges)
    }

    // MARK: - Session

    /// Start the local brain if needed (and allowed), then open the session.
    func connect() {
        session?.close()
        session = nil
        status = .connecting
        guard BrainLaunch.localEndpoint(brainURL) != nil else {
            openSession()
            return
        }
        brainNote = brain.running ? nil : "Starting the brain"
        brain.ensure(brainURL: brainURL, providerSpec: BrainLaunch.model) { [weak self] outcome in
            guard let self else { return }
            switch outcome {
            case .started:
                self.brainNote = nil
                self.openSession()
            case .alreadyRunning:
                self.brainNote = self.brain.running ? nil : "Using the brain already running at \(self.brainURL)"
                self.openSession()
            case .failed(let why):
                self.brainNote = why
                self.status = .unreachable(why)
                self.reconnectSoon()
            }
        }
    }

    func openSession() {
        session?.close()
        var cfg = SessionConfig()
        if let u = URL(string: brainURL) { cfg.brainURL = u }
        cfg.mode = .background
        cfg.capture.includeOwnWindows = letModelSeeLookout
        overlay.setVisibleToCapture(letModelSeeLookout)
        topBar.setVisibleToCapture(letModelSeeLookout)
        let s = ClientSession(config: cfg, overlay: overlay)
        s.events.connected = { [weak self, weak s] _ in
            guard let self, let s, self.session === s else { return }
            self.status = .connected
            if self.reconnecting { audioLog("brain: back") }
            self.retryWork?.cancel()
            self.retryWork = nil
            self.reconnecting = false
            self.retryDelay = 2
            if self.live { s.startLive(act: self.computerUse) }  // a reconnect keeps Live on
        }
        s.events.disconnected = { [weak self, weak s] why in
            // A session we closed on purpose reports late; ignore it.
            guard let self, let s, self.session === s else { return }
            self.status = .unreachable(why)
            self.topBar.bar.watching = nil
            // Live stays on (and the mic open) until the user stops it: try again.
            self.liveReady = false
            self.syncTopBar()
            self.reconnectSoon()
        }
        s.events.liveState = { [weak self, weak s] l in
            guard let self, let s, self.session === s else { return }
            if !l.on && self.live {
                self.liveReady = false
                if self.liveRestarting {
                    self.liveRestarting = false  // restartLive already asked for the new one
                } else {
                    // The user did not stop it (that clears `live` first): start it again.
                    self.reconnectSoon()
                }
            }
            if l.on {
                self.liveRestarting = false
                self.liveReady = true
                if !self.liveVoice { self.overlay.model.set(state: .idle) }  // typing only: no listening rings
                let queued = self.liveQueued
                self.liveQueued.removeAll()
                queued.forEach { s.sendText($0) }
            }
        }
        s.events.liveActivity = { [weak self, weak s] a in
            guard let self, let s, self.session === s, a.who == "user" else { return }
            self.topBar.bar.hearing = a.active && self.liveVoice
        }
        s.events.awake = { [weak self, weak s] on in
            guard let self, let s, self.session === s else { return }
            self.awake = on
            self.syncTopBar()
            // Not over "Thinking" or an error.
            if on, self.liveVoice, self.overlay.model.state == .idle { self.overlay.model.set(state: .listening) }
        }
        s.events.watching = { [weak self, weak s] name in
            guard let self, let s, self.session === s else { return }
            self.topBar.bar.watching = name
        }
        s.events.liveTranscript = { [weak self, weak s] t in
            guard let self, let s, self.session === s, t.final == true else { return }
            if t.role == "user" { self.recordQuestion(t.text, spoken: true) } else { self.recordAnswer(t.text) }
        }
        s.events.label = { [weak self] l in
            guard let self else { return }
            let b = BuddyState(label: l.label)
            // The brain says "Listening" when it is ready for input; show that only while the mic is open.
            self.label = (b == .listening && !self.liveVoice) ? .idle : b
        }
        s.events.log = { NSLog("Tandem: %@", $0) }
        status = .connecting
        session = s
        s.start()
    }

    // MARK: - Live

    /// Live on: the mic streams continuously to the live model, which watches
    /// the screen and acts through the same safety gate and modes.
    func setLive(_ on: Bool) {
        if on { setVoice(true) } else { endLive(notify: true) }
    }

    /// Open or close the mic. Opening it starts Live if it is not on yet.
    func setVoice(_ on: Bool) {
        if !on {
            guard liveVoice else { return }
            mic.stop()
            liveVoice = false
            syncTopBar()
            overlay.model.setMicLevel(0)
            overlay.model.set(state: .idle)
            return
        }
        guard !liveVoice else { return }
        mic.onLevel = { [weak self] lv in DispatchQueue.main.async { self?.overlay.model.setMicLevel(lv) } }
        mic.onChunk = { [weak self] c in
            guard let self, self.live, self.liveVoice, self.status == .connected else { return }
            self.audioSeq &+= 1
            self.session?.sendAudio(c, seq: self.audioSeq)
        }
        do { try mic.start() } catch {
            overlay.model.showError("Microphone unavailable")
            return
        }
        liveVoice = true
        if !live { awake = !wakeWord }  // until the brain says; a session already on has said it
        startLiveSession()
        overlay.model.set(state: .listening)
    }

    /// Start the Live session (watching the screen) if it is not on yet.
    func startLiveSession() {
        defer { syncTopBar() }
        guard !live else { return }
        live = true
        liveReady = false
        if let session, status == .connected { session.startLive(act: computerUse) } else if status != .connecting { connect() }
    }

    /// Start Live again with the current switches (computer use), keeping the mic as it is.
    func restartLive() {
        guard live, let session, status == .connected else { return }
        liveRestarting = true
        liveReady = false
        session.stopLive()
        session.startLive(act: computerUse)
    }

    /// A typed question from the top bar: answered by the Live model about what is on screen.
    func askLive(_ text: String) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        overlay.model.transcript(t)
        recordQuestion(t, spoken: false)
        // The brain asks for the user's text context itself (ax.query "text").
        let msg = t
        if live, liveReady, let session, status == .connected {
            session.sendText(msg)
        } else {
            liveQueued.append(msg)
            startLiveSession()
        }
    }

    func endLive(notify: Bool) {
        guard live else { return }
        live = false
        cancelReconnect()
        liveReady = false
        liveQueued.removeAll()
        topBar.bar.watching = nil
        if liveVoice { mic.stop() }
        liveVoice = false
        if notify { session?.stopLive() }
        syncTopBar()
        overlay.model.setMicLevel(0)
        overlay.model.set(state: .idle)
    }

    func syncTopBar() {
        topBar.bar.live = live
        topBar.bar.voice = liveVoice
        if !liveVoice || !liveReady { topBar.bar.hearing = false }  // its end may never be told
        topBar.bar.awake = awake
        overlay.model.asleep = liveVoice && !awake
    }

    func applyTopBar() {
        if showTopBar { topBar.show() } else { topBar.hide() }
    }

}

enum ConversationStore {
    /// Application Support/Lookout, created on first use.
    static let folder: URL = {
        let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("Lookout")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }()
    static var url: URL { folder.appendingPathComponent("conversations.json") }
    static func load() -> [Exchange] {
        guard let d = try? Data(contentsOf: url) else { return [] }
        let dec = JSONDecoder()
        dec.dateDecodingStrategy = .iso8601
        return Conversation.folded((try? dec.decode([Exchange].self, from: d)) ?? [])
    }
    static func save(_ e: [Exchange]) {
        let enc = JSONEncoder()
        enc.dateEncodingStrategy = .iso8601
        if let d = try? enc.encode(Array(e.prefix(500))) { try? d.write(to: url, options: .atomic) }
    }
}

/// ~/Library/Logs/Lookout/audio.log: mic recoveries and reconnects.
func audioLog(_ s: String) {
    let dir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/Lookout")
    try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    let f = dir.appendingPathComponent("audio.log")
    let line = "\(Date()) \(s)\n"
    if let h = try? FileHandle(forWritingTo: f) { h.seekToEndOfFile(); h.write(Data(line.utf8)); try? h.close() }
    else { try? line.write(to: f, atomically: true, encoding: .utf8) }
}

/// Permission checks; none of these prompt.
final class PermissionsModel: ObservableObject {
    @Published var screen = CGPreflightScreenCaptureAccess()
    @Published var accessibility = AXIsProcessTrusted()
    @Published var microphone = AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
    var timer: Timer?

    func poll() {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in self?.refresh() }
    }
    func refresh() {
        screen = CGPreflightScreenCaptureAccess()
        accessibility = AXIsProcessTrusted()
        microphone = AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
    }
    /// macOS lists an app under Microphone (and Screen Recording) only after the
    /// app has asked once, so ask first; open the pane only if still needed.
    static func open(_ pane: String) {
        switch pane {
        case "Privacy_Microphone" where AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined:
            AVCaptureDevice.requestAccess(for: .audio) { _ in }
            return
        case "Privacy_ScreenCapture" where !CGPreflightScreenCaptureAccess():
            requestScreen()
        case "Privacy_Accessibility" where !AXIsProcessTrusted():
            AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue(): true] as CFDictionary)
        default:
            break
        }
        if let u = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(pane)") { NSWorkspace.shared.open(u) }
    }

    /// Ask for Screen Recording. The CoreGraphics request alone does not always
    /// put the app in the list on recent macOS; touching ScreenCaptureKit does.
    static func requestScreen() {
        _ = CGRequestScreenCaptureAccess()
        Task { _ = try? await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true) }
    }

    /// macOS applies a new Screen Recording grant only to a fresh process.
    static func relaunch() {
        let path = Bundle.main.bundlePath
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/bin/sh")
        task.arguments = ["-c", "sleep 1; /usr/bin/open \"$0\"", path]
        try? task.run()
        NSApp.terminate(nil)
    }
}
