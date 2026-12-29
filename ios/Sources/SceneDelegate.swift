import UIKit

final class SceneDelegate: UIResponder, UIWindowSceneDelegate {
    var window: UIWindow?
    private var mainController: MainViewController?

    func scene(
        _ scene: UIScene,
        willConnectTo session: UISceneSession,
        options connectionOptions: UIScene.ConnectionOptions
    ) {
        guard let windowScene = scene as? UIWindowScene else { return }
        let bgColor = UIColor(red: 11.0 / 255.0, green: 11.0 / 255.0, blue: 11.0 / 255.0, alpha: 1.0)
        let win = UIWindow(windowScene: windowScene)
        win.overrideUserInterfaceStyle = .dark
        win.backgroundColor = bgColor

        let vc = MainViewController()
        mainController = vc
        win.rootViewController = vc
        window = win

        if let urlContext = connectionOptions.urlContexts.first {
            vc.handleIncomingURL(urlContext.url)
        } else if let activity = connectionOptions.userActivities.first(where: { $0.activityType == NSUserActivityTypeBrowsingWeb }),
                  let url = activity.webpageURL {
            vc.handleIncomingURL(url)
        }

        win.makeKeyAndVisible()
    }

    func scene(_ scene: UIScene, openURLContexts URLContexts: Set<UIOpenURLContext>) {
        guard let url = URLContexts.first?.url else { return }
        mainController?.handleIncomingURL(url)
    }

    func scene(_ scene: UIScene, continue userActivity: NSUserActivity) {
        guard userActivity.activityType == NSUserActivityTypeBrowsingWeb,
              let url = userActivity.webpageURL else { return }
        mainController?.handleIncomingURL(url)
    }
}
