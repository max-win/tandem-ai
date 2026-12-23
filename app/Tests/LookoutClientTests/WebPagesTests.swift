import Testing
@testable import LookoutClient

@Suite struct WebPagesTests {
    @Test func eachAppIsAskedItsOwnWay() {
        #expect(WebPages.flag(frameworks: ["Google Chrome Framework.framework"]) == "AXEnhancedUserInterface")
        #expect(WebPages.flag(frameworks: ["Electron Framework.framework", "Squirrel.framework"]) == "AXManualAccessibility")
        #expect(WebPages.flag(frameworks: ["Sparkle.framework"]) == nil)
    }
}
