import Foundation

/// What the user told Tandem to remember: one line each, in a file the brain
/// writes (src/lookout/live/prefs.py) and Settings can take lines out of.
public enum AboutMe {
    public static let file = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Application Support/Lookout/about-me.txt")

    public static func load(_ url: URL = file) -> [String] {
        let text = (try? String(contentsOf: url, encoding: .utf8)) ?? ""
        var seen = Set<String>()
        return text.split(whereSeparator: \.isNewline).map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty && seen.insert($0).inserted }
    }

    public static func remove(_ line: String, _ url: URL = file) {
        let left = load(url).filter { $0 != line }.map { $0 + "\n" }.joined()
        try? Data(left.utf8).write(to: url, options: .atomic)
        try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }
}
