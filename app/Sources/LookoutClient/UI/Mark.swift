import AppKit
import SwiftUI

/// Tandem's mark: two dots under one canopy, you and your guide. One geometry,
/// three uses: the app icon (`LookoutIconArt`), the menu-bar glyph
/// (`LookoutGlyph`) and the in-app mark (`LookoutMark`). Coordinates are in a
/// unit square, y down.
public enum TandemGeometry {
    static func p(_ r: CGRect, _ x: CGFloat, _ y: CGFloat) -> CGPoint { CGPoint(x: r.minX + x * r.width, y: r.minY + y * r.height) }

    static let left: CGFloat = 0.14, right: CGFloat = 0.86, hem: CGFloat = 0.475, top: CGFloat = 0.135
    static let seams: [CGFloat] = [0.14, 0.38, 0.62, 0.86]
    static let dots: [CGFloat] = [0.385, 0.615]
    static let dotY: CGFloat = 0.775, dotR: CGFloat = 0.105

    /// The dome, with three scallops along its hem.
    static func canopy(_ r: CGRect) -> Path {
        var path = Path()
        path.move(to: p(r, left, hem))
        path.addCurve(to: p(r, 0.5, top), control1: p(r, left, 0.27), control2: p(r, 0.30, top))
        path.addCurve(to: p(r, right, hem), control1: p(r, 0.70, top), control2: p(r, right, 0.27))
        for i in stride(from: seams.count - 1, to: 0, by: -1) {
            path.addQuadCurve(to: p(r, seams[i - 1], hem), control: p(r, (seams[i] + seams[i - 1]) / 2, hem - 0.10))
        }
        path.closeSubpath()
        return path
    }

    /// The middle panel, a shade lighter: it makes the dome round.
    static func panel(_ r: CGRect) -> Path {
        var path = Path()
        path.move(to: p(r, seams[1], hem))
        path.addCurve(to: p(r, 0.5, top), control1: p(r, 0.385, 0.29), control2: p(r, 0.43, 0.17))
        path.addCurve(to: p(r, seams[2], hem), control1: p(r, 0.57, 0.17), control2: p(r, 0.615, 0.29))
        path.addQuadCurve(to: p(r, seams[1], hem), control: p(r, 0.5, hem - 0.10))
        path.closeSubpath()
        return path
    }

    static func dot(_ r: CGRect, _ i: Int) -> Path {
        let c = p(r, dots[i], dotY), d = dotR * r.width
        return Path(ellipseIn: CGRect(x: c.x - d, y: c.y - d, width: d * 2, height: d * 2))
    }

    /// From the outer and inner seams down to each dot.
    static func lines(_ r: CGRect) -> Path {
        var path = Path()
        for (seam, dot) in [(0, 0), (1, 0), (2, 1), (3, 1)] {
            path.move(to: p(r, seams[seam], hem))
            path.addLine(to: p(r, dots[dot], dotY))
        }
        return path
    }
}

/// The in-app mark: a small navy tile with the canopy, like the app icon.
public struct LookoutMark: View {
    var size: CGFloat
    var active: Bool
    public init(size: CGFloat = 18, active: Bool = false) { self.size = size; self.active = active }
    public var body: some View {
        LookoutIconArt(tile: true, active: active)
            .frame(width: size, height: size)
            .accessibilityHidden(true)
    }
}

/// The canopy and its two dots on a navy tile. `tile: false` draws the squircle used for the
/// .icns (with the macOS icon margin); `tile: true` fills its frame.
public struct LookoutIconArt: View {
    var tile: Bool
    var active: Bool
    public init(tile: Bool = false, active: Bool = false) { self.tile = tile; self.active = active }

    static let skyTop = Color(nsColor: NSColor(hex: 0x18204A))
    static let skyLow = Color(nsColor: NSColor(hex: 0x3D4A8C))
    static let white = Color(nsColor: NSColor(hex: 0xFFF8EF))
    static let coral = Color(nsColor: NSColor(hex: 0xFF6233))
    static let coralLight = Color(nsColor: NSColor(hex: 0xFF9A70))
    static let coralDeep = Color(nsColor: NSColor(hex: 0xE34A1C))

    public var body: some View {
        GeometryReader { g in
            let s = min(g.size.width, g.size.height)
            let inset = tile ? 0 : s * 100 / 1024          // Apple's icon grid: 824 of 1024
            let t = s - inset * 2
            let shape = RoundedRectangle(cornerRadius: t * (tile ? 0.26 : 0.225), style: .continuous)
            Canvas { ctx, size in draw(ctx, CGRect(origin: .zero, size: size)) }
                .frame(width: t, height: t)
                .background(LinearGradient(colors: [Self.skyTop, Self.skyLow], startPoint: .top, endPoint: .bottom))
                .clipShape(shape)
                .overlay(shape.strokeBorder(.white.opacity(0.10), lineWidth: max(0.5, t * 0.006)))
                .frame(width: g.size.width, height: g.size.height)
        }
    }

    func draw(_ ctx: GraphicsContext, _ r: CGRect) {
        typealias G = TandemGeometry
        let small = r.width < 40  // a thin line would vanish
        ctx.stroke(G.lines(r), with: .color(Self.white.opacity(small ? 0.75 : 0.6)), lineWidth: r.width * (small ? 0.034 : 0.018))
        ctx.fill(G.canopy(r), with: .linearGradient(Gradient(colors: [Self.coral, Self.coralDeep]),
                                                    startPoint: G.p(r, 0.5, G.top), endPoint: G.p(r, 0.5, G.hem)))
        ctx.fill(G.panel(r), with: .linearGradient(Gradient(colors: [Self.coralLight, Self.coral]),
                                                   startPoint: G.p(r, 0.5, G.top), endPoint: G.p(r, 0.5, G.hem)))
        if active {
            var glow = ctx
            glow.addFilter(.blur(radius: r.width * 0.05))
            glow.fill(G.dot(r, 1), with: .color(Self.coral))
        }
        ctx.fill(G.dot(r, 0), with: .color(Self.white))
        ctx.fill(G.dot(r, 1), with: .color(Self.coral))
    }
}

/// Menu-bar glyph, drawn as a template image so macOS tints it for light and
/// dark bars. `on` (the mic is on, or Tandem is at work): the canopy is open and
/// filled; else it is an outline.
public enum LookoutGlyph {
    public static func image(on: Bool, size: CGFloat = 18) -> NSImage {
        let img = NSImage(size: NSSize(width: size, height: size), flipped: true) { rect in
            typealias G = TandemGeometry
            let r = rect.insetBy(dx: -size * 0.13, dy: -size * 0.13).offsetBy(dx: 0, dy: size * 0.015)
            NSColor.black.set()
            let canopy = NSBezierPath(cgPath: G.canopy(r).cgPath)
            canopy.lineJoinStyle = .round
            canopy.lineWidth = size * 0.075
            canopy.stroke()
            if on { canopy.fill() }
            let lines = NSBezierPath()
            lines.lineWidth = size * 0.06
            for (seam, dot) in [(0, 0), (3, 1)] {  // the inner lines would clog at this size
                lines.move(to: G.p(r, G.seams[seam], G.hem))
                lines.line(to: G.p(r, G.dots[dot], G.dotY))
            }
            lines.stroke()
            for i in 0...1 { NSBezierPath(cgPath: G.dot(r, i).cgPath).fill() }
            return true
        }
        img.isTemplate = true
        return img
    }
}
