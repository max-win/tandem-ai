import AppKit
import CoreImage
import SwiftUI

/// Puts a sketch over the screen the pointer is on. Esc ends it, space pauses,
/// the arrow keys go to the next step or back one.
public final class SketchStage {
    final class Panel: NSPanel {
        var onKey: ((UInt16) -> Bool)?
        override var canBecomeKey: Bool { true }
        override func keyDown(with e: NSEvent) { if onKey?(e.keyCode) != true { super.keyDown(with: e) } }
    }
    final class Model: ObservableObject { @Published var player: SketchPlayer; init(_ p: SketchPlayer) { player = p } }
    struct Root: View { @ObservedObject var model: Model; var body: some View { SketchView(player: model.player) } }

    var panel: Panel?
    var timer: Timer?
    var last = 0.0
    var model: Model?
    /// The brain's number for what is up now.
    public private(set) var id: Int?
    public var onClose: (() -> Void)?
    /// The step shown, and the box under the pointer.
    public var onStep: ((Int, String?) -> Void)?
    public var visibleToCapture = true { didSet { panel?.sharingType = visibleToCapture ? .readOnly : .none } }
    private var told: (Int, String?)?
    private var restingPointer = NSPoint.zero
    public init() {}
    public var isUp: Bool { panel != nil }
    public var windowNumber: Int? { panel?.windowNumber }

    /// What the brain sent: a new drawing, more of it, an answer, or the end.
    public func handle(_ e: LiveSketch) {
        guard e.on else {
            if e.id == id { model?.player.close() }
            return
        }
        if e.id != id || panel == nil {
            guard let s = e.sketch, e.id != id else { return }  // else: late news about one that was closed
            play(s.cleaned(), id: e.id)
        }
        model?.player.apply(e)
    }

    public func play(_ sketch: Sketch, id: Int? = nil) {
        let old = onClose
        onClose = nil  // the new one takes its place
        close()
        onClose = old
        self.id = id
        guard let screen = NSScreen.screens.first(where: { NSMouseInRect(NSEvent.mouseLocation, $0.frame, false) }) ?? NSScreen.main else { return }
        let model = Model(SketchPlayer(sketch, size: screen.frame.size))
        self.model = model
        told = nil
        restingPointer = NSEvent.mouseLocation
        let o = CGPoint(x: restingPointer.x - screen.frame.minX, y: screen.frame.maxY - restingPointer.y)
        model.player.origin = model.player.cameraFrom.fromScreen(o, screen.frame.size)
        let p = Panel(contentRect: screen.frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        p.level = .screenSaver
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = false
        p.sharingType = visibleToCapture ? .readOnly : .none
        p.isReleasedWhenClosed = false
        p.hidesOnDeactivate = false
        p.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        let all = NSView(frame: NSRect(origin: .zero, size: screen.frame.size))
        let blur = NSVisualEffectView(frame: all.bounds)
        blur.appearance = NSAppearance(named: .darkAqua)
        blur.material = .fullScreenUI
        blur.blendingMode = .behindWindow
        blur.state = .active
        let dim = NSView(frame: all.bounds)
        dim.wantsLayer = true
        dim.layer?.backgroundColor = NSColor(hex: 0x0E1016, alpha: 0.72).cgColor
        let host = NSHostingView(rootView: Root(model: model))
        host.frame = all.bounds
        [blur, dim, host].forEach { all.addSubview($0) }
        blur.alphaValue = 0; dim.alphaValue = 0
        p.contentView = all
        p.onKey = { key in
            switch key {
            case 53: model.player.close()
            case 49: model.player.paused.toggle()
            case 124: model.player.paused = false; model.player.next()
            case 123: model.player.paused = false; model.player.back()
            default: return false
            }
            return true
        }
        panel = p
        p.makeKeyAndOrderFront(nil)
        last = ProcessInfo.processInfo.systemUptime
        let t = Timer(timeInterval: 1.0 / 60, repeats: true) { [weak self] _ in
            guard let self else { return }
            let now = ProcessInfo.processInfo.systemUptime
            model.player.advance(min(0.05, now - self.last))
            self.last = now
            self.look(model, screen.frame)
            blur.alphaValue = model.player.veil
            dim.alphaValue = model.player.veil
            if model.player.finished { self.close() }
        }
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    /// The box under the pointer, once the pointer has been moved; tells the brain what changed.
    private func look(_ model: Model, _ frame: NSRect) {
        let m = NSEvent.mouseLocation, p = model.player
        if restingPointer != .zero, hypot(m.x - restingPointer.x, m.y - restingPointer.y) > 12 { restingPointer = .zero }
        var at: String?
        if restingPointer == .zero, !p.waiting {
            let q = p.camera.fromScreen(CGPoint(x: m.x - frame.minX, y: frame.maxY - m.y), frame.size)
            let there = Set(p.sketch.steps[...p.step].flatMap { $0.draw ?? [] })
            at = p.layout.boxes.first { there.contains($0.key) && $0.value.insetBy(dx: -8, dy: -8).contains(q) }?.key
        }
        if p.pointed != at { model.player.pointed = at }
        if told == nil || told! != (p.step, at) { told = (p.step, at); onStep?(p.step, at) }
    }

    public func close() {
        guard let p = panel else { return }
        timer?.invalidate()
        timer = nil
        panel = nil
        model = nil
        p.orderOut(nil)
        onClose?()
    }

    /// Writes the sketch as raw RGB frames (for ffmpeg), over a picture of a desktop.
    @MainActor public static func film(_ sketch: Sketch, size: CGSize, scale: CGFloat, fps: Double, background: CGImage, only: [Double]? = nil, timeline: [(at: Double, event: LiveSketch)] = [], talk: Talk? = nil,
                                       write: (_ bgra: UnsafeRawBufferPointer, _ width: Int, _ height: Int) -> Void) {
        let W = Int(size.width * scale), H = Int(size.height * scale)
        let film = talk.map(TalkFilm.init)
        let ci = CIImage(cgImage: background)
        let soft = CIContext().createCGImage(ci.clampedToExtent().applyingGaussianBlur(sigma: 22 * scale).cropped(to: ci.extent), from: ci.extent)!
        let ctx = CGContext(data: nil, width: W, height: H, bitsPerComponent: 8, bytesPerRow: W * 4, space: CGColorSpace(name: CGColorSpace.sRGB)!,
                            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        let full = CGRect(x: 0, y: 0, width: W, height: H)
        func draw(_ v: some View) {
            let r = ImageRenderer(content: v)
            r.scale = scale
            if let img = r.cgImage { ctx.draw(img, in: full) }
        }
        var before = 0.0  // seconds of talk before the drawing
        if let film {
            var open = false
            while !open {
                open = film.advance(1 / fps)
                before += 1 / fps
                if let only { if before > (only.last ?? 0) + 0.1 { return }; if !only.contains(where: { abs($0 - before) < 0.5 / fps }) { continue } }
                autoreleasepool {
                    ctx.draw(background, in: full)
                    draw(film.view(size))
                    write(UnsafeRawBufferPointer(start: ctx.data!, count: W * H * 4), W, H)
                }
            }
        }
        var p = SketchPlayer(sketch, size: size)
        var hold = film == nil ? 0.5 : 1.5, now = film == nil ? 0.0 : 0.5, due = timeline
        p.origin = CGPoint(x: size.width * 0.68, y: size.height * 0.72)
        while !p.finished || hold > 0 {
            if p.finished || now < 0.5 { if p.finished { hold -= 1 / fps } } else { p.advance(1 / fps) }
            while let e = due.first, now - 0.5 >= e.at { due.removeFirst(); if e.event.on { p.apply(e.event) } else { p.close() } }
            now += 1 / fps
            let at = now + before
            if p.veil >= 0.99 { film?.covered() }
            _ = p.finished ? film?.advance(1 / fps) : nil
            if let only { if at > (only.last ?? 0) + 0.1 { return }; if !only.contains(where: { abs($0 - at) < 0.5 / fps }) { continue } }
            autoreleasepool {
                ctx.setAlpha(1)
                ctx.draw(background, in: full)
                if let film { draw(film.view(size)) }
                ctx.setAlpha(p.veil)
                ctx.draw(soft, in: full)
                ctx.setFillColor(CGColor(srgbRed: 0x0E / 255.0, green: 0x10 / 255.0, blue: 0x16 / 255.0, alpha: 0.84))
                ctx.fill(full)
                ctx.setAlpha(1)
                if now >= 0.5 {
                    draw(SketchView(player: p))
                }
                write(UnsafeRawBufferPointer(start: ctx.data!, count: W * H * 4), W, H)
            }
        }
    }
}
