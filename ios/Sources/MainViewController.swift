import ObjectiveC
import UIKit
import WebKit

private enum WebKeyboardAccessory {
    private static var patchedClasses = Set<String>()

    static func suppress(in webView: WKWebView) {
        for subview in webView.scrollView.subviews {
            let className = String(describing: type(of: subview))
            guard className.hasPrefix("WKContent") else { continue }
            guard let baseClass: AnyClass = object_getClass(subview) else { continue }
            let baseName = NSStringFromClass(baseClass)
            if baseName.hasSuffix("_NoInputAccessory") { return }
            let subName = "\(baseName)_NoInputAccessory"
            let targetClass: AnyClass
            if let existing = NSClassFromString(subName) {
                targetClass = existing
            } else if let allocated = objc_allocateClassPair(baseClass, subName, 0) {
                let nilBlock: @convention(block) (AnyObject) -> UIView? = { _ in nil }
                let imp = imp_implementationWithBlock(nilBlock)
                class_addMethod(allocated, #selector(getter: UIResponder.inputAccessoryView), imp, "@@:")
                objc_registerClassPair(allocated)
                patchedClasses.insert(subName)
                targetClass = allocated
            } else {
                return
            }
            object_setClass(subview, targetClass)
            return
        }
    }
}

private final class WeakScriptHandler: NSObject, WKScriptMessageHandler {
    weak var target: WKScriptMessageHandler?
    init(_ target: WKScriptMessageHandler) {
        self.target = target
    }
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(userContentController, didReceive: message)
    }
}

final class MainViewController: UIViewController, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler, WKHTTPCookieStoreObserver, UIScrollViewDelegate {
    private let bgColor = UIColor(red: 11.0 / 255.0, green: 11.0 / 255.0, blue: 11.0 / 255.0, alpha: 1.0)
    private let accentColor = UIColor(red: 30.0 / 255.0, green: 215.0 / 255.0, blue: 96.0 / 255.0, alpha: 1.0)

    private var webView: WKWebView!
    private var webBottomConstraint: NSLayoutConstraint!
    private var searchBar: LiquidGlassSearchBar!
    private var searchDockBottomConstraint: NSLayoutConstraint!
    private var currentKeyboardOverlap: CGFloat = 0
    private var offlineOverlay: UIView!
    private var serverLabel: UILabel!
    private let offlineStore = NativeOfflineStore()
    private lazy var offlineSchemeHandler = OfflineSchemeHandler(store: offlineStore)
    private let audioEngine = NativeAudioEngine()
    private let webAuth = NativeWebAuthCoordinator()

    private var pageReady = false
    private var initialLoadStarted = false
    private var pendingRoute: String?
    private var pendingAlternateIcon: String??
    private var deckLoadSeq: [Int: Int] = [:]
    private var bgTransitionTask: UIBackgroundTaskIdentifier = .invalid
    private var bgTransitionTimer: Timer?
    private var lastBgTimeUpdateAt: TimeInterval = 0
    private var isSyncingForeground = false
    private var recoveryProbeWorkItem: DispatchWorkItem?
    private var lastProcessReloadAt: TimeInterval = 0

    override var preferredStatusBarStyle: UIStatusBarStyle {
        .lightContent
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        overrideUserInterfaceStyle = .dark
        view.backgroundColor = bgColor

        setupAudioCallbacks()
        setupWebView()
        setupSearchBar()
        setupOfflineOverlay()
        setupKeyboardObservers()
        setupLifecycleObservers()

        WKWebsiteDataStore.default().httpCookieStore.add(self)
        SessionKeychain.restoreIfMissing(in: WKWebsiteDataStore.default().httpCookieStore) { [weak self] in
            self?.syncCookiesToEngine()
            self?.initialLoadStarted = true
            self?.loadInitialServer()
        }
    }

    deinit {
        recoveryProbeWorkItem?.cancel()
        DispatchQueue.main.async {
            UIApplication.shared.isIdleTimerDisabled = false
        }
        NotificationCenter.default.removeObserver(self)
        WKWebsiteDataStore.default().httpCookieStore.remove(self)
        webView?.configuration.userContentController.removeScriptMessageHandler(forName: "homemusic")
    }

    override func viewSafeAreaInsetsDidChange() {
        super.viewSafeAreaInsetsDidChange()
        injectSafeAreaInsets()
    }

    // MARK: - Setup

    private func setupAudioCallbacks() {
        audioEngine.offlineStore = offlineStore
        audioEngine.onRemoteAction = { [weak self] action, arg in
            self?.holdBackgroundTransitionWindow()
            self?.dispatchNativeAction(action, arg: arg)
        }
        audioEngine.onDeckEvent = { [weak self] deckId, event, payload in
            guard let self = self else { return }
            if event == "ended" || event == "error" {
                self.holdBackgroundTransitionWindow()
            }
            self.dispatchDeckEvent(deckId: deckId, event: event, payload: payload)
            if event == "playing" {
                self.releaseBackgroundTransitionWindow()
            }
        }
    }

    private func holdBackgroundTransitionWindow() {
        bgTransitionTimer?.invalidate()
        if bgTransitionTask == .invalid {
            bgTransitionTask = UIApplication.shared.beginBackgroundTask(withName: "HomeMusicTrackSwitch") { [weak self] in
                self?.releaseBackgroundTransitionWindow()
            }
        }
        bgTransitionTimer = Timer.scheduledTimer(withTimeInterval: 25.0, repeats: false) { [weak self] _ in
            self?.releaseBackgroundTransitionWindow()
        }
    }

    private func releaseBackgroundTransitionWindow() {
        bgTransitionTimer?.invalidate()
        bgTransitionTimer = nil
        if bgTransitionTask != .invalid {
            let task = bgTransitionTask
            bgTransitionTask = .invalid
            UIApplication.shared.endBackgroundTask(task)
        }
    }

    private func setupWebView() {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .default()
        config.setURLSchemeHandler(offlineSchemeHandler, forURLScheme: "hmfile")
        config.allowsInlineMediaPlayback = true
        config.mediaTypesRequiringUserActionForPlayback = []

        let prefs = WKWebpagePreferences()
        prefs.allowsContentJavaScript = true
        config.defaultWebpagePreferences = prefs
        config.applicationNameForUserAgent = "Mobile/15E148 HomeMusicIOS/\(AppConfig.versionName)"
        if let bakedHost = URL(string: AppConfig.bakedServerURL)?.host?.lowercased(),
           !bakedHost.isEmpty,
           AppConfig.serverHost == bakedHost {
            config.limitsNavigationsToAppBoundDomains = true
        }

        let controller = WKUserContentController()
        controller.add(WeakScriptHandler(self), name: "homemusic")
        controller.addUserScript(makeBootUserScript())
        config.userContentController = controller

        let wv = WKWebView(frame: .zero, configuration: config)
        wv.translatesAutoresizingMaskIntoConstraints = false
        // Transparent WebView layers over MainViewController's dark canvas allow UIKit's UIGlassEffect
        // CABackdropLayer to refract and sample live web content instead of an opaque black backing plate.
        wv.isOpaque = false
        wv.backgroundColor = .clear
        if #available(iOS 15.0, *) {
            wv.underPageBackgroundColor = bgColor
        }
        wv.scrollView.isOpaque = false
        wv.scrollView.backgroundColor = .clear
        wv.scrollView.contentInsetAdjustmentBehavior = .never
        wv.scrollView.bounces = false
        wv.scrollView.showsVerticalScrollIndicator = false
        wv.scrollView.showsHorizontalScrollIndicator = false
        wv.scrollView.keyboardDismissMode = .interactive
        wv.scrollView.delegate = self
        wv.allowsBackForwardNavigationGestures = false
        wv.navigationDelegate = self
        wv.uiDelegate = self

        view.addSubview(wv)
        let bottom = wv.bottomAnchor.constraint(equalTo: view.bottomAnchor)
        NSLayoutConstraint.activate([
            wv.topAnchor.constraint(equalTo: view.topAnchor),
            wv.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            wv.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            bottom,
        ])
        webView = wv
        webBottomConstraint = bottom
        WebKeyboardAccessory.suppress(in: wv)
    }

    private func setupSearchBar() {
        let bar = LiquidGlassSearchBar()
        bar.onTextChange = { [weak self] text in
            self?.dispatchIosSearchEvent(kind: "input", value: text)
        }
        bar.onSubmit = { [weak self] text in
            self?.dispatchIosSearchEvent(kind: "submit", value: text)
        }
        bar.onClose = { [weak self] in
            self?.dispatchIosSearchEvent(kind: "close", value: "")
        }
        bar.onFocusChange = { [weak self] focused in
            self?.dispatchIosSearchEvent(kind: "focus", value: focused ? "1" : "0")
        }

        view.addSubview(bar)
        let kbTop = bar.bottomAnchor.constraint(lessThanOrEqualTo: view.keyboardLayoutGuide.topAnchor, constant: -4.0)
        kbTop.priority = .required
        let dockBottom = bar.bottomAnchor.constraint(equalTo: view.safeAreaLayoutGuide.bottomAnchor, constant: -6.0)
        dockBottom.priority = .defaultHigh

        NSLayoutConstraint.activate([
            bar.leadingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.leadingAnchor),
            bar.trailingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.trailingAnchor),
            kbTop,
            dockBottom,
        ])
        searchBar = bar
        searchDockBottomConstraint = dockBottom
    }

    func scrollViewWillBeginDragging(_ scrollView: UIScrollView) {
        searchBar?.dismissKeyboardIfNeeded()
    }

    private func makeBootUserScript() -> WKUserScript {
        let vName = Self.jsString(AppConfig.versionName)
        let vCode = AppConfig.versionCode
        let srv = Self.jsString(AppConfig.serverURLString)
        let top = isViewLoaded ? Int(view.safeAreaInsets.top.rounded()) : 0
        let bot = isViewLoaded ? Int(view.safeAreaInsets.bottom.rounded()) : 0
        let source = """
        window.HomeMusicIOS = {
          versionName: \(vName),
          versionCode: \(vCode),
          serverUrl: \(srv),
          nativeSearchBar: true,
          getVersionName: function() { return \(vName); },
          getVersionCode: function() { return \(vCode); }
        };
        if (\(top) > 0) document.documentElement.style.setProperty('--hm-safe-top', '\(top)px');
        if (\(bot) > 0) document.documentElement.style.setProperty('--hm-safe-bottom', '\(bot)px');
        """
        return WKUserScript(source: source, injectionTime: .atDocumentStart, forMainFrameOnly: true)
    }

    private func refreshBootScript() {
        guard let uc = webView?.configuration.userContentController else { return }
        uc.removeAllUserScripts()
        uc.addUserScript(makeBootUserScript())
    }

    private func setupOfflineOverlay() {
        let overlay = UIView()
        overlay.translatesAutoresizingMaskIntoConstraints = false
        overlay.backgroundColor = bgColor
        overlay.isHidden = true

        let title = UILabel()
        title.text = "Нет связи с сервером"
        title.textColor = UIColor(white: 0.96, alpha: 1.0)
        title.font = .systemFont(ofSize: 21, weight: .bold)
        title.textAlignment = .center

        let hint = UILabel()
        hint.text = "Проверьте подключение к интернету или адрес вашего сервера HomeMusic."
        hint.textColor = UIColor(white: 0.62, alpha: 1.0)
        hint.font = .systemFont(ofSize: 14, weight: .regular)
        hint.textAlignment = .center
        hint.numberOfLines = 0

        let srv = UILabel()
        srv.text = AppConfig.serverURLString
        srv.textColor = UIColor(white: 0.48, alpha: 1.0)
        srv.font = .monospacedSystemFont(ofSize: 12, weight: .medium)
        srv.textAlignment = .center
        srv.numberOfLines = 2
        serverLabel = srv

        var retryCfg = UIButton.Configuration.filled()
        retryCfg.title = "Повторить"
        retryCfg.baseBackgroundColor = accentColor
        retryCfg.baseForegroundColor = bgColor
        retryCfg.cornerStyle = .capsule
        retryCfg.contentInsets = NSDirectionalEdgeInsets(top: 12, leading: 28, bottom: 12, trailing: 28)
        let retryBtn = UIButton(configuration: retryCfg)
        retryBtn.addTarget(self, action: #selector(retryTapped), for: .touchUpInside)

        var changeCfg = UIButton.Configuration.plain()
        changeCfg.title = "Сменить адрес сервера"
        changeCfg.baseForegroundColor = UIColor(white: 0.72, alpha: 1.0)
        let changeBtn = UIButton(configuration: changeCfg)
        changeBtn.addTarget(self, action: #selector(changeServerTapped), for: .touchUpInside)

        let stack = UIStackView(arrangedSubviews: [title, hint, srv, retryBtn, changeBtn])
        stack.translatesAutoresizingMaskIntoConstraints = false
        stack.axis = .vertical
        stack.alignment = .center
        stack.spacing = 14
        stack.setCustomSpacing(22, after: srv)

        overlay.addSubview(stack)
        view.addSubview(overlay)

        NSLayoutConstraint.activate([
            overlay.topAnchor.constraint(equalTo: view.topAnchor),
            overlay.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            overlay.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            overlay.bottomAnchor.constraint(equalTo: view.bottomAnchor),
            stack.centerYAnchor.constraint(equalTo: overlay.centerYAnchor),
            stack.leadingAnchor.constraint(equalTo: overlay.leadingAnchor, constant: 32),
            stack.trailingAnchor.constraint(equalTo: overlay.trailingAnchor, constant: -32),
        ])
        offlineOverlay = overlay
    }

    // MARK: - Keyboard & Safe Areas ([F-028])

    private func setupKeyboardObservers() {
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(keyboardWillChange(_:)),
            name: UIResponder.keyboardWillChangeFrameNotification,
            object: nil
        )
    }

    private func setupLifecycleObservers() {
        let nc = NotificationCenter.default
        nc.addObserver(
            self,
            selector: #selector(handleScreenshotOrForeground(_:)),
            name: UIApplication.userDidTakeScreenshotNotification,
            object: nil
        )
        nc.addObserver(
            self,
            selector: #selector(handleScreenshotOrForeground(_:)),
            name: UIApplication.didBecomeActiveNotification,
            object: nil
        )
        nc.addObserver(
            self,
            selector: #selector(handleScreenshotOrForeground(_:)),
            name: UIApplication.willEnterForegroundNotification,
            object: nil
        )
    }

    @objc private func handleScreenshotOrForeground(_ note: Notification) {
        recoverWebViewSurface(isScreenshot: note.name == UIApplication.userDidTakeScreenshotNotification)
        if note.name == UIApplication.didBecomeActiveNotification, pageReady {
            isSyncingForeground = true
            defer { isSyncingForeground = false }
            audioEngine.syncActiveDeckToWeb()
        }
        if note.name == UIApplication.didBecomeActiveNotification, let pending = pendingAlternateIcon {
            applyAlternateAppIcon(pending)
        }
    }

    private func applyAlternateAppIcon(_ target: String?) {
        guard UIApplication.shared.supportsAlternateIcons else { return }
        guard UIApplication.shared.applicationState == .active else {
            pendingAlternateIcon = .some(target)
            return
        }
        pendingAlternateIcon = nil
        guard UIApplication.shared.alternateIconName != target else { return }
        UIApplication.shared.setAlternateIconName(target) { _ in }
    }

    private func recoverWebViewSurface(isScreenshot: Bool) {
        guard let wv = webView else { return }
        if pageReady {
            offlineOverlay?.isHidden = true
        }
        wv.isHidden = false
        wv.alpha = 1.0
        wv.scrollView.isHidden = false
        wv.scrollView.alpha = 1.0
        for sub in wv.scrollView.subviews {
            if sub.isHidden { sub.isHidden = false }
            if sub.alpha < 1.0 { sub.alpha = 1.0 }
        }
        wv.setNeedsLayout()
        wv.scrollView.setNeedsLayout()
        wv.layer.setNeedsDisplay()
        view.setNeedsLayout()

        if isScreenshot {
            let pulse = UIView(frame: CGRect(x: 0, y: 0, width: 1, height: 1))
            pulse.backgroundColor = bgColor.withAlphaComponent(0.01)
            pulse.isUserInteractionEnabled = false
            view.addSubview(pulse)
            DispatchQueue.main.async {
                pulse.removeFromSuperview()
            }
        }

        recoveryProbeWorkItem?.cancel()
        let item = DispatchWorkItem { [weak self] in
            self?.probeWebContentHealth()
        }
        recoveryProbeWorkItem = item
        DispatchQueue.main.asyncAfter(deadline: .now() + (isScreenshot ? 0.12 : 0.2), execute: item)
    }

    private func probeWebContentHealth() {
        guard let wv = webView, pageReady, !wv.isLoading else { return }
        let probeJs = """
        (function() {
          if (!document.documentElement || !document.body || document.body.childElementCount === 0) return 0;
          void document.body.offsetHeight;
          return 1;
        })();
        """
        wv.evaluateJavaScript(probeJs) { [weak self] result, error in
            guard let self = self, self.pageReady else { return }
            let alive = (result as? Int) == 1 || (result as? NSNumber)?.intValue == 1
            if error != nil || !alive {
                self.reloadAfterProcessLoss()
            }
        }
    }

    private func reloadAfterProcessLoss() {
        let now = ProcessInfo.processInfo.systemUptime
        if now - lastProcessReloadAt < 1.5 { return }
        lastProcessReloadAt = now
        offlineOverlay?.isHidden = true
        refreshBootScript()
        if let currentURL = webView?.url,
           let host = currentURL.host?.lowercased(),
           host == AppConfig.serverHost {
            webView.reload()
        } else {
            pageReady = false
            loadInitialServer()
        }
    }

    @objc private func keyboardWillChange(_ note: Notification) {
        guard let info = note.userInfo,
              let endFrame = (info[UIResponder.keyboardFrameEndUserInfoKey] as? NSValue)?.cgRectValue else { return }
        let localEnd = view.convert(endFrame, from: nil)
        let overlap = max(0, view.bounds.maxY - localEnd.minY)
        let duration = (info[UIResponder.keyboardAnimationDurationUserInfoKey] as? Double) ?? 0.25
        let rawCurve = (info[UIResponder.keyboardAnimationCurveUserInfoKey] as? UInt) ?? 7
        let options = UIView.AnimationOptions(rawValue: rawCurve << 16)

        currentKeyboardOverlap = overlap
        let keepFullBleedUnderGlass = searchBar?.isRequestedVisible == true
        webBottomConstraint.constant = keepFullBleedUnderGlass ? 0 : -overlap
        injectSafeAreaInsets()
        UIView.animate(withDuration: duration, delay: 0, options: options) {
            self.view.layoutIfNeeded()
        }
    }

    private func injectSafeAreaInsets() {
        guard pageReady else { return }
        let top = Int(view.safeAreaInsets.top.rounded())
        let kbHeight = max(0, Int(currentKeyboardOverlap.rounded()))
        let kbOpen = kbHeight > 40
        let bot = kbOpen ? 0 : Int(view.safeAreaInsets.bottom.rounded())
        let js = """
        document.documentElement.style.setProperty('--hm-safe-top', '\(top)px');
        document.documentElement.style.setProperty('--hm-safe-bottom', '\(bot)px');
        document.documentElement.style.setProperty('--hm-kb-open', '\(kbOpen ? 1 : 0)');
        document.documentElement.style.setProperty('--hm-kb-height', '\(kbHeight)px');
        window.dispatchEvent(new CustomEvent('hm:ios-keyboard', { detail: { open: \(kbOpen ? "true" : "false"), height: \(kbHeight) } }));
        """
        webView.evaluateJavaScript(js, completionHandler: nil)
    }

    // MARK: - Navigation & Deep Links

    private func loadInitialServer() {
        offlineOverlay?.isHidden = true
        serverLabel?.text = AppConfig.serverURLString
        refreshBootScript()

        var urlString = AppConfig.serverURLString
        if let route = pendingRoute, !route.isEmpty {
            pendingRoute = nil
            let cleanRoute = route.hasPrefix("/") ? route : "/\(route)"
            urlString += "/#\(cleanRoute)"
            if URL(string: urlString) == nil {
                let allowed = CharacterSet.urlQueryAllowed.union(CharacterSet(charactersIn: "/?#=&%+-._~"))
                if let encodedRoute = cleanRoute.addingPercentEncoding(withAllowedCharacters: allowed) {
                    urlString = "\(AppConfig.serverURLString)/#\(encodedRoute)"
                }
            }
        }
        if let url = URL(string: urlString) ?? URL(string: AppConfig.serverURLString) {
            webView.load(URLRequest(url: url))
        }
    }

    func handleIncomingURL(_ url: URL) {
        guard let route = Self.extractRoute(from: url) else { return }
        if pageReady {
            dispatchNativeAction("openRoute", arg: route)
        } else {
            pendingRoute = route
            if isViewLoaded && initialLoadStarted {
                loadInitialServer()
            }
        }
    }

    private static func stripWebParam(from rawQuery: String?) -> String? {
        guard let rawQuery = rawQuery, !rawQuery.isEmpty else { return nil }
        let kept = rawQuery
            .split(separator: "&", omittingEmptySubsequences: true)
            .filter { $0 != "web=1" }
        return kept.isEmpty ? nil : kept.joined(separator: "&")
    }

    private static func extractRoute(from url: URL) -> String? {
        if url.scheme?.lowercased() == "homemusic" {
            let hostPart = url.host?.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            let pathPart = url.path.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            let combined = "/" + [hostPart, pathPart]
                .compactMap { $0 }
                .filter { !$0.isEmpty }
                .joined(separator: "/")
            let routePath = combined.lowercased() == "/open"
                ? "/open"
                : (combined == "/" ? "/home" : combined)
            if let q = stripWebParam(from: url.query), !q.isEmpty {
                return "\(routePath)?\(q)"
            }
            return routePath
        }

        if url.host?.lowercased() == AppConfig.serverHost {
            if let frag = url.fragment, !frag.isEmpty {
                return frag.hasPrefix("/") ? frag : "/\(frag)"
            }
            let path = url.path
            if !path.isEmpty && path != "/" {
                if let q = stripWebParam(from: url.query), !q.isEmpty {
                    return "\(path)?\(q)"
                }
                return path
            }
        }
        return nil
    }

    @objc private func retryTapped() {
        loadInitialServer()
    }

    @objc private func changeServerTapped() {
        let alert = UIAlertController(
            title: "Адрес сервера HomeMusic",
            message: "Укажите HTTPS-адрес вашего сервера (оставьте пустым для адреса по умолчанию).",
            preferredStyle: .alert
        )
        alert.addTextField { tf in
            tf.placeholder = AppConfig.bakedServerURL
            tf.text = AppConfig.serverURLString
            tf.keyboardType = .URL
            tf.autocapitalizationType = .none
            tf.autocorrectionType = .no
        }
        alert.addAction(UIAlertAction(title: "Отмена", style: .cancel))
        alert.addAction(UIAlertAction(title: "Сохранить", style: .default) { [weak self] _ in
            let text = alert.textFields?.first?.text
            if AppConfig.setCustomServerURL(text) {
                self?.pageReady = false
                self?.loadInitialServer()
            }
        })
        present(alert, animated: true)
    }

    // MARK: - WKHTTPCookieStoreObserver

    func cookiesDidChange(in cookieStore: WKHTTPCookieStore) {
        syncCookiesToEngine()
    }

    private func syncCookiesToEngine() {
        let host = AppConfig.serverHost
        WKWebsiteDataStore.default().httpCookieStore.getAllCookies { [weak self] cookies in
            self?.audioEngine.updateCookies(cookies)
            if let sess = cookies.first(where: { $0.name == "hm_session" && !$0.value.isEmpty && $0.domain.lowercased().hasSuffix(host) }) {
                SessionKeychain.save(token: sess.value, host: host)
            }
        }
    }

    // MARK: - WKNavigationDelegate & WKUIDelegate

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        guard let url = navigationAction.request.url else {
            decisionHandler(.allow)
            return
        }
        let scheme = url.scheme?.lowercased() ?? ""
        if scheme == "blob" || scheme == "data" || scheme == "about" || scheme == "hmfile" {
            decisionHandler(.allow)
            return
        }
        if scheme != "http" && scheme != "https" {
            UIApplication.shared.open(url, options: [:], completionHandler: nil)
            decisionHandler(.cancel)
            return
        }
        if let host = url.host?.lowercased(),
           host != AppConfig.serverHost && navigationAction.targetFrame?.isMainFrame == true {
            UIApplication.shared.open(url, options: [:], completionHandler: nil)
            decisionHandler(.cancel)
            return
        }
        if url.path == "/api/ios/ipa" || url.path == "/api/ios/HomeMusic.ipa" || url.path == "/api/android/apk" {
            UIApplication.shared.open(url, options: [:], completionHandler: nil)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        if let url = navigationAction.request.url {
            if url.path == "/api/ios/ipa" || url.path == "/api/ios/HomeMusic.ipa" || url.path == "/api/android/apk" {
                UIApplication.shared.open(url, options: [:], completionHandler: nil)
            } else if url.host?.lowercased() == AppConfig.serverHost {
                webView.load(navigationAction.request)
            } else {
                UIApplication.shared.open(url, options: [:], completionHandler: nil)
            }
        }
        return nil
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        WebKeyboardAccessory.suppress(in: webView)
        syncCookiesToEngine()
        if offlineOverlay.isHidden {
            pageReady = true
            injectSafeAreaInsets()
            if let route = pendingRoute {
                pendingRoute = nil
                dispatchNativeAction("openRoute", arg: route)
            }
        }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        let nsErr = error as NSError
        if nsErr.domain == NSURLErrorDomain && nsErr.code == NSURLErrorCancelled {
            return
        }
        if !pageReady {
            offlineOverlay.isHidden = false
        }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        reloadAfterProcessLoss()
    }

    // MARK: - JS <-> Swift Bridge

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "homemusic",
              let body = message.body as? [String: Any],
              let cmd = body["cmd"] as? String else { return }

        switch cmd {
        case "deckLoad":
            if let deckId = Self.asInt(body["deckId"]), let url = body["url"] as? String {
                deckLoadSeq[deckId] = (deckLoadSeq[deckId] ?? 0) + 1
                audioEngine.deckLoad(deckId: deckId, urlString: url)
                if !url.lowercased().hasPrefix("hmfile:") {
                    syncCookiesToEngine()
                }
            }
        case "deckPlay":
            if let deckId = Self.asInt(body["deckId"]) {
                audioEngine.deckPlay(deckId: deckId)
            }
        case "deckPause":
            if let deckId = Self.asInt(body["deckId"]) {
                audioEngine.deckPause(deckId: deckId)
            }
        case "deckSeek":
            if let deckId = Self.asInt(body["deckId"]), let sec = Self.asDouble(body["seconds"]) {
                audioEngine.deckSeek(deckId: deckId, seconds: sec)
            }
        case "deckVolume":
            if let deckId = Self.asInt(body["deckId"]) {
                let vol = Float(Self.asDouble(body["volume"]) ?? 1.0)
                let muted = (body["muted"] as? Bool) ?? false
                audioEngine.deckSetVolume(deckId: deckId, volume: vol, muted: muted)
            }
        case "deckRate":
            if let deckId = Self.asInt(body["deckId"]) {
                let rate = Float(Self.asDouble(body["rate"]) ?? 1.0)
                audioEngine.deckSetRate(deckId: deckId, rate: rate)
            }
        case "deckClear":
            if let deckId = Self.asInt(body["deckId"]) {
                deckLoadSeq[deckId] = (deckLoadSeq[deckId] ?? 0) + 1
                audioEngine.deckClear(deckId: deckId)
            }
        case "blobBegin":
            if let deckId = Self.asInt(body["deckId"]) {
                deckLoadSeq[deckId] = (deckLoadSeq[deckId] ?? 0) + 1
                let mime = (body["mime"] as? String) ?? ""
                audioEngine.blobBegin(deckId: deckId, mime: mime)
            }
        case "blobChunk":
            if let deckId = Self.asInt(body["deckId"]), let b64 = body["data"] as? String {
                audioEngine.blobChunk(deckId: deckId, base64: b64)
            }
        case "blobCommit":
            if let deckId = Self.asInt(body["deckId"]) {
                audioEngine.blobCommit(deckId: deckId)
            }
        case "setMetadata":
            let meta = NowPlayingMeta(
                title: (body["title"] as? String) ?? "",
                artist: (body["artist"] as? String) ?? "",
                album: (body["album"] as? String) ?? "",
                coverUrl: (body["coverUrl"] as? String) ?? "",
                durationMs: Int64(Self.asDouble(body["durationMs"]) ?? 0),
                liked: (body["liked"] as? Bool) ?? false,
                hasNext: (body["hasNext"] as? Bool) ?? false
            )
            audioEngine.setMetadata(meta: meta)
        case "setPlaybackState":
            let state = (body["state"] as? String) ?? "stopped"
            let pos = Int64(Self.asDouble(body["positionMs"]) ?? 0)
            let speed = Float(Self.asDouble(body["speed"]) ?? 1.0)
            audioEngine.setPlaybackState(state: state, positionMs: pos, speed: speed)
        case "setLiked":
            if let liked = body["liked"] as? Bool {
                audioEngine.setLiked(liked)
            }
        case "clearSession":
            audioEngine.clearSession()
        case "clearAuthSession":
            SessionKeychain.clear(host: AppConfig.serverHost)
        case "startWebAuth":
            let rawPath = (body["path"] as? String) ?? "/?ios_auth=1"
            let cleanPath = rawPath.hasPrefix("/") ? rawPath : "/\(rawPath)"
            DispatchQueue.main.async { [weak self] in
                guard let self = self else { return }
                guard let url = URL(string: AppConfig.serverURLString + cleanPath) else {
                    self.dispatchIosAuthEvent(kind: "failed", value: "Некорректный адрес сервера HomeMusic")
                    return
                }
                self.webAuth.start(
                    url: url,
                    in: self.view.window,
                    onStarted: { [weak self] in
                        self?.dispatchIosAuthEvent(kind: "started", value: "")
                    },
                    completion: { [weak self] kind, value in
                        self?.dispatchIosAuthEvent(kind: kind, value: value)
                    }
                )
            }
        case "cancelWebAuth":
            DispatchQueue.main.async { [weak self] in
                self?.webAuth.cancel()
            }
        case "openExternal":
            if let raw = body["url"] as? String,
               let url = URL(string: raw),
               let scheme = url.scheme?.lowercased(),
               scheme == "https" || scheme == "http" || scheme == "youtube" || scheme == "vnd.youtube" {
                let rawFallback = body["fallbackUrl"] as? String
                let explicitFallback = rawFallback.flatMap { URL(string: $0) }.flatMap { fb -> URL? in
                    guard let s = fb.scheme?.lowercased(), s == "https" || s == "http" else { return nil }
                    return fb
                }
                let fallback = explicitFallback ?? Self.synthesizedHttpsFallback(for: url)
                DispatchQueue.main.async {
                    UIApplication.shared.open(url, options: [:]) { ok in
                        if !ok, let fb = fallback {
                            UIApplication.shared.open(fb, options: [:], completionHandler: nil)
                        }
                    }
                }
            }
        case "changeServer":
            changeServerTapped()
        case "haptic":
            let gen = UIImpactFeedbackGenerator(style: .light)
            gen.impactOccurred()
        case "setIdleTimerDisabled":
            let disabled = (body["disabled"] as? Bool) ?? false
            DispatchQueue.main.async {
                UIApplication.shared.isIdleTimerDisabled = disabled
            }
        case "setAlternateIcon":
            let rawName = (body["iconName"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
            let target: String? = (rawName == nil || rawName!.isEmpty || rawName == "Alt-plectrum-green") ? nil : rawName
            DispatchQueue.main.async { [weak self] in
                self?.applyAlternateAppIcon(target)
            }
        case "searchBarSync":
            let visible = (body["visible"] as? Bool) ?? false
            let text = (body["text"] as? String) ?? ""
            let placeholder = (body["placeholder"] as? String) ?? "Поиск"
            let count = Self.asInt(body["count"])
            let closable = (body["closable"] as? Bool) ?? false
            let dockOffset = CGFloat(max(0.0, Self.asDouble(body["dockOffset"]) ?? 0.0))
            let focus = (body["focus"] as? Bool) ?? false
            let selectAll = (body["selectAll"] as? Bool) ?? true
            DispatchQueue.main.async { [weak self] in
                guard let self = self else { return }
                let nextConst = -(dockOffset + 6.0)
                if abs(self.searchDockBottomConstraint.constant - nextConst) > 0.5 {
                    self.searchDockBottomConstraint.constant = nextConst
                    UIView.animate(withDuration: 0.18, delay: 0, options: [.curveEaseOut, .beginFromCurrentState, .allowUserInteraction]) {
                        self.view.layoutIfNeeded()
                    }
                }
                let targetWebBottom: CGFloat = visible ? 0 : -self.currentKeyboardOverlap
                if abs(self.webBottomConstraint.constant - targetWebBottom) > 0.5 {
                    self.webBottomConstraint.constant = targetWebBottom
                    self.view.layoutIfNeeded()
                }
                self.searchBar.applySync(SearchBarSyncPayload(
                    visible: visible,
                    text: text,
                    placeholder: placeholder,
                    count: count,
                    closable: closable,
                    dockOffset: dockOffset,
                    focus: focus,
                    selectAll: selectAll
                ))
            }
        case "searchBarFocus":
            let selectAll = (body["selectAll"] as? Bool) ?? true
            DispatchQueue.main.async { [weak self] in
                self?.searchBar.focusField(selectAll: selectAll)
            }
        case "searchBarBlur":
            DispatchQueue.main.async { [weak self] in
                self?.searchBar.dismissKeyboardIfNeeded()
            }
        case "fsEstimate":
            if let reqId = Self.asInt(body["reqId"]) {
                offlineStore.estimateStorage { [weak self] usage, quota in
                    self?.dispatchFsReply(reqId: reqId, ok: true, payload: ["usage": usage, "quota": quota])
                }
            }
        case "fsStat":
            if let reqId = Self.asInt(body["reqId"]),
               let folder = body["dir"] as? String,
               let key = body["key"] as? String {
                offlineStore.stat(folder: folder, key: key) { [weak self] size in
                    if let size = size {
                        self?.dispatchFsReply(reqId: reqId, ok: true, payload: ["exists": true, "size": size])
                    } else {
                        self?.dispatchFsReply(reqId: reqId, ok: true, payload: ["exists": false])
                    }
                }
            }
        case "fsWriteBegin":
            if let reqId = Self.asInt(body["reqId"]),
               let uploadId = body["uploadId"] as? String,
               let folder = body["dir"] as? String,
               let key = body["key"] as? String {
                let mime = (body["mime"] as? String) ?? ""
                do {
                    try offlineStore.writeBegin(uploadId: uploadId, folder: folder, key: key, mime: mime)
                    dispatchFsReply(reqId: reqId, ok: true, payload: [:])
                } catch let err as OfflineStoreError {
                    dispatchFsError(reqId: reqId, err: err)
                } catch {
                    dispatchFsError(reqId: reqId, err: .io(error.localizedDescription))
                }
            }
        case "fsWriteChunk":
            if let reqId = Self.asInt(body["reqId"]),
               let uploadId = body["uploadId"] as? String,
               let b64 = body["data"] as? String,
               let data = Data(base64Encoded: b64) {
                do {
                    try offlineStore.writeChunk(uploadId: uploadId, data: data)
                    dispatchFsReply(reqId: reqId, ok: true, payload: [:])
                } catch let err as OfflineStoreError {
                    dispatchFsError(reqId: reqId, err: err)
                } catch {
                    dispatchFsError(reqId: reqId, err: .io(error.localizedDescription))
                }
            }
        case "fsWriteCommit":
            if let reqId = Self.asInt(body["reqId"]),
               let uploadId = body["uploadId"] as? String {
                offlineStore.writeCommit(uploadId: uploadId) { [weak self] res in
                    switch res {
                    case .success(let size):
                        self?.dispatchFsReply(reqId: reqId, ok: true, payload: ["size": size])
                    case .failure(let err):
                        self?.dispatchFsError(reqId: reqId, err: err)
                    }
                }
            }
        case "fsDownload":
            if let reqId = Self.asInt(body["reqId"]),
               let downloadId = body["downloadId"] as? String,
               let folder = body["dir"] as? String,
               let key = body["key"] as? String,
               let urlString = body["url"] as? String {
                let headers = (body["headers"] as? [String: String]) ?? [:]
                let maxBytes = Int64(Self.asDouble(body["maxBytes"]) ?? 0)
                WKWebsiteDataStore.default().httpCookieStore.getAllCookies { [weak self] cookies in
                    guard let self = self else { return }
                    self.audioEngine.updateCookies(cookies)
                    self.offlineStore.downloadFile(
                        downloadId: downloadId,
                        folder: folder,
                        key: key,
                        urlString: urlString,
                        headers: headers,
                        maxBytes: maxBytes,
                        cookies: cookies
                    ) { [weak self] res in
                        switch res {
                        case .success(let outcome):
                            var payload: [String: Any] = [
                                "size": outcome.size,
                                "contentType": outcome.contentType,
                            ]
                            if let audioRef = outcome.audioRef {
                                payload["audioRef"] = audioRef
                            }
                            self?.dispatchFsReply(reqId: reqId, ok: true, payload: payload)
                        case .failure(let err):
                            self?.dispatchFsError(reqId: reqId, err: err)
                        }
                    }
                }
            }
        case "fsDownloadCancel":
            if let downloadId = body["downloadId"] as? String {
                offlineStore.cancelDownload(downloadId: downloadId)
            }
        case "fsRemoveFile":
            if let reqId = Self.asInt(body["reqId"]),
               let folder = body["dir"] as? String,
               let key = body["key"] as? String {
                offlineStore.removeFile(folder: folder, key: key) { [weak self] in
                    self?.dispatchFsReply(reqId: reqId, ok: true, payload: [:])
                }
            }
        case "fsRemoveFolder":
            if let reqId = Self.asInt(body["reqId"]),
               let folder = body["dir"] as? String {
                offlineStore.removeFolder(folder: folder) { [weak self] in
                    self?.dispatchFsReply(reqId: reqId, ok: true, payload: [:])
                }
            }
        default:
            break
        }
    }

    private func dispatchNativeAction(_ action: String, arg: String?) {
        let jsAction = Self.jsString(action)
        let jsArg = arg.map { Self.jsString($0) } ?? "undefined"
        let js = "window.__hmNativeAction && window.__hmNativeAction(\(jsAction), \(jsArg));"
        webView?.evaluateJavaScript(js, completionHandler: nil)
    }

    private func dispatchDeckEvent(deckId: Int, event: String, payload: [String: Any]) {
        if !isSyncingForeground && event != "ended" && event != "error" && UIApplication.shared.applicationState != .active {
            if event == "timeupdate" {
                let cur = Self.asDouble(payload["currentTime"]) ?? 0
                let dur = Self.asDouble(payload["duration"]) ?? 0
                guard dur > 0 && (dur - cur) <= 12.0 else {
                    return
                }
                if bgTransitionTask == .invalid {
                    holdBackgroundTransitionWindow()
                }
                let now = ProcessInfo.processInfo.systemUptime
                if now - lastBgTimeUpdateAt < 0.35 {
                    return
                }
                lastBgTimeUpdateAt = now
            } else if bgTransitionTask == .invalid {
                return
            }
        }
        guard let data = try? JSONSerialization.data(withJSONObject: payload, options: []),
              let jsonStr = String(data: data, encoding: .utf8) else { return }
        let jsEvent = Self.jsString(event)
        let js = "window.__hmIosDeckEvent && window.__hmIosDeckEvent(\(deckId), \(jsEvent), \(jsonStr));"
        webView?.evaluateJavaScript(js, completionHandler: nil)
    }

    private func dispatchIosAuthEvent(kind: String, value: String) {
        let jsKind = Self.jsString(kind)
        let jsVal = Self.jsString(value)
        let js = "window.__hmIosAuthEvent && window.__hmIosAuthEvent(\(jsKind), \(jsVal));"
        webView?.evaluateJavaScript(js, completionHandler: nil)
    }

    private func dispatchIosSearchEvent(kind: String, value: String) {
        let jsKind = Self.jsString(kind)
        let jsVal = Self.jsString(value)
        let js = "window.__hmIosSearchEvent && window.__hmIosSearchEvent(\(jsKind), \(jsVal));"
        webView?.evaluateJavaScript(js, completionHandler: nil)
    }

    private func dispatchFsReply(reqId: Int, ok: Bool, payload: [String: Any], errName: String? = nil, errMsg: String? = nil) {
        DispatchQueue.main.async { [weak self] in
            guard let self = self,
                  let data = try? JSONSerialization.data(withJSONObject: payload, options: []),
                  let jsonStr = String(data: data, encoding: .utf8) else { return }
            let jsName = errName.map { Self.jsString($0) } ?? "null"
            let jsMsg = errMsg.map { Self.jsString($0) } ?? "null"
            let js = "window.__hmIosFsReply && window.__hmIosFsReply(\(reqId), \(ok ? "true" : "false"), \(jsonStr), \(jsName), \(jsMsg));"
            self.webView?.evaluateJavaScript(js, completionHandler: nil)
        }
    }

    private func dispatchFsError(reqId: Int, err: OfflineStoreError) {
        dispatchFsReply(reqId: reqId, ok: false, payload: [:], errName: err.jsName, errMsg: err.jsMessage)
    }

    private static func asInt(_ val: Any?) -> Int? {
        if let i = val as? Int { return i }
        if let n = val as? NSNumber { return n.intValue }
        if let d = val as? Double, d.isFinite { return Int(d) }
        return nil
    }

    private static func asDouble(_ val: Any?) -> Double? {
        if let d = val as? Double { return d }
        if let i = val as? Int { return Double(i) }
        if let n = val as? NSNumber { return n.doubleValue }
        return nil
    }

    private static func synthesizedHttpsFallback(for url: URL) -> URL? {
        guard let scheme = url.scheme?.lowercased(), scheme == "youtube" || scheme == "vnd.youtube" else {
            return nil
        }
        guard var comps = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            return nil
        }
        comps.scheme = "https"
        if let host = comps.host?.lowercased(), !host.isEmpty {
            if host != "youtube.com" && !host.hasSuffix(".youtube.com") && host != "youtu.be" {
                comps.host = "www.youtube.com"
                comps.path = "/\(host)\(comps.path)"
            }
        } else {
            comps.host = "www.youtube.com"
        }
        return comps.url
    }

    private static func jsString(_ s: String) -> String {
        guard let data = try? JSONSerialization.data(withJSONObject: [s], options: []),
              let arr = String(data: data, encoding: .utf8),
              arr.count >= 2 else {
            return "\"\""
        }
        return String(arr.dropFirst().dropLast())
    }
}
