// swift-tools-version: 6.0
// Speech to text for Tandem: Cohere Transcribe 2.0 on Metal, over a WebSocket and OpenAI's HTTP API.
import PackageDescription

let package = Package(
    name: "lookout-stt",
    platforms: [.macOS("15.0")],
    // MIT, by Bradley Farquharson. Pinned to the version this was tested with.
    dependencies: [.package(url: "https://github.com/BradleyFarquharson/cohere-metal", revision: "3ff826a9d4ffd43a42632aed550627dab60c6408")],
    targets: [
        .executableTarget(name: "lookout-stt", dependencies: [.product(name: "CohereMetal", package: "cohere-metal")]),
    ],
    swiftLanguageModes: [.v5]
)
