import LookoutClient
import LookoutCore
import SwiftUI

/// One page per permission, then "Say hi".
/// 540 x 470, hidden title bar.
struct OnboardingView: View {
    enum Page: Int, CaseIterable { case microphone, screen, accessibility, sayHi }

    @ObservedObject var state: AppState
    @StateObject var perms = PermissionsModel()
    @State var page: Page = .microphone
    @State var replied = false
    var finish: () -> Void = {}

    var body: some View {
        VStack(spacing: 0) {
            art.frame(height: page == .sayHi ? 260 : 200).clipped()
            VStack(alignment: .leading, spacing: 0) {
                progress.padding(.bottom, 14)
                content
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 32)
            .padding(.top, 18)
            .padding(.bottom, 22)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .frame(width: 580, height: 510)
        .background(P.surface)
        .ignoresSafeArea()
        .animation(Theme.Motion.soft, value: page)
        .onAppear { perms.poll(); skipGranted() }
        .onChange(of: granted) { _, g in
            if g, isPermissionPage {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) { next(); skipGranted() }
            }
        }
    }

    var granted: Bool {
        switch page {
        case .microphone: return perms.microphone
        case .screen: return perms.screen
        case .accessibility: return perms.accessibility
        case .sayHi: return false
        }
    }

    var isPermissionPage: Bool { page.rawValue <= Page.accessibility.rawValue }

    func next() {
        if let n = Page(rawValue: page.rawValue + 1) { page = n }
    }

    /// Pass over permission pages that are already granted: onChange only fires
    /// when a value flips, so an already-granted page would otherwise stick.
    func skipGranted() {
        perms.refresh()
        while isPermissionPage, granted { next() }
    }

    var progress: some View {
        HStack(spacing: 10) {
            HStack(spacing: 4) {
                ForEach(Page.allCases, id: \.self) { p in
                    Capsule()
                        .fill(p == page ? P.canopy : p.rawValue < page.rawValue ? P.canopy.opacity(0.5) : P.hairlineStrong)
                        .frame(width: 16, height: 3)
                }
            }
            Text("Step \(page.rawValue + 1) of \(Page.allCases.count)").font(T.caption).foregroundStyle(P.ink3)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Step \(page.rawValue + 1) of \(Page.allCases.count)")
    }

    struct Copy { let title, body, pane, waiting: String }
    var copy: Copy {
        switch page {
        case .microphone:
            return Copy(title: "Let Tandem hear you", body: "Tandem listens only while the mic is on. Audio goes to the speech server in your settings and nowhere else.",
                        pane: "Privacy_Microphone", waiting: "Waiting for Microphone")
        case .screen:
            return Copy(title: "Let Tandem see your screen", body: "Tandem looks at your screen when you ask it something, so it can answer about what is there. Pictures of it go to the model in your settings and nowhere else.",
                        pane: "Privacy_ScreenCapture", waiting: "Waiting for Screen Recording")
        case .accessibility:
            return Copy(title: "Let Tandem use your apps", body: "Accessibility lets Tandem read the text in the app you are using, so its answers quote it exactly.",
                        pane: "Privacy_Accessibility", waiting: "Waiting for Accessibility")
        case .sayHi:
            return Copy(title: "Say hi", body: "Click Start listening in the menu bar, then say \u{201C}Computer\u{201D} and ask. The mic stays on until you click it again.", pane: "", waiting: "")
        }
    }

    @ViewBuilder var content: some View {
        let c = copy
        Text(c.title).font(T.display).tracking(-0.4).foregroundStyle(P.ink).padding(.bottom, 8)
        Text(c.body).font(T.body).foregroundStyle(P.ink2).lineLimit(3).fixedSize(horizontal: false, vertical: true)
            .padding(.bottom, 18)
        if page == .sayHi {
            HStack(spacing: 10) {
                Button("Start using Tandem") {
                    state.onboarded = true
                    finish()
                }
                .buttonStyle(PrimaryButton())
                Button("Skip for now") { state.onboarded = true; finish() }.buttonStyle(LinkButton())
            }
        } else {
            HStack(spacing: 10) {
                Button("Open System Settings") { PermissionsModel.open(c.pane) }.buttonStyle(PrimaryButton())
                Button("Not now") { next() }.buttonStyle(SecondaryButton())
            }
            .padding(.bottom, 14)
            HStack(spacing: 6) {
                if granted {
                    Image(systemName: "checkmark.circle.fill").foregroundStyle(P.landed).font(.system(size: 12))
                    Text("Done").font(T.callout).foregroundStyle(P.ink2)
                } else {
                    ProgressView().controlSize(.mini)
                    Text(c.waiting).font(T.callout).foregroundStyle(P.ink2)
                }
            }
        }
    }

    // MARK: - Art

    @ViewBuilder var art: some View {
        ZStack {
            Theme.Gradient.altitude
            switch page {
            case .microphone:
                ZStack {
                    ForEach(0..<3) { i in
                        Circle().stroke(P.canopy.opacity(0.35 - Double(i) * 0.1), lineWidth: 2)
                            .frame(width: 70 + CGFloat(i) * 34, height: 70 + CGFloat(i) * 34)
                    }
                    LookoutMark(size: 62, active: true).shadow(color: .black.opacity(0.18), radius: 10, y: 5)
                }
            case .screen:
                ZStack {
                    RoundedRectangle(cornerRadius: 8).fill(.white.opacity(0.85))
                        .frame(width: 180, height: 110)
                        .overlay(VStack(alignment: .leading, spacing: 7) {
                            ForEach(0..<4) { i in Capsule().fill(Color.black.opacity(0.12)).frame(width: CGFloat([120, 140, 90, 130][i]), height: 5) }
                        }.padding(.top, 14), alignment: .top)
                        .shadow(color: .black.opacity(0.15), radius: 10, y: 6)
                    CornerBrackets().stroke(P.canopy, lineWidth: 2).frame(width: 206, height: 136)
                    BuddyView(state: .idle).scaleEffect(1.6).offset(x: 62, y: 34)
                }
            case .accessibility:
                ZStack {
                    Text("Search").font(.system(size: 13, weight: .semibold)).foregroundStyle(.black.opacity(0.8))
                        .padding(.horizontal, 14).frame(height: 30)
                        .background(RoundedRectangle(cornerRadius: 8).fill(.white))
                        .shadow(color: .black.opacity(0.12), radius: 6, y: 3)
                    Circle().stroke(P.canopy, lineWidth: 2).frame(width: 40, height: 40).offset(x: 34, y: 14).opacity(0.6)
                    BuddyView(state: .working).scaleEffect(1.6).offset(x: 34 + 11 * 1.6, y: 14 + 11 * 1.6)
                }
            case .sayHi:
                ZStack {
                    ForEach(0..<2) { i in
                        Circle().stroke(P.canopy.opacity(0.3 - Double(i) * 0.12), lineWidth: 2)
                            .frame(width: 96 + CGFloat(i) * 40, height: 96 + CGFloat(i) * 40)
                    }
                    LookoutMark(size: 72, active: true).shadow(color: .black.opacity(0.18), radius: 12, y: 6)
                    if replied {
                        Text("Hi. I'm here when you need me.")
                            .font(T.bubble).foregroundStyle(P.ink)
                            .padding(.vertical, 9).padding(.horizontal, 12)
                            .floatingSurface(Capsule(), material: .regularMaterial)
                            .fixedSize()
                            .offset(x: 130, y: -78)
                    }
                }
            }
        }
        .environment(\.colorScheme, .light)
        .accessibilityHidden(true)
    }
}

struct CornerBrackets: Shape {
    func path(in r: CGRect) -> Path {
        var p = Path()
        let l: CGFloat = 16
        for (c, dx, dy) in [(CGPoint(x: r.minX, y: r.minY), 1.0, 1.0), (CGPoint(x: r.maxX, y: r.minY), -1.0, 1.0),
                            (CGPoint(x: r.minX, y: r.maxY), 1.0, -1.0), (CGPoint(x: r.maxX, y: r.maxY), -1.0, -1.0)]
        {
            p.move(to: CGPoint(x: c.x + l * dx, y: c.y))
            p.addLine(to: c)
            p.addLine(to: CGPoint(x: c.x, y: c.y + l * dy))
        }
        return p
    }
}
