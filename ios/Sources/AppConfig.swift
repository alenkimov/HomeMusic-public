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
        if let parsed = Int(raw), parsed > 1 {
            return parsed
        }
        if let derived = versionCode(fromName: versionName) {
            return derived
        }
        return Int(raw) ?? 1
    }

    private static func versionCode(fromName name: String) -> Int? {
        let parts = name
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .split(separator: ".", omittingEmptySubsequences: false)
        let isAsciiDigit: (Character) -> Bool = { $0 >= "0" && $0 <= "9" }
        guard parts.count >= 3,
              parts[0].count == 4, parts[0].allSatisfy(isAsciiDigit),
              (1...2).contains(parts[1].count), parts[1].allSatisfy(isAsciiDigit),
              let year = Int(parts[0]),
              let month = Int(parts[1]) else {
            return nil
        }
        let patchDigits = String(parts[2].prefix(while: isAsciiDigit))
        guard !patchDigits.isEmpty, let patch = Int(patchDigits) else {
            return nil
        }
        return year * 10000 + month * 100 + patch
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
