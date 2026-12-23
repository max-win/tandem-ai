import AppKit
import LookoutCore

/// Browsers built on Chromium, and Electron apps, list what is on their pages
/// only once they are asked to. Electron listens to AXManualAccessibility.
/// Chrome refuses that and wants AXEnhancedUserInterface. The page follows a
/// second or two later, so apps are asked when they come to the front, and set
/// back when Tandem quits.
public enum WebPages {
    private struct Asked { var flag: String; var launched: Date? }
    private static let lock = NSLock()
    nonisolated(unsafe) private static var asked: [pid_t: Asked] = [:]

    /// From the frameworks in the app's bundle; nil for an app without such pages.
    static func flag(frameworks: [String]) -> String? {
        if frameworks.contains(where: { $0.contains("Electron Framework") }) { return "AXManualAccessibility" }
        let chromium = ["Chrome Framework", "Chromium Framework", "Edge Framework", "Brave Browser Framework",
                        "Vivaldi Framework", "Opera Framework", "ArcCore", "Chromium Embedded Framework"]
        return frameworks.contains { f in chromium.contains { f.contains($0) } } ? "AXEnhancedUserInterface" : nil
    }

    static func flag(of app: NSRunningApplication) -> String? {
        guard let dir = app.bundleURL?.appendingPathComponent("Contents/Frameworks").path else { return nil }
        return flag(frameworks: (try? FileManager.default.contentsOfDirectory(atPath: dir)) ?? [])
    }

    /// True when it was asked just now, so its page is still to come.
    @discardableResult
    public static func ask(_ pid: pid_t) -> Bool {
        guard pid > 0, pid != ProcessInfo.processInfo.processIdentifier, AXPermission.trusted,
              let app = NSRunningApplication(processIdentifier: pid) else { return false }
        lock.lock()
        defer { lock.unlock() }
        if let a = asked[pid], a.launched == app.launchDate { return false }
        guard let flag = flag(of: app) else { return false }
        let root = AXNode.application(pid: pid)
        // On already, for VoiceOver or another tool: not ours to turn off later.
        if (root.attr(flag) as? NSNumber)?.boolValue == true { return false }
        // Chrome answers with an error and turns it on; Electron never reads as on.
        let ok = root.set(flag, kCFBooleanTrue) || (root.attr(flag) as? NSNumber)?.boolValue == true
        if ok { asked[pid] = Asked(flag: flag, launched: app.launchDate) }  // else again at the next look
        return ok
    }

    /// Every app as it was.
    public static func restore() {
        lock.lock()
        let all = asked
        asked = [:]
        lock.unlock()
        for (pid, a) in all where NSRunningApplication(processIdentifier: pid)?.launchDate == a.launched {
            AXNode.application(pid: pid).set(a.flag, kCFBooleanFalse)
        }
    }
}
