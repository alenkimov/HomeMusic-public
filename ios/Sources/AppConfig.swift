import Foundation

enum AppConfig {
    private static let customServerKey = "hm_custom_server_url"

    static var versionName: String {
        (Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? "1.0.0"
    }

    static var versionCode: Int {
        let raw = (Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? "1"
        return Int(raw) ?? 1
    }

    static var bakedServerURL: String {
        let scheme = ((Bundle.main.object(forInfoDictionaryKey: "HMServerScheme") as? String) ?? "https")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let host = ((Bundle.main.object(forInfoDictionaryKey: "HMServerHost") as? String) ?? "music.pleasedonthackme.ru")
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let cleanScheme = scheme.isEmpty || scheme.contains("$(") ? "https" : scheme
        let cleanHost = host.isEmpty || host.contains("$(") ? "music.pleasedonthackme.ru" : host
        return "\(cleanScheme)://\(cleanHost)"
    }

    static var serverURLString: String {
        if let saved = UserDefaults.standard.string(forKey: customServerKey)?
            .trimmingCharacters(in: .whitespacesAndNewlines),
           !saved.isEmpty,
           URL(string: saved)?.host != nil {
            return saved.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        }
        return bakedServerURL
    }

    static var serverURL: URL {
        URL(string: serverURLString) ?? URL(string: "https://music.pleasedonthackme.ru")!
    }

    static var serverHost: String {
        serverURL.host?.lowercased() ?? "music.pleasedonthackme.ru"
    }

    static func setCustomServerURL(_ raw: String?) -> Bool {
        guard let trimmed = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !trimmed.isEmpty else {
            UserDefaults.standard.removeObject(forKey: customServerKey)
            return true
        }
        let withScheme = trimmed.hasPrefix("http://") || trimmed.hasPrefix("https://") ? trimmed : "https://\(trimmed)"
        let clean = withScheme.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: clean), let host = url.host, !host.isEmpty else {
            return false
        }
        UserDefaults.standard.set(clean, forKey: customServerKey)
        return true
    }
}
