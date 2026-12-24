import Testing
import CoreGraphics
@testable import LookoutClient

@Suite struct WebPagesTests {
    @Test func eachAppIsAskedItsOwnWay() {
        #expect(WebPages.flag(frameworks: ["Google Chrome Framework.framework"]) == "AXEnhancedUserInterface")
        #expect(WebPages.flag(frameworks: ["Electron Framework.framework", "Squirrel.framework"]) == "AXManualAccessibility")
        #expect(WebPages.flag(frameworks: ["Sparkle.framework"]) == nil)
    }
}

@Test func theThinCopiesOfADropDownsChoicesAreLeftOut() {
    #expect(AXSearch.isPlaceholder(role: "AXMenuItem", title: "", label: "", height: 5))
    #expect(!AXSearch.isPlaceholder(role: "AXMenuItem", title: "High", label: "", height: 24))
    #expect(!AXSearch.isPlaceholder(role: "AXButton", title: "", label: "", height: 5))
}

@Test func aPermissionDialogIsNeverClicked() {
    func w(_ owner: String) -> [String: Any] {
        ["kCGWindowOwnerName": owner, "kCGWindowAlpha": 1, "kCGWindowBounds": ["X": 100.0, "Y": 100.0, "Width": 200.0, "Height": 200.0] as [String: CGFloat]]
    }
    let on = CGPoint(x: 150, y: 150)
    #expect(Executor.permissionDialog(at: on, in: [w("Notes"), w("UserNotificationCenter")]))  // also when half covered
    #expect(!Executor.permissionDialog(at: CGPoint(x: 10, y: 10), in: [w("UserNotificationCenter")]))
    #expect(!Executor.permissionDialog(at: on, in: [w("Notes")]))
}
