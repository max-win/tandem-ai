import AppKit
import LookoutClient
import LookoutCore
import SwiftUI

/// `LookoutApp --shot NAME`: render one window with sample data so the
/// design can be checked against the mock. No brain, no microphone, no prompts.
enum Shots {
    static var keep: [AnyObject] = []

    static func run(name: String, argv: [String]) {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        if let i = argv.firstIndex(of: "--theme"), i + 1 < argv.count {
            app.appearance = NSAppearance(named: argv[i + 1] == "dark" ? .darkAqua : .aqua)
        }
        let state = sample()
        let w: NSWindow
        switch name {
        case "popover":
            let host = NSHostingView(rootView: PopoverView(state: state)
                .background(P.surface)
                .clipShape(RoundedRectangle(cornerRadius: Theme.Radius.popover))
                .overlay(RoundedRectangle(cornerRadius: Theme.Radius.popover).stroke(P.hairline, lineWidth: 0.5)))
            let size = host.fittingSize
            w = NSWindow(contentRect: NSRect(origin: .zero, size: size), styleMask: [.borderless], backing: .buffered, defer: false)
            w.isOpaque = false
            w.backgroundColor = .clear
            w.contentView = host
        case "onboarding-sayhi":
            w = AppWindows.make("onboarding", state: state)
            w.contentViewController = NSHostingController(rootView: OnboardingView(state: state, page: .sayHi, replied: true))
            w.titlebarAppearsTransparent = true
            w.titleVisibility = .hidden
        case "onboarding":
            w = AppWindows.make("onboarding", state: state)
            w.contentViewController = NSHostingController(rootView: OnboardingView(state: state, page: .screen))
            w.titlebarAppearsTransparent = true
            w.titleVisibility = .hidden
        case "settings-voice":
            w = AppWindows.make("settings", state: state)
            w.contentViewController = NSHostingController(rootView: SettingsView(state: state, pane: .voice))
        default:
            w = AppWindows.make(name, state: state)
        }
        w.level = .floating
        w.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        w.center()
        w.orderFrontRegardless()
        keep.append(w)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) {
            let mainH = CGDisplayBounds(CGMainDisplayID()).height
            let f = w.frame
            let s = String(format: "%.0f,%.0f,%.0f,%.0f", f.minX, mainH - f.maxY, f.width, f.height)
            // Window id for `screencapture -l` (captures only this window).
            if let i = argv.firstIndex(of: "--frame-file"), i + 1 < argv.count {
                try? String(w.windowNumber).write(toFile: argv[i + 1], atomically: true, encoding: .utf8)
            }
            print("window \(w.windowNumber) \(s)")
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 4) { exit(0) }
        app.run()
    }

    /// `LookoutApp --icon DIR`: write DIR/Tandem.iconset (feed it to iconutil).
    @MainActor static func icon(dir: String) {
        let set = URL(fileURLWithPath: dir).appendingPathComponent("Tandem.iconset")
        try? FileManager.default.createDirectory(at: set, withIntermediateDirectories: true)
        for pt in [16, 32, 128, 256, 512] {
            for scale in [1, 2] {
                let px = CGFloat(pt * scale)
                let r = ImageRenderer(content: LookoutIconArt().frame(width: px, height: px))
                r.scale = 1
                guard let cg = r.cgImage, let png = NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:]) else { continue }
                let name = scale == 1 ? "icon_\(pt)x\(pt).png" : "icon_\(pt)x\(pt)@2x.png"
                try? png.write(to: set.appendingPathComponent(name))
            }
        }
        // Previews to check by eye: the menu-bar glyph (as macOS tints it) and the pointer.
        let states: [BuddyState] = [.working, .waiting, .error, .done]
        let preview = VStack(spacing: 0) {
            ForEach([Color.white, Color(white: 0.16)], id: \.self) { bg in
                HStack(spacing: 18) {
                    ForEach([false, true], id: \.self) { on in
                        Image(nsImage: LookoutGlyph.image(on: on)).renderingMode(.template)
                            .foregroundStyle(bg == .white ? Color.black : Color.white)
                    }
                    ForEach(states, id: \.self) { st in BuddyView(state: st) }
                    LookoutMark(size: 20); LookoutMark(size: 28); LookoutMark(size: 28, active: true); LookoutMark(size: 96)
                }
                .padding(14).background(bg)
            }
        }
        let r = ImageRenderer(content: preview)
        r.scale = 4
        if let cg = r.cgImage, let png = NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:]) {
            try? png.write(to: URL(fileURLWithPath: dir).appendingPathComponent("preview.png"))
        }
        print(set.path)
    }

    /// Sample conversation for the screenshots. Never saved to disk.
    static func sample() -> AppState {
        let s = AppState.shared
        s.status = .connected
        s.label = .idle
        s.liveVoice = ProcessInfo.processInfo.environment["SHOT_LISTENING"] != nil
        s.awake = ProcessInfo.processInfo.environment["SHOT_ASLEEP"] == nil
        if ProcessInfo.processInfo.environment["SHOT_ACT"] != nil { s.computerUse = true }
        let now = Date()
        s.exchanges = [
            Exchange(asked: now.addingTimeInterval(-40), question: "Computer, what does this error mean?",
                     answer: "The build can't find the module LookoutCore. Run swift build once from the app folder and it will be there.", spoken: true,
                     followUps: ["The build is running now.", "It passed. All 97 tests are green."]),
            Exchange(asked: now.addingTimeInterval(-900), question: "Which of these flights is cheapest?",
                     answer: "The 7:40 United one, at $212. It has one stop in Denver.", spoken: true),
            Exchange(asked: now.addingTimeInterval(-7200), question: "Summarise this page in two lines",
                     answer: "It is the release notes for Xcode 27. The main change is a faster Swift build and a new preview canvas.", spoken: false),
            Exchange(asked: now.addingTimeInterval(-90000), question: "系統，這個按鈕是做什麼的？",
                     answer: "它會把目前的草稿另存為範本。", spoken: true),
        ]
        return s
    }
}

struct VisualEffect: NSViewRepresentable {
    let material: NSVisualEffectView.Material
    func makeNSView(context: Context) -> NSVisualEffectView {
        let v = NSVisualEffectView()
        v.material = material
        v.blendingMode = .behindWindow
        v.state = .active
        return v
    }
    func updateNSView(_ v: NSVisualEffectView, context: Context) {}
}
