import Testing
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
