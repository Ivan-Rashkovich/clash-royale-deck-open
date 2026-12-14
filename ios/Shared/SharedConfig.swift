import Foundation

/// Shared configuration between CRDeckOpen (main app) and CRDeckOpenBroadcast (ReplayKit extension).
/// Uses App Group UserDefaults when available, with automatic fallback to UserDefaults.standard
/// so free Apple ID sideloading (where App Groups may be stripped) never crashes.
final class SharedConfig {
    static let appGroupID = "group.com.crdeckopen.app"
    static let broadcastBundleSuffix = ".broadcast"

    private static let serverKey = "crdeck_server_url"
    private static let tokenKey = "crdeck_user_token"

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

    /// Parse either:
    /// - `crdeckopen://connect?server=https://...&token=...`
    /// - `https://.../api/v1/lookup?token=...` (existing Shortcut URL!)
    @discardableResult
    static func applyConnectString(_ raw: String) -> Bool {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: trimmed),
              let components = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            return false
        }

        let items = components.queryItems ?? []
        if url.scheme?.lowercased() == "crdeckopen" {
            guard let server = items.first(where: { $0.name == "server" })?.value,
                  let token = items.first(where: { $0.name == "token" })?.value,
                  !server.isEmpty, !token.isEmpty else {
                return false
            }
            serverURL = server
            userToken = token
            return true
        }

        // Also accept pasting an existing http(s)://host/api/v1/lookup?token=... URL
        if let scheme = url.scheme?.lowercased(),
           (scheme == "http" || scheme == "https"),
           let host = url.host,
           let token = items.first(where: { $0.name == "token" })?.value,
           !token.isEmpty {
            let portPart = url.port.map { ":\($0)" } ?? ""
            serverURL = "\(scheme)://\(host)\(portPart)"
            userToken = token
            return true
        }

        return false
    }
}
