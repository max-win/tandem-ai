import Foundation

/// Pure logic for starting the local brain from the app:
/// which command, and what to tell the user when it fails.
/// The process itself lives in LookoutClient/BrainProcess.swift.
public enum BrainLaunch {
    /// The models named in the brain's settings (~/.config/lookout/config.toml) answer, see and act.
    public static let model = "studio"

    /// Host and port when the brain URL points at this Mac (the only case the app starts a brain).
    public static func localEndpoint(_ urlString: String) -> (host: String, port: Int)? {
        guard let u = URL(string: urlString), let host = u.host?.lowercased(),
              ["127.0.0.1", "localhost", "::1"].contains(host) else { return nil }
        return (host == "localhost" ? "127.0.0.1" : host, u.port ?? 8765)
    }

    /// Where `make app` / `scripts/install.sh` recorded the brain.
    public struct Install: Codable, Equatable, Sendable {
        public var python: String?
        public var root: String?
        public init(python: String? = nil, root: String? = nil) {
            self.python = python
            self.root = root
        }
    }

    public struct Command: Equatable, Sendable {
        public var executable: String
        public var arguments: [String]
    }

    public enum LaunchError: Error, Equatable {
        case notInstalled
    }

    /// The repo root when the app runs from `<root>/app/build/Tandem.app`.
    public static func rootNextTo(bundlePath: String) -> String {
        URL(fileURLWithPath: bundlePath).deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().path
    }

    /// Pick the command: recorded venv Python, then the venv next to the app,
    /// then `uv run` in the repo. `exists` is injected for tests.
    public static func command(install: Install?, bundlePath: String, uvCandidates: [String],
                               host: String, port: Int, providerSpec: String,
                               exists: (String) -> Bool) throws -> Command {
        let serve = ["-m", "lookout.cli", "serve", "--host", host, "--port", String(port), "--provider", providerSpec]
        let nearRoot = rootNextTo(bundlePath: bundlePath)
        let roots = [install?.root, nearRoot].compactMap { $0 }.filter { exists($0 + "/pyproject.toml") }
        let pythons = [install?.python] + roots.map { $0 + "/.venv/bin/python" }
        if let py = pythons.compactMap({ $0 }).first(where: exists) {
            return Command(executable: py, arguments: serve)
        }
        if let root = roots.first, let uv = uvCandidates.first(where: exists) {
            return Command(executable: uv, arguments: ["run", "--quiet", "--project", root, "python"] + serve)
        }
        throw LaunchError.notInstalled
    }

    public static let notInstalledMessage =
        "Tandem could not find its brain. In the Tandem folder, run: make app"

    /// Turn the tail of the brain's log into one plain sentence.
    public static func explain(logTail: String, port: Int) -> String {
        let t = logTail
        if t.contains("No module named") || t.contains("ModuleNotFoundError") {
            return "The brain's Python setup is incomplete. In the Tandem folder, run: make app"
        }
        if t.contains("already in use") || t.contains("Address already in use") || t.contains("Errno 48") {
            return "Port \(port) is taken by another program. Quit it and try again."
        }
        if t.contains("must be private") {
            return "The folder ~/.lookout is shared with other users. Run: chmod 700 ~/.lookout"
        }
        if t.contains("requires a different Python") || t.contains("SyntaxError") {
            return "The brain needs Python 3.11 or newer. Run: make app"
        }
        let last = t.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.last { !$0.isEmpty }
        if let last, !last.isEmpty {
            return "The brain stopped: \(last.prefix(160))"
        }
        return "The brain did not start. See ~/Library/Logs/Lookout/brain.log"
    }
}
