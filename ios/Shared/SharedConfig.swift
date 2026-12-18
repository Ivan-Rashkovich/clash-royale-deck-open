import Foundation

/// Shared configuration & zero-overhead Darwin notification names between CRDeckOpen (main app)
/// and CRDeckOpenBroadcast (ReplayKit extension).
final class SharedConfig {
    static let appGroupID = "group.com.crdeckopen.app"
    static let broadcastBundleSuffix = ".broadcast"

    // Cross-process Darwin notification names (0 bytes RAM, works even without App Groups!)
    static let notifyScanNow = "com.crdeckopen.notify.scan"
    static let notifyModeManual = "com.crdeckopen.notify.mode.manual"
    static let notifyModeAuto = "com.crdeckopen.notify.mode.auto"
    static let notifyModePaused = "com.crdeckopen.notify.mode.paused"

    private static let serverKey = "crdeck_server_url"
    private static let tokenKey = "crdeck_user_token"
    private static let scannerModeKey = "crdeck_scanner_mode"

    /// "manual" (default: scan ONLY when tapping ▶ in PiP) or "auto" (continuous auto-scan with ⏸ pause)
    static var scannerMode: String {
        get {
            let val = UserDefaults.standard.string(forKey: scannerModeKey) ?? "manual"
            return (val == "auto") ? "auto" : "manual"
        }
        set {
            let clean = (newValue == "auto") ? "auto" : "manual"
            UserDefaults.standard.set(clean, forKey: scannerModeKey)
        }
    }

    private static var groupDefaults: UserDefaults? {
        UserDefaults(suiteName: appGroupID)
    }

    static var serverURL: String {
        get {
            let val = groupDefaults?.string(forKey: serverKey)
                ?? UserDefaults.standard.string(forKey: serverKey)
                ?? ""
            return val.trimmingCharacters(in: .whitespacesAndNewlines)
                .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        }
        set {
            let clean = newValue.trimmingCharacters(in: .whitespacesAndNewlines)
                .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            UserDefaults.standard.set(clean, forKey: serverKey)
            groupDefaults?.set(clean, forKey: serverKey)
        }
    }

    static var userToken: String {
        get {
            let val = groupDefaults?.string(forKey: tokenKey)
                ?? UserDefaults.standard.string(forKey: tokenKey)
                ?? ""
            return val.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        set {
            let clean = newValue.trimmingCharacters(in: .whitespacesAndNewlines)
            UserDefaults.standard.set(clean, forKey: tokenKey)
            groupDefaults?.set(clean, forKey: tokenKey)
        }
    }

    static var isConfigured: Bool {
        !serverURL.isEmpty && !userToken.isEmpty
    }

    static func postDarwinNotification(_ name: String) {
        let center = CFNotificationCenterGetDarwinNotifyCenter()
        CFNotificationCenterPostNotification(
            center,
            CFNotificationName(name as CFString),
            nil,
            nil,
            true
        )
    }

    /// Allow HTTPS anywhere, and plaintext HTTP ONLY for private local-network Wi-Fi testing.
    static func isAllowedServerURL(_ raw: String) -> Bool {
        let clean = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: clean),
              let scheme = url.scheme?.lowercased(),
              let host = url.host?.lowercased(),
              !host.isEmpty else {
            return false
        }
        if scheme == "https" {
            return true
        }
        if scheme == "http" {
            if host == "localhost" || host == "127.0.0.1" || host.hasSuffix(".local") {
                return true
            }
            if host.hasPrefix("192.168.") || host.hasPrefix("10.") {
                return true
            }
            if host.hasPrefix("172.") {
                let parts = host.split(separator: ".")
                if parts.count >= 2, let second = Int(parts[1]), (16...31).contains(second) {
                    return true
                }
            }
        }
        return false
    }

    /// Parse either:
    /// - `crdeckopen://connect?server=https://...&token=...`
    /// - `https://.../api/v1/lookup?token=...` (existing Shortcut URL!)
    /// Returns validated `(server, token)` without mutating stored settings yet,
    /// so the UI can ask the user to confirm unknown servers (anti-phishing protection).
    static func parseConnectString(_ raw: String) -> (server: String, token: String)? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: trimmed),
              let components = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            return nil
        }

        let items = components.queryItems ?? []
        if url.scheme?.lowercased() == "crdeckopen" {
            guard let server = items.first(where: { $0.name == "server" })?.value,
                  let token = items.first(where: { $0.name == "token" })?.value,
                  !server.isEmpty, !token.isEmpty,
                  isAllowedServerURL(server) else {
                return nil
            }
            let cleanServer = server.trimmingCharacters(in: .whitespacesAndNewlines)
                .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            return (cleanServer, token.trimmingCharacters(in: .whitespacesAndNewlines))
        }

        // Also accept pasting an existing http(s)://host/api/v1/lookup?token=... URL
        if let scheme = url.scheme?.lowercased(),
           (scheme == "http" || scheme == "https"),
           let host = url.host,
           let token = items.first(where: { $0.name == "token" })?.value,
           !token.isEmpty {
            let portPart = url.port.map { ":\($0)" } ?? ""
            let candidate = "\(scheme)://\(host)\(portPart)"
            guard isAllowedServerURL(candidate) else { return nil }
            return (candidate, token.trimmingCharacters(in: .whitespacesAndNewlines))
        }

        return nil
    }

    @discardableResult
    static func applyConnectString(_ raw: String) -> Bool {
        guard let parsed = parseConnectString(raw) else { return false }
        serverURL = parsed.server
        userToken = parsed.token
        return true
    }
}
