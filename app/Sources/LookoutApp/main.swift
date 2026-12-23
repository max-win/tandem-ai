import AppKit
import AVFoundation
import Combine
import ScreenCaptureKit
import LookoutClient
import LookoutCore
import SwiftUI

// Tandem: menu-bar app. The bar at the top of the screen is where you ask; this shell is the quiet
// utility around it (popover, onboarding, settings, history).
//
//   Tandem.app                      normal launch
//   LookoutApp --shot popover|onboarding|settings|history [--theme light|dark] [--frame-file PATH]
//                                     render one window with sample data for screenshots
//                                     (no brain connection, no microphone, no prompts)

final class AppDelegate: NSObject, NSApplicationDelegate, NSPopoverDelegate {
    let state = AppState.shared
    var statusItem: NSStatusItem?
    let popover = NSPopover()
    var windows: [String: NSWindow] = [:]
    var labelObserver: Any?

    func applicationDidFinishLaunching(_ n: Notification) {
        // macOS lists an app under Privacy > Microphone only after it has asked once.
        if !CommandLine.arguments.contains("--shot"), !CommandLine.arguments.contains("--sketch") {
            let names = ["notDetermined", "restricted", "denied", "authorized"]
            let log = { (s: String) in
                let dir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/Lookout")
                try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
                let f = dir.appendingPathComponent("permissions.log")
                let line = "\(Date()) microphone \(s)\n"
                if let h = try? FileHandle(forWritingTo: f) { h.seekToEndOfFile(); h.write(Data(line.utf8)); try? h.close() }
                else { try? line.write(to: f, atomically: true, encoding: .utf8) }
            }
            let status = AVCaptureDevice.authorizationStatus(for: .audio)
            log("at launch: \(names[status.rawValue]) | screen \(CGPreflightScreenCaptureAccess()) | accessibility \(AXIsProcessTrusted()) | \(Bundle.main.bundlePath)")
            // Ask once per launch until granted, so macOS lists this exact signed build.
            if !CGPreflightScreenCaptureAccess() { PermissionsModel.requestScreen() }
            if !AXIsProcessTrusted() {
                _ = AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary)
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 5) {
                log("after 5s: screen \(CGPreflightScreenCaptureAccess()) | accessibility \(AXIsProcessTrusted())")
            }
            if status == .notDetermined {
                AVCaptureDevice.requestAccess(for: .audio) { ok in log("request answered: \(ok)") }
            }
        }
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        item.button?.image = LookoutGlyph.image(on: false)
        item.button?.target = self
        item.button?.action = #selector(togglePopover)
        item.button?.setAccessibilityLabel("Tandem")
        statusItem = item

        popover.behavior = .transient
        popover.delegate = self
        popover.contentViewController = NSHostingController(rootView: PopoverView(
            state: state, openSettings: { [weak self] in self?.show("settings") }, openHistory: { [weak self] in self?.show("history") }))

        state.overlay.show()
        state.applyTopBar()
        // The lamp is lit, tinted coral, while the mic is on.
        labelObserver = state.$label.combineLatest(state.$liveVoice, state.$awake).sink { [weak self] (v: (BuddyState, Bool, Bool)) in
            let (s, mic, awake) = v
            guard let b = self?.statusItem?.button else { return }
            b.image = LookoutGlyph.image(on: mic || s != .idle)
            b.contentTintColor = mic ? NSColor(srgbRed: 1, green: 0.384, blue: 0.2, alpha: 1) : nil
            b.setAccessibilityLabel(mic ? (awake ? "Tandem, listening" : "Tandem, waiting for the wake word") : s == .idle ? "Tandem" : "Tandem, \(s.word)")
        }

        if !state.onboarded { show("onboarding") } else { state.connect() }
    }

    func applicationWillTerminate(_ n: Notification) {
        WebPages.restore()
        state.session?.close()
        state.brain.stop()  // only stops a brain this app started
    }

    @objc func togglePopover() {
        guard let b = statusItem?.button else { return }
        if popover.isShown { popover.performClose(nil) } else { popover.show(relativeTo: b.bounds, of: b, preferredEdge: .minY) }
    }

    func show(_ name: String) {
        popover.performClose(nil)
        if let w = windows[name] {
            w.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            return
        }
        let w = AppWindows.make(name, state: state) { [weak self] in
            self?.windows[name]?.close()
            self?.state.connect()
        }
        w.isReleasedWhenClosed = false
        w.center()
        windows[name] = w
        w.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
}

enum AppWindows {
    static func make(_ name: String, state: AppState, onboardingDone: @escaping () -> Void = {}) -> NSWindow {
        let view: AnyView
        var style: NSWindow.StyleMask = [.titled, .closable, .miniaturizable]
        var title = "Tandem"
        switch name {
        case "onboarding":
            view = AnyView(OnboardingView(state: state, finish: onboardingDone))
            style.insert(.fullSizeContentView)
        case "settings":
            view = AnyView(SettingsView(state: state))
            title = "Settings"
            style.insert(.fullSizeContentView)
        case "history":
            view = AnyView(HistoryView(state: state))
            title = "History"
            style.insert(.fullSizeContentView)
        default:
            view = AnyView(PopoverView(state: state).background(.regularMaterial))
        }
        let host = NSHostingController(rootView: view)
        let w = NSWindow(contentViewController: host)
        w.styleMask = style
        w.title = title
        if name == "onboarding" {
            w.titlebarAppearsTransparent = true
            w.titleVisibility = .hidden
        }
        if name == "settings" || name == "history" {
            // Quiet chrome like the mock: no visible title, content runs under the bar.
            w.titleVisibility = .hidden
            w.titlebarAppearsTransparent = true
        }
        return w
    }
}

// MARK: - Entry

let argv = CommandLine.arguments
if let i = argv.firstIndex(of: "--sketch"), i + 1 < argv.count {
    MainActor.assumeIsolated { SketchDemo.run(file: argv[i + 1], argv: argv) }
    exit(0)
}
let app = NSApplication.shared
if let i = argv.firstIndex(of: "--shot"), i + 1 < argv.count {
    Shots.run(name: argv[i + 1], argv: argv)
} else if let i = argv.firstIndex(of: "--icon"), i + 1 < argv.count {
    MainActor.assumeIsolated { Shots.icon(dir: argv[i + 1]) }
} else {
    let delegate = AppDelegate()
    app.delegate = delegate
    app.setActivationPolicy(ProcessInfo.processInfo.environment["LOOKOUT_DOCK"] == "1" ? .regular : .accessory)
    withExtendedLifetime(delegate) { app.run() }
}
