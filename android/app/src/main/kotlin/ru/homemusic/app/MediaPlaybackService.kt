package ru.homemusic.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.os.SystemClock
import android.support.v4.media.MediaMetadataCompat
import android.support.v4.media.session.MediaSessionCompat
import android.support.v4.media.session.PlaybackStateCompat
import android.util.LruCache
import android.webkit.CookieManager
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import androidx.media.app.NotificationCompat.MediaStyle
import androidx.media.session.MediaButtonReceiver
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.net.HttpURLConnection
import java.net.URL

data class TrackMeta(
    val title: String,
    val artist: String,
    val album: String,
    val coverUrl: String,
    val durationMs: Long,
    val liked: Boolean,
    val hasNext: Boolean,
)

data class PlaybackSnapshot(
    val state: String, // "playing" | "paused" | "buffering" | "stopped"
    val positionMs: Long,
    val speed: Float,
)

object MediaSessionHub {
    @Volatile
    var actionSink: ((action: String, arg: String?) -> Unit)? = null

    @Volatile
    var currentMeta: TrackMeta? = null

    @Volatile
    var currentPlayback: PlaybackSnapshot = PlaybackSnapshot("stopped", 0L, 1f)

    fun dispatch(action: String, arg: String? = null) {
        actionSink?.invoke(action, arg)
    }
}

class MediaPlaybackService : Service() {

    companion object {
        const val CHANNEL_ID = "homemusic_playback"
        const val NOTIF_ID = 4201

        const val ACTION_SYNC = "ru.homemusic.app.action.SYNC"
        const val ACTION_CLEAR = "ru.homemusic.app.action.CLEAR"
        const val ACTION_TOGGLE_LIKE = "ru.homemusic.app.action.TOGGLE_LIKE"
        private const val ACTION_PREV = "ru.homemusic.app.action.PREV"
        private const val ACTION_PLAY_PAUSE = "ru.homemusic.app.action.PLAY_PAUSE"
        private const val ACTION_NEXT = "ru.homemusic.app.action.NEXT"

        fun sync(context: Context) {
            val intent = Intent(context, MediaPlaybackService::class.java).setAction(ACTION_SYNC)
            if (MediaSessionHub.currentPlayback.state == "playing" || MediaSessionHub.currentPlayback.state == "buffering") {
                ContextCompat.startForegroundService(context, intent)
            } else {
                try {
                    context.startService(intent)
                } catch (_: IllegalStateException) {
                    ContextCompat.startForegroundService(context, intent)
                }
            }
        }

        fun clear(context: Context) {
            try {
                context.startService(Intent(context, MediaPlaybackService::class.java).setAction(ACTION_CLEAR))
            } catch (_: IllegalStateException) {
                context.stopService(Intent(context, MediaPlaybackService::class.java))
            }
        }
    }

    private lateinit var mediaSession: MediaSessionCompat
    private lateinit var audioManager: AudioManager
    private lateinit var notificationManager: NotificationManager
    private var wakeLock: PowerManager.WakeLock? = null
    private var focusRequest: AudioFocusRequest? = null
    private var pausedByTransientFocus = false
    private var isForeground = false
    private var noisyRegistered = false

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var artJob: Job? = null
    private var lastArtUrl: String? = null
    private var currentArt: Bitmap? = null
    private val artCache = object : LruCache<String, Bitmap>(16) {}

    private val noisyReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            if (intent?.action == AudioManager.ACTION_AUDIO_BECOMING_NOISY) {
                if (MediaSessionHub.currentPlayback.state == "playing") {
                    MediaSessionHub.dispatch("pause")
                }
            }
        }
    }

    private val focusListener = AudioManager.OnAudioFocusChangeListener { change ->
        when (change) {
            AudioManager.AUDIOFOCUS_LOSS -> {
                pausedByTransientFocus = false
                if (MediaSessionHub.currentPlayback.state == "playing") {
                    MediaSessionHub.dispatch("pause")
                }
            }
            AudioManager.AUDIOFOCUS_LOSS_TRANSIENT -> {
                if (MediaSessionHub.currentPlayback.state == "playing") {
                    pausedByTransientFocus = true
                    MediaSessionHub.dispatch("pause")
                }
            }
            AudioManager.AUDIOFOCUS_GAIN -> {
                if (pausedByTransientFocus) {
                    pausedByTransientFocus = false
                    MediaSessionHub.dispatch("play")
                }
            }
        }
    }

    override fun onCreate() {
        super.onCreate()
        audioManager = getSystemService(AudioManager::class.java)
        notificationManager = getSystemService(NotificationManager::class.java)
        ensureChannel()

        val pm = getSystemService(PowerManager::class.java)
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "HomeMusic:Playback").apply {
            setReferenceCounted(false)
        }

        val sessionIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            },
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        mediaSession = MediaSessionCompat(this, "HomeMusicSession").apply {
            setSessionActivity(sessionIntent)
            setCallback(object : MediaSessionCompat.Callback() {
                override fun onPlay() {
                    MediaSessionHub.dispatch("play")
                }

                override fun onPause() {
                    pausedByTransientFocus = false
                    MediaSessionHub.dispatch("pause")
                }

                override fun onSkipToNext() {
                    MediaSessionHub.dispatch("next")
                }

                override fun onSkipToPrevious() {
                    MediaSessionHub.dispatch("prev")
                }

                override fun onSeekTo(pos: Long) {
                    MediaSessionHub.dispatch("seekto", pos.toString())
                }

                override fun onStop() {
                    pausedByTransientFocus = false
                    MediaSessionHub.dispatch("pause")
                    stopPlaybackService()
                }

                override fun onCustomAction(action: String?, extras: android.os.Bundle?) {
                    if (action == ACTION_TOGGLE_LIKE) {
                        MediaSessionHub.dispatch("toggleLike")
                    }
                }
            })
            isActive = true
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        MediaButtonReceiver.handleIntent(mediaSession, intent)
        when (intent?.action) {
            ACTION_CLEAR -> {
                stopPlaybackService()
                return START_NOT_STICKY
            }
            ACTION_PREV -> MediaSessionHub.dispatch("prev")
            ACTION_PLAY_PAUSE -> {
                if (MediaSessionHub.currentPlayback.state == "playing") {
                    pausedByTransientFocus = false
                    MediaSessionHub.dispatch("pause")
                } else {
                    MediaSessionHub.dispatch("play")
                }
            }
            ACTION_NEXT -> MediaSessionHub.dispatch("next")
            ACTION_TOGGLE_LIKE -> MediaSessionHub.dispatch("toggleLike")
            else -> applySnapshot()
        }
        return START_NOT_STICKY
    }

    private fun applySnapshot() {
        val meta = MediaSessionHub.currentMeta
        val pb = MediaSessionHub.currentPlayback
        if (meta == null || pb.state == "stopped") {
            stopPlaybackService()
            return
        }

        val playing = pb.state == "playing" || pb.state == "buffering"
        if (playing) {
            requestAudioFocus()
            acquireWakeLock()
            registerNoisy()
        } else {
            releaseWakeLock()
            unregisterNoisy()
        }

        updatePlaybackState(meta, pb)
        updateMetadata(meta, currentArt)
        postNotification(meta, pb)

        if (meta.coverUrl.isNotBlank() && meta.coverUrl != lastArtUrl) {
            lastArtUrl = meta.coverUrl
            val cached = artCache.get(meta.coverUrl)
            if (cached != null) {
                currentArt = cached
                updateMetadata(meta, cached)
                postNotification(meta, pb)
            } else {
                artJob?.cancel()
                val targetUrl = meta.coverUrl
                artJob = scope.launch {
                    val bmp = loadArtworkBitmap(targetUrl)
                    if (bmp != null && lastArtUrl == targetUrl) {
                        artCache.put(targetUrl, bmp)
                        currentArt = bmp
                        val latestMeta = MediaSessionHub.currentMeta ?: return@launch
                        val latestPb = MediaSessionHub.currentPlayback
                        if (latestPb.state != "stopped") {
                            updateMetadata(latestMeta, bmp)
                            postNotification(latestMeta, latestPb)
                        }
                    }
                }
            }
        } else if (meta.coverUrl.isBlank()) {
            lastArtUrl = null
            currentArt = null
            updateMetadata(meta, null)
            postNotification(meta, pb)
        }
    }

    private fun updateMetadata(meta: TrackMeta, art: Bitmap?) {
        val builder = MediaMetadataCompat.Builder()
            .putString(MediaMetadataCompat.METADATA_KEY_TITLE, meta.title)
            .putString(MediaMetadataCompat.METADATA_KEY_ARTIST, meta.artist)
            .putString(MediaMetadataCompat.METADATA_KEY_ALBUM, meta.album)
            .putLong(MediaMetadataCompat.METADATA_KEY_DURATION, if (meta.durationMs > 0) meta.durationMs else -1L)
        if (art != null) {
            builder.putBitmap(MediaMetadataCompat.METADATA_KEY_ALBUM_ART, art)
            builder.putBitmap(MediaMetadataCompat.METADATA_KEY_ART, art)
        }
        mediaSession.setMetadata(builder.build())
    }

    private fun updatePlaybackState(meta: TrackMeta, pb: PlaybackSnapshot) {
        val stateInt = when (pb.state) {
            "playing" -> PlaybackStateCompat.STATE_PLAYING
            "buffering" -> PlaybackStateCompat.STATE_BUFFERING
            "paused" -> PlaybackStateCompat.STATE_PAUSED
            else -> PlaybackStateCompat.STATE_STOPPED
        }
        var actions = PlaybackStateCompat.ACTION_PLAY or
            PlaybackStateCompat.ACTION_PAUSE or
            PlaybackStateCompat.ACTION_PLAY_PAUSE or
            PlaybackStateCompat.ACTION_SKIP_TO_PREVIOUS or
            PlaybackStateCompat.ACTION_SEEK_TO or
            PlaybackStateCompat.ACTION_STOP
        if (meta.hasNext) {
            actions = actions or PlaybackStateCompat.ACTION_SKIP_TO_NEXT
        }
        val likeAction = PlaybackStateCompat.CustomAction.Builder(
            ACTION_TOGGLE_LIKE,
            if (meta.liked) "Убрать из любимого" else "Нравится",
            if (meta.liked) R.drawable.ic_heart_filled else R.drawable.ic_heart_outline,
        ).build()

        val speed = if (stateInt == PlaybackStateCompat.STATE_PLAYING) pb.speed else 0f
        val state = PlaybackStateCompat.Builder()
            .setActions(actions)
            .addCustomAction(likeAction)
            .setState(stateInt, pb.positionMs, speed, SystemClock.elapsedRealtime())
            .build()
        mediaSession.setPlaybackState(state)
    }

    private fun postNotification(meta: TrackMeta, pb: PlaybackSnapshot) {
        val playing = pb.state == "playing" || pb.state == "buffering"
        val notif = buildNotification(meta, playing)
        if (playing) {
            if (!isForeground) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    startForeground(NOTIF_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK)
                } else {
                    startForeground(NOTIF_ID, notif)
                }
                isForeground = true
            } else {
                notificationManager.notify(NOTIF_ID, notif)
            }
        } else {
            if (isForeground) {
                stopForeground(STOP_FOREGROUND_DETACH)
                isForeground = false
            }
            notificationManager.notify(NOTIF_ID, notif)
        }
    }

    private fun buildNotification(meta: TrackMeta, playing: Boolean): Notification {
        val contentIntent = PendingIntent.getActivity(
            this,
            1,
            Intent(this, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            },
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        val builder = NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle(meta.title)
            .setContentText(meta.artist)
            .setSubText(meta.album.takeIf { it.isNotBlank() })
            .setSmallIcon(R.drawable.ic_notification)
            .setLargeIcon(currentArt)
            .setContentIntent(contentIntent)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setOnlyAlertOnce(true)
            .setOngoing(playing)
            .setShowWhen(false)
            .addAction(R.drawable.ic_prev, "Предыдущий", servicePendingIntent(ACTION_PREV, 10))
            .addAction(
                if (playing) R.drawable.ic_pause else R.drawable.ic_play,
                if (playing) "Пауза" else "Играть",
                servicePendingIntent(ACTION_PLAY_PAUSE, 11),
            )
            .addAction(R.drawable.ic_next, "Следующий", servicePendingIntent(ACTION_NEXT, 12))
            .addAction(
                if (meta.liked) R.drawable.ic_heart_filled else R.drawable.ic_heart_outline,
                if (meta.liked) "Убрать из любимого" else "Нравится",
                servicePendingIntent(ACTION_TOGGLE_LIKE, 13),
            )
            .setStyle(
                MediaStyle()
                    .setMediaSession(mediaSession.sessionToken)
                    .setShowActionsInCompactView(0, 1, 2),
            )
        return builder.build()
    }

    private fun servicePendingIntent(action: String, code: Int): PendingIntent =
        PendingIntent.getService(
            this,
            code,
            Intent(this, MediaPlaybackService::class.java).setAction(action),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

    private fun ensureChannel() {
        val channel = NotificationChannel(
            CHANNEL_ID,
            getString(R.string.channel_playback_name),
            NotificationManager.IMPORTANCE_LOW,
        ).apply {
            description = getString(R.string.channel_playback_desc)
            setShowBadge(false)
            setSound(null, null)
            lockscreenVisibility = Notification.VISIBILITY_PUBLIC
        }
        notificationManager.createNotificationChannel(channel)
    }

    private suspend fun loadArtworkBitmap(urlStr: String): Bitmap? = withContext(Dispatchers.IO) {
        try {
            val conn = (URL(urlStr).openConnection() as HttpURLConnection).apply {
                connectTimeout = 8_000
                readTimeout = 8_000
                instanceFollowRedirects = true
                val cookie = runCatching { CookieManager.getInstance().getCookie(urlStr) }.getOrNull()
                if (!cookie.isNullOrBlank()) {
                    setRequestProperty("Cookie", cookie)
                }
            }
            try {
                if (conn.responseCode !in 200..299) return@withContext null
                val bytes = conn.inputStream.use { it.readBytes() }
                if (bytes.isEmpty()) return@withContext null
                val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
                var sample = 1
                while (bounds.outWidth / sample > 512 || bounds.outHeight / sample > 512) {
                    sample *= 2
                }
                val opts = BitmapFactory.Options().apply { inSampleSize = sample }
                BitmapFactory.decodeByteArray(bytes, 0, bytes.size, opts)
            } finally {
                conn.disconnect()
            }
        } catch (_: Exception) {
            null
        }
    }

    private fun requestAudioFocus() {
        if (focusRequest == null) {
            val attrs = AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                .build()
            focusRequest = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN)
                .setAudioAttributes(attrs)
                .setOnAudioFocusChangeListener(focusListener)
                .setAcceptsDelayedFocusGain(true)
                .build()
        }
        focusRequest?.let { audioManager.requestAudioFocus(it) }
    }

    private fun abandonAudioFocus() {
        focusRequest?.let { audioManager.abandonAudioFocusRequest(it) }
    }

    private fun acquireWakeLock() {
        val wl = wakeLock ?: return
        if (!wl.isHeld) wl.acquire(6 * 60 * 60 * 1000L)
    }

    private fun releaseWakeLock() {
        val wl = wakeLock ?: return
        if (wl.isHeld) wl.release()
    }

    private fun registerNoisy() {
        if (noisyRegistered) return
        val filter = IntentFilter(AudioManager.ACTION_AUDIO_BECOMING_NOISY)
        ContextCompat.registerReceiver(this, noisyReceiver, filter, ContextCompat.RECEIVER_NOT_EXPORTED)
        noisyRegistered = true
    }

    private fun unregisterNoisy() {
        if (!noisyRegistered) return
        runCatching { unregisterReceiver(noisyReceiver) }
        noisyRegistered = false
    }

    private fun stopPlaybackService() {
        artJob?.cancel()
        releaseWakeLock()
        unregisterNoisy()
        abandonAudioFocus()
        if (isForeground) {
            stopForeground(STOP_FOREGROUND_REMOVE)
            isForeground = false
        }
        notificationManager.cancel(NOTIF_ID)
        stopSelf()
    }

    override fun onDestroy() {
        scope.cancel()
        releaseWakeLock()
        unregisterNoisy()
        abandonAudioFocus()
        mediaSession.isActive = false
        mediaSession.release()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
