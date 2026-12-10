package ru.homemusic.app

import android.Manifest
import android.annotation.SuppressLint
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder

class MainActivity : AppCompatActivity() {

    private lateinit var webView: WebView
    private lateinit var offlineView: LinearLayout
    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private var pageReady = false
    private var askedNotifPerm = false
    private var pendingRoute: String? = null
    @Volatile
    var safeTopDp: Int = 0
        private set
    private val uiScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    private val fileChooserLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult(),
    ) { result ->
        val uris = WebChromeClient.FileChooserParams.parseResult(result.resultCode, result.data)
        filePathCallback?.onReceiveValue(uris)
        filePathCallback = null
    }

    private val notifPermLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted) {
            MediaPlaybackService.sync(applicationContext)
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        WindowCompat.setDecorFitsSystemWindows(window, false)
        @Suppress("DEPRECATION")
        window.statusBarColor = Color.TRANSPARENT
        @Suppress("DEPRECATION")
        window.navigationBarColor = Color.parseColor("#0B0B0B")
        val insetsController = WindowCompat.getInsetsController(window, window.decorView)
        insetsController.isAppearanceLightStatusBars = false
        insetsController.isAppearanceLightNavigationBars = false

        val root = FrameLayout(this).apply {
            setBackgroundColor(Color.parseColor("#0B0B0B"))
        }

        webView = WebView(this).apply {
            setBackgroundColor(Color.parseColor("#0B0B0B"))
            overScrollMode = View.OVER_SCROLL_NEVER
            isVerticalScrollBarEnabled = false
            isHorizontalScrollBarEnabled = false
        }

        offlineView = buildOfflineView()
        root.addView(webView, FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT))
        root.addView(offlineView, FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT))
        setContentView(root)

        ViewCompat.setOnApplyWindowInsetsListener(root) { v, insets ->
            val topBars = insets.getInsets(
                WindowInsetsCompat.Type.statusBars() or WindowInsetsCompat.Type.displayCutout(),
            )
            val bottomBars = insets.getInsets(
                WindowInsetsCompat.Type.navigationBars() or WindowInsetsCompat.Type.ime(),
            )
            // Keep top padding 0 so page/hero gradients bleed edge-to-edge behind the transparent status bar
            // just like iOS, while passing the exact status bar height via `--hm-safe-top`.
            v.setPadding(bottomBars.left, 0, bottomBars.right, bottomBars.bottom)
            val density = resources.displayMetrics.density.coerceAtLeast(1f)
            val nextTop = (topBars.top / density + 0.5f).toInt()
            if (nextTop != safeTopDp) {
                safeTopDp = nextTop
                if (pageReady) injectSafeArea()
            }
            insets
        }

        configureWebView()
        registerBackHandler()
        requestNotificationPermissionIfNeeded()

        MediaSessionHub.actionSink = { action, arg ->
            runOnUiThread { dispatchToJs(action, arg) }
        }

        val startRoute = extractRoute(intent)
        val initialUrl = if (startRoute != null) {
            "${BuildConfig.SERVER_URL}/#$startRoute"
        } else {
            BuildConfig.SERVER_URL
        }
        webView.loadUrl(initialUrl)
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun configureWebView() {
        val cm = CookieManager.getInstance()
        cm.setAcceptCookie(true)
        cm.setAcceptThirdPartyCookies(webView, true)

        with(webView.settings) {
            javaScriptEnabled = true
            domStorageEnabled = true
            databaseEnabled = true
            mediaPlaybackRequiresUserGesture = false
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            cacheMode = WebSettings.LOAD_DEFAULT
            allowFileAccess = false
            allowContentAccess = true
            useWideViewPort = true
            loadWithOverviewMode = true
            setSupportZoom(false)
            userAgentString = "$userAgentString HomeMusicAndroid/${BuildConfig.VERSION_NAME}"
        }

        webView.addJavascriptInterface(HomeMusicBridge(this), "HomeMusicAndroid")

        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                val uri = request?.url ?: return false
                val host = uri.host?.lowercase() ?: return false
                if (host == BuildConfig.SERVER_HOST.lowercase()) {
                    return false
                }
                openExternalUri(uri)
                return true
            }

            override fun onPageFinished(view: WebView?, url: String?) {
                super.onPageFinished(view, url)
                CookieManager.getInstance().flush()
                if (offlineView.visibility != View.VISIBLE) {
                    pageReady = true
                    injectSafeArea()
                    pendingRoute?.let { route ->
                        pendingRoute = null
                        dispatchToJs("openRoute", route)
                    }
                }
            }

            override fun onReceivedError(
                view: WebView?,
                request: WebResourceRequest?,
                error: WebResourceError?,
            ) {
                super.onReceivedError(view, request, error)
                if (request?.isForMainFrame == true) {
                    pageReady = false
                    offlineView.visibility = View.VISIBLE
                }
            }
        }

        webView.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                webView: WebView?,
                filePathCallback: ValueCallback<Array<Uri>>?,
                fileChooserParams: FileChooserParams?,
            ): Boolean {
                this@MainActivity.filePathCallback?.onReceiveValue(null)
                this@MainActivity.filePathCallback = filePathCallback
                val chooserIntent = fileChooserParams?.createIntent() ?: return false
                return try {
                    fileChooserLauncher.launch(chooserIntent)
                    true
                } catch (_: Exception) {
                    this@MainActivity.filePathCallback = null
                    false
                }
            }
        }
    }

    private fun buildOfflineView(): LinearLayout {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(Color.parseColor("#0B0B0B"))
            val pad = (32 * resources.displayMetrics.density).toInt()
            setPadding(pad, pad, pad, pad)
            visibility = View.GONE
        }
        val title = TextView(this).apply {
            text = getString(R.string.offline_title)
            setTextColor(Color.parseColor("#F5F5F5"))
            textSize = 20f
            gravity = Gravity.CENTER
        }
        val hint = TextView(this).apply {
            text = getString(R.string.offline_hint)
            setTextColor(Color.parseColor("#9E9E9E"))
            textSize = 14f
            gravity = Gravity.CENTER
            val top = (10 * resources.displayMetrics.density).toInt()
            val bot = (24 * resources.displayMetrics.density).toInt()
            setPadding(0, top, 0, bot)
        }
        val retryBtn = Button(this).apply {
            text = getString(R.string.retry)
            setTextColor(Color.parseColor("#0B0B0B"))
            setBackgroundColor(Color.parseColor("#1DB954"))
            setOnClickListener {
                offlineView.visibility = View.GONE
                webView.loadUrl(BuildConfig.SERVER_URL)
            }
        }
        box.addView(title)
        box.addView(hint)
        box.addView(retryBtn)
        return box
    }

    private fun registerBackHandler() {
        onBackPressedDispatcher.addCallback(
            this,
            object : OnBackPressedCallback(true) {
                override fun handleOnBackPressed() {
                    if (pageReady) {
                        dispatchToJs("back", null)
                    } else {
                        moveTaskToBack(true)
                    }
                }
            },
        )
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        val route = extractRoute(intent) ?: return
        if (pageReady) {
            dispatchToJs("openRoute", route)
        } else {
            pendingRoute = route
        }
    }

    private fun extractRoute(intent: Intent?): String? {
        if (intent == null) return null
        if (intent.action == Intent.ACTION_SEND && intent.type == "text/plain") {
            val shared = intent.getStringExtra(Intent.EXTRA_TEXT)?.trim().orEmpty()
            val urlMatch = Regex("""https?://\S+""").find(shared)?.value
            if (urlMatch != null) {
                return "/open?url=${URLEncoder.encode(urlMatch, "UTF-8")}"
            }
            if (shared.isNotBlank()) {
                return "/search?q=${URLEncoder.encode(shared, "UTF-8")}"
            }
        }
        val data = intent.data ?: return null
        if (data.host?.equals(BuildConfig.SERVER_HOST, ignoreCase = true) == true) {
            val frag = data.fragment
            if (!frag.isNullOrBlank()) {
                return if (frag.startsWith("/")) frag else "/$frag"
            }
            val path = data.encodedPath?.takeIf { it.isNotBlank() && it != "/" }
            val query = data.encodedQuery?.takeIf { it.isNotBlank() }
            if (path != null) {
                return if (query != null) "$path?$query" else path
            }
        }
        return null
    }

    private fun injectSafeArea() {
        val px = safeTopDp
        webView.evaluateJavascript(
            "document.documentElement.style.setProperty('--hm-safe-top', '${px}px');",
            null,
        )
    }

    private fun dispatchToJs(action: String, arg: String?) {
        val jsAction = JSONObject.quote(action)
        val jsArg = if (arg != null) JSONObject.quote(arg) else "undefined"
        webView.evaluateJavascript("window.__hmNativeAction && window.__hmNativeAction($jsAction, $jsArg);", null)
    }

    private fun openExternalUri(uri: Uri) {
        runCatching {
            startActivity(Intent(Intent.ACTION_VIEW, uri).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
    }

    fun requestNotificationPermissionIfNeeded() {
        if (askedNotifPerm || Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
        askedNotifPerm = true
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            notifPermLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    fun openBatteryOptimizationSettings() {
        val pm = getSystemService(PowerManager::class.java)
        val ignoring = pm.isIgnoringBatteryOptimizations(packageName)
        val intent = if (!ignoring) {
            Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName"))
        } else {
            Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)
        }
        runCatching { startActivity(intent) }.onFailure {
            runCatching {
                startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))
            }
        }
    }

    fun downloadAndInstallApk(relativeOrFullUrl: String) {
        val targetUrl = if (relativeOrFullUrl.startsWith("http")) {
            relativeOrFullUrl
        } else {
            BuildConfig.SERVER_URL.trimEnd('/') + "/" + relativeOrFullUrl.trimStart('/')
        }
        Toast.makeText(this, "Скачиваю обновление HomeMusic…", Toast.LENGTH_SHORT).show()
        uiScope.launch {
            val apkFile = withContext(Dispatchers.IO) { downloadApkFile(targetUrl) }
            if (apkFile == null) {
                Toast.makeText(this@MainActivity, "Не удалось скачать обновление", Toast.LENGTH_LONG).show()
                return@launch
            }
            val uri = FileProvider.getUriForFile(this@MainActivity, "${BuildConfig.APPLICATION_ID}.fileprovider", apkFile)
            val installIntent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            runCatching { startActivity(installIntent) }.onFailure {
                Toast.makeText(this@MainActivity, "Не удалось открыть установщик", Toast.LENGTH_LONG).show()
            }
        }
    }

    private fun downloadApkFile(urlStr: String): File? {
        return try {
            val dir = File(cacheDir, "updates").apply { mkdirs() }
            val out = File(dir, "HomeMusic.apk")
            val conn = (URL(urlStr).openConnection() as HttpURLConnection).apply {
                connectTimeout = 15_000
                readTimeout = 60_000
                instanceFollowRedirects = true
                val cookie = runCatching { CookieManager.getInstance().getCookie(urlStr) }.getOrNull()
                if (!cookie.isNullOrBlank()) setRequestProperty("Cookie", cookie)
            }
            try {
                if (conn.responseCode !in 200..299) return null
                conn.inputStream.use { input ->
                    out.outputStream().use { output -> input.copyTo(output) }
                }
                out
            } finally {
                conn.disconnect()
            }
        } catch (_: Exception) {
            null
        }
    }

    override fun onPause() {
        CookieManager.getInstance().flush()
        super.onPause()
    }

    override fun onDestroy() {
        uiScope.cancel()
        if (MediaSessionHub.actionSink != null) {
            MediaSessionHub.actionSink = null
        }
        MediaPlaybackService.clear(applicationContext)
        webView.destroy()
        super.onDestroy()
    }
}

class HomeMusicBridge(private val activity: MainActivity) {

    @JavascriptInterface
    fun getVersionCode(): Int = BuildConfig.VERSION_CODE

    @JavascriptInterface
    fun getVersionName(): String = BuildConfig.VERSION_NAME

    @JavascriptInterface
    fun getSafeTop(): Int = activity.safeTopDp

    @JavascriptInterface
    fun setMetadata(
        title: String,
        artist: String,
        album: String,
        coverUrl: String,
        durationMs: Long,
        liked: Boolean,
        hasNext: Boolean,
    ) {
        MediaSessionHub.currentMeta = TrackMeta(
            title = title,
            artist = artist,
            album = album,
            coverUrl = coverUrl,
            durationMs = durationMs,
            liked = liked,
            hasNext = hasNext,
        )
        activity.runOnUiThread {
            if (MediaSessionHub.currentPlayback.state != "stopped") {
                MediaPlaybackService.sync(activity.applicationContext)
            }
        }
    }

    @JavascriptInterface
    fun setPlaybackState(state: String, positionMs: Long, speed: Float) {
        MediaSessionHub.currentPlayback = PlaybackSnapshot(state, positionMs, speed)
        activity.runOnUiThread {
            if (state == "playing") {
                activity.requestNotificationPermissionIfNeeded()
            }
            MediaPlaybackService.sync(activity.applicationContext)
        }
    }

    @JavascriptInterface
    fun setLiked(liked: Boolean) {
        val cur = MediaSessionHub.currentMeta ?: return
        if (cur.liked == liked) return
        MediaSessionHub.currentMeta = cur.copy(liked = liked)
        activity.runOnUiThread {
            MediaPlaybackService.sync(activity.applicationContext)
        }
    }

    @JavascriptInterface
    fun clearSession() {
        MediaSessionHub.currentMeta = null
        MediaSessionHub.currentPlayback = PlaybackSnapshot("stopped", 0L, 1f)
        activity.runOnUiThread {
            MediaPlaybackService.clear(activity.applicationContext)
        }
    }

    @JavascriptInterface
    fun openBatterySettings() {
        activity.runOnUiThread { activity.openBatteryOptimizationSettings() }
    }

    @JavascriptInterface
    fun installUpdate(downloadUrl: String) {
        activity.runOnUiThread { activity.downloadAndInstallApk(downloadUrl) }
    }

    @JavascriptInterface
    fun minimize() {
        activity.runOnUiThread { activity.moveTaskToBack(true) }
    }
}
