import AppKit
import LookoutClient
import SwiftUI

/// `LookoutApp --sketch FILE.json`: play a sketch over the screen (Esc ends it).
/// `... --film BACKGROUND.png [--at 2.5,8] [--talk TALK.json]`: write raw RGBA frames to stdout, 1920 x 1200 at 60 a second.
enum SketchDemo {
    @MainActor static func run(file: String, argv: [String]) {
        // FILE.jsonl: what a brain sent, one {"at": seconds, "event": {...}} a line.
        struct Line: Decodable { var at: Double, event: LiveSketch }
        let lines = file.hasSuffix(".jsonl") ? (try? String(contentsOfFile: file, encoding: .utf8))?.split(separator: "\n").compactMap { try? JSONDecoder().decode(Line.self, from: Data($0.utf8)) } ?? [] : []
        guard let data = FileManager.default.contents(atPath: file), let sketch = lines.first?.event.sketch ?? (try? Sketch.load(data)) else {
            FileHandle.standardError.write(Data("cannot read \(file)\n".utf8)); exit(1)
        }
        func value(_ flag: String) -> String? { argv.firstIndex(of: flag).flatMap { $0 + 1 < argv.count ? argv[$0 + 1] : nil } }
        if let bg = value("--film") {
            guard let img = NSImage(contentsOfFile: bg)?.cgImage(forProposedRect: nil, context: nil, hints: nil) else { exit(1) }
            let at = value("--at")?.split(separator: ",").compactMap { Double($0) }
            let talk = value("--talk").flatMap { FileManager.default.contents(atPath: $0) }.flatMap { try? JSONDecoder().decode(Talk.self, from: $0) }
            if talk != nil { setenv("LOOKOUT_SOLID", "1", 1) }  // glass cannot be drawn without a screen
            SketchStage.film(sketch, size: CGSize(width: 1440, height: 900), scale: 4.0 / 3, fps: 60, background: img, only: at, timeline: lines.map { ($0.at, $0.event) }, talk: talk) { b, _, _ in
                fwrite(b.baseAddress, 1, b.count, stdout)
            }
            exit(0)
        }
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let stage = SketchStage()
        stage.onClose = { exit(0) }
        stage.play(sketch)
        if let n = stage.windowNumber { print("window \(n)") }
        withExtendedLifetime(stage) { app.run() }
    }
}
