import AuthenticationServices
import Foundation
import Security
import UIKit
import WebKit

enum SessionKeychain {
    private static let service = "ru.homemusic.session"

    static func save(token: String, host: String) {
        guard !token.isEmpty, !host.isEmpty, let data = token.data(using: .utf8) else { return }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: host.lowercased(),
        ]
        SecItemDelete(query as CFDictionary)
        var add = query
        add[kSecValueData as String] = data
        add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlock
        SecItemAdd(add as CFDictionary, nil)
    }

    static func load(host: String) -> String? {
        guard !host.isEmpty else { return nil }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: host.lowercased(),
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        guard status == errSecSuccess, let data = item as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    static func clear(host: String) {
        guard !host.isEmpty else { return }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: host.lowercased(),
        ]
        SecItemDelete(query as CFDictionary)
    }

    static func restoreIfMissing(in cookieStore: WKHTTPCookieStore, completion: @escaping () -> Void) {
        let host = AppConfig.serverHost
        guard !host.isEmpty, let saved = load(host: host), !saved.isEmpty else {
            completion()
            return
        }
        cookieStore.getAllCookies { cookies in
            let hasSession = cookies.contains { c in
                c.name == "hm_session" && !c.value.isEmpty && c.domain.lowercased().hasSuffix(host)
            }
            if hasSession {
                completion()
                return
            }
            var props: [HTTPCookiePropertyKey: Any] = [
                .name: "hm_session",
                .value: saved,
                .domain: host,
                .path: "/",
                .expires: Date().addingTimeInterval(365 * 86400),
                HTTPCookiePropertyKey("HttpOnly"): "TRUE",
            ]
            if AppConfig.serverURL.scheme?.lowercased() == "https" {
                props[.secure] = "TRUE"
            }
            if let cookie = HTTPCookie(properties: props) {
                cookieStore.setCookie(cookie) {
                    completion()
                }
            } else {
                completion()
            }
        }
    }
}

final class NativeWebAuthCoordinator: NSObject, ASWebAuthenticationPresentationContextProviding {
    private weak var anchorWindow: UIWindow?
    private var activeSession: ASWebAuthenticationSession?

    func cancel() {
        activeSession?.cancel()
        activeSession = nil
    }

    func start(
        url: URL,
        in window: UIWindow?,
        onStarted: @escaping () -> Void,
        completion: @escaping (_ kind: String, _ value: String) -> Void
    ) {
        if !Thread.isMainThread {
            DispatchQueue.main.async { [weak self] in
                self?.start(url: url, in: window, onStarted: onStarted, completion: completion)
            }
            return
        }
        activeSession?.cancel()
        anchorWindow = window
        let session = ASWebAuthenticationSession(url: url, callbackURLScheme: "homemusic") { [weak self] callbackURL, err in
            DispatchQueue.main.async {
                self?.activeSession = nil
                guard let callbackURL = callbackURL else {
                    if let authErr = err as? ASWebAuthenticationSessionError, authErr.code == .canceledLogin {
                        completion("cancelled", "")
                    } else if let err = err {
                        completion("failed", err.localizedDescription)
                    } else {
                        completion("cancelled", "")
                    }
                    return
                }
                let host = callbackURL.host?.lowercased() ?? ""
                if host == "passkey-added" {
                    completion("passkeyAdded", "")
                    return
                }
                if host == "auth",
                   let comps = URLComponents(url: callbackURL, resolvingAgainstBaseURL: false),
                   let code = comps.queryItems?.first(where: { $0.name == "code" })?.value,
                   !code.isEmpty {
                    completion("code", code)
                    return
                }
                completion("cancelled", "")
            }
        }
        session.presentationContextProvider = self
        session.prefersEphemeralWebBrowserSession = false
        activeSession = session
        if session.start() {
            onStarted()
        } else {
            activeSession = nil
            completion("failed", "Не удалось открыть системное окно входа iOS")
        }
    }

    func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
        if let win = anchorWindow { return win }
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        if let keyWin = scenes.flatMap(\.windows).first(where: \.isKeyWindow) {
            return keyWin
        }
        return ASPresentationAnchor()
    }
}
