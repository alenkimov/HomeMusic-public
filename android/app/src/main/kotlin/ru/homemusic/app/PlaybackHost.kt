package ru.homemusic.app

import android.content.Context
import android.content.MutableContextWrapper
import android.os.Handler
import android.os.Looper
import android.view.ViewGroup
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import org.json.JSONObject

/**
 * The page owns the audio element, queue and pending transitions. Keep that same page alive
 * with the playback service when Android removes the task. All view operations run on main.
 */
internal object PlaybackHost {
    private val main = Handler(Looper.getMainLooper())
    private var view: WebView? = null
    private var bridge: HomeMusicBridge? = null
    private var context: MutableContextWrapper? = null
    private var detached = false

    private val backgroundClient = object : WebViewClient() {
        override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?) = true
    }

    /** Return a running page without reloading it or replacing its JS interface. */
    fun take(activity: MainActivity): WebView? {
        val player = view ?: return null
        main.removeCallbacks(expire)
        detached = false
        (player.parent as? ViewGroup)?.removeView(player)
        context?.setBaseContext(activity)
        bridge?.activity = activity
        return player
    }

    fun create(activity: MainActivity): WebView {
        val wrapper = MutableContextWrapper(activity.applicationContext)
        context = wrapper
        val player = WebView(wrapper)
        wrapper.setBaseContext(activity)
        view = player
        val api = HomeMusicBridge(activity.applicationContext)
        api.activity = activity
        bridge = api
        player.addJavascriptInterface(api, "HomeMusicAndroid")
        MediaSessionHub.actionSink = { action, arg ->
            main.post { if (view === player) dispatch(action, arg) }
        }
        return player
    }

    fun dispatch(action: String, arg: String?) {
        val jsAction = JSONObject.quote(action)
        val jsArg = if (arg != null) JSONObject.quote(arg) else "undefined"
        view?.evaluateJavascript("window.__hmNativeAction && window.__hmNativeAction($jsAction, $jsArg);", null)
    }

    fun detach(activity: MainActivity, ready: Boolean) {
        val player = view ?: return
        if (bridge?.activity !== activity) return
        bridge?.activity = null
        player.webChromeClient = null
        player.webViewClient = backgroundClient
        (player.parent as? ViewGroup)?.removeView(player)
        context?.setBaseContext(activity.applicationContext)
        detached = true
        if (!ready || !active()) {
            release()
            MediaPlaybackService.clear(activity.applicationContext)
        }
    }

    private fun active(): Boolean {
        val state = MediaSessionHub.currentPlayback.state
        return MediaSessionHub.currentMeta != null && (state == "playing" || state == "buffering")
    }

    // Allow resume via the notification after a background pause, without retaining
    // an idle renderer indefinitely if the listener never comes back.
    private val expire = Runnable {
        if (detached && !active()) {
            val app = view?.context?.applicationContext
            release()
            if (app != null) MediaPlaybackService.clear(app)
        }
    }

    fun stateChanged() {
        main.removeCallbacks(expire)
        if (detached && !active()) main.postDelayed(expire, 5 * 60_000L)
    }

    fun serviceDestroyed() {
        if (detached) release()
    }

    private fun release() {
        main.removeCallbacks(expire)
        MediaSessionHub.actionSink = null
        MediaSessionHub.currentMeta = null
        MediaSessionHub.currentPlayback = PlaybackSnapshot("stopped", 0L, 1f)
        bridge?.closed = true
        bridge = null
        view?.destroy()
        view = null
        context = null
        detached = false
    }
}
