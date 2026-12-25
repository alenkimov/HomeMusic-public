import AVFoundation
import Foundation
import MediaPlayer
import UIKit

struct NowPlayingMeta {
    var title: String
    var artist: String
    var album: String
    var coverUrl: String
    var durationMs: Int64
    var liked: Bool
    var hasNext: Bool
}

final class NativeAudioEngine {
    var onDeckEvent: ((Int, String, [String: Any]) -> Void)?
    var onRemoteAction: ((String, String?) -> Void)?
    weak var offlineStore: NativeOfflineStore?

    private var decks: [Int: DeckPlayer] = [:]
    private var syncedCookies: [HTTPCookie] = []
    private var currentMeta: NowPlayingMeta?
    private var playbackState: String = "stopped"
    private var positionMs: Int64 = 0
    private var positionAnchorDate = Date()
    private var playbackSpeed: Float = 1.0
    private let artworkCache = NSCache<NSString, UIImage>()
    private var currentArtworkUrl: String?
    private var currentArtwork: MPMediaItemArtwork?
    private var artworkTask: URLSessionDataTask?
    private var blobSeq: Int = 0

    init() {
        artworkCache.countLimit = 24
        setupAudioNotifications()
        setupRemoteCommands()
    }

    deinit {
        NotificationCenter.default.removeObserver(self)
        artworkTask?.cancel()
        for deck in decks.values {
            deck.teardown()
        }
    }

    func updateCookies(_ cookies: [HTTPCookie]) {
        syncedCookies = cookies
        for cookie in cookies {
            HTTPCookieStorage.shared.setCookie(cookie)
        }
    }

    private func ensureAudioSessionActive() {
        let session = AVAudioSession.sharedInstance()
        do {
            try session.setCategory(.playback, mode: .default, options: [])
            try session.setActive(true, options: [])
            UIApplication.shared.beginReceivingRemoteControlEvents()
        } catch {
            // Keep running even if iOS temporarily denies activation during a call.
        }
    }

    private func deck(for id: Int) -> DeckPlayer {
        if let existing = decks[id] {
            return existing
        }
        let created = DeckPlayer(deckId: id) { [weak self] deckId, event, payload in
            if event == "loadedmetadata" || event == "playing",
               let durSec = payload["duration"] as? Double,
               durSec.isFinite && durSec > 0,
               var meta = self?.currentMeta,
               meta.durationMs <= 0 {
                meta.durationMs = Int64((durSec * 1000.0).rounded())
                self?.currentMeta = meta
                self?.publishNowPlaying()
            }
            self?.onDeckEvent?(deckId, event, payload)
        }
        decks[id] = created
        return created
    }

    // MARK: - Deck Commands

    func deckLoad(deckId: Int, urlString: String) {
        guard let url = URL(string: urlString) else {
            onDeckEvent?(deckId, "error", ["code": 4, "message": "Некорректный URL аудиопотока"])
            return
        }
        ensureAudioSessionActive()
        if url.scheme?.lowercased() == "hmfile" {
            guard let localURL = offlineStore?.existingFileURL(forSchemeURL: url) else {
                onDeckEvent?(deckId, "error", ["code": 4, "message": "Локальный аудиофайл не найден на устройстве"])
                return
            }
            deck(for: deckId).load(url: localURL, cookies: [])
            return
        }
        deck(for: deckId).load(url: url, cookies: syncedCookies)
    }

    func deckPlay(deckId: Int) {
        ensureAudioSessionActive()
        deck(for: deckId).play()
    }

    func deckPause(deckId: Int) {
        deck(for: deckId).pause()
    }

    func deckSeek(deckId: Int, seconds: Double) {
        deck(for: deckId).seek(seconds: seconds)
    }

    func deckSetVolume(deckId: Int, volume: Float, muted: Bool) {
        deck(for: deckId).setVolume(volume: volume, muted: muted)
    }

    func deckSetRate(deckId: Int, rate: Float) {
        deck(for: deckId).setRate(rate)
    }

    func deckClear(deckId: Int) {
        deck(for: deckId).clear()
    }

    // MARK: - Offline OPFS Blob Staging

    func blobBegin(deckId: Int, mime: String) {
        deck(for: deckId).beginBlob(mime: mime)
    }

    func blobChunk(deckId: Int, base64: String) {
        guard let data = Data(base64Encoded: base64) else { return }
        deck(for: deckId).appendBlob(data)
    }

    func blobCommit(deckId: Int) {
        ensureAudioSessionActive()
        blobSeq += 1
        deck(for: deckId).commitBlob(sequence: blobSeq)
    }

    // MARK: - Lock Screen & Dynamic Island (MPNowPlayingInfoCenter)

    func setMetadata(meta: NowPlayingMeta) {
        currentMeta = meta
        MPRemoteCommandCenter.shared().nextTrackCommand.isEnabled = meta.hasNext

        if meta.coverUrl.isEmpty {
            currentArtworkUrl = nil
            currentArtwork = nil
            artworkTask?.cancel()
        } else if meta.coverUrl != currentArtworkUrl {
            currentArtworkUrl = meta.coverUrl
            if let cached = artworkCache.object(forKey: meta.coverUrl as NSString) {
                currentArtwork = MPMediaItemArtwork(boundsSize: cached.size) { _ in cached }
            } else {
                currentArtwork = nil
                fetchArtwork(urlString: meta.coverUrl)
            }
        }
        publishNowPlaying()
    }

    func setPlaybackState(state: String, positionMs: Int64, speed: Float) {
        let elapsedBefore = currentElapsedMs()
        playbackState = state
        if positionMs > 0 || state == "buffering" || state == "stopped" || elapsedBefore == 0 {
            self.positionMs = max(0, positionMs)
        } else {
            self.positionMs = elapsedBefore
        }
        positionAnchorDate = Date()
        playbackSpeed = speed > 0 ? speed : 1.0
        if state == "playing" {
            ensureAudioSessionActive()
        }
        publishNowPlaying()
    }

    private func currentElapsedMs() -> Int64 {
        guard playbackState == "playing" else { return max(0, positionMs) }
        let deltaSec = max(0.0, Date().timeIntervalSince(positionAnchorDate)) * Double(playbackSpeed)
        let raw = positionMs + Int64((deltaSec * 1000.0).rounded())
        if let dur = currentMeta?.durationMs, dur > 0 {
            return min(dur, max(0, raw))
        }
        return max(0, raw)
    }

    func setLiked(_ liked: Bool) {
        guard var meta = currentMeta else { return }
        meta.liked = liked
        currentMeta = meta
    }

    func clearSession() {
        artworkTask?.cancel()
        currentMeta = nil
        currentArtworkUrl = nil
        currentArtwork = nil
        playbackState = "stopped"
        positionMs = 0
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
        MPNowPlayingInfoCenter.default().playbackState = .stopped
    }

    private func publishNowPlaying() {
        guard let meta = currentMeta, playbackState != "stopped" else {
            MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
            MPNowPlayingInfoCenter.default().playbackState = .stopped
            return
        }

        let isPlaying = (playbackState == "playing")
        let elapsedSec = Double(currentElapsedMs()) / 1000.0
        var info: [String: Any] = [
            MPMediaItemPropertyTitle: meta.title,
            MPMediaItemPropertyArtist: meta.artist,
            MPNowPlayingInfoPropertyElapsedPlaybackTime: elapsedSec,
            MPNowPlayingInfoPropertyPlaybackRate: isPlaying ? Double(playbackSpeed) : 0.0,
            MPNowPlayingInfoPropertyDefaultPlaybackRate: 1.0,
            MPNowPlayingInfoPropertyMediaType: MPNowPlayingInfoMediaType.audio.rawValue,
        ]
        if !meta.album.isEmpty {
            info[MPMediaItemPropertyAlbumTitle] = meta.album
        }
        if meta.durationMs > 0 {
            info[MPMediaItemPropertyPlaybackDuration] = Double(meta.durationMs) / 1000.0
        }
        if let art = currentArtwork {
            info[MPMediaItemPropertyArtwork] = art
        }

        let center = MPNowPlayingInfoCenter.default()
        center.nowPlayingInfo = info
        switch playbackState {
        case "playing", "buffering":
            center.playbackState = .playing
        case "paused":
            center.playbackState = .paused
        default:
            center.playbackState = .stopped
        }
    }

    private func fetchArtwork(urlString: String) {
        artworkTask?.cancel()
        if let localCover = offlineStore?.existingCoverURL(forUrlString: urlString),
           let localImg = UIImage(contentsOfFile: localCover.path) {
            artworkCache.setObject(localImg, forKey: urlString as NSString)
            currentArtwork = MPMediaItemArtwork(boundsSize: localImg.size) { _ in localImg }
            publishNowPlaying()
            return
        }
        guard let url = URL(string: urlString) else { return }
        var req = URLRequest(url: url, cachePolicy: .returnCacheDataElseLoad, timeoutInterval: 10)
        if !syncedCookies.isEmpty {
            let headers = HTTPCookie.requestHeaderFields(with: syncedCookies)
            for (k, v) in headers {
                req.setValue(v, forHTTPHeaderField: k)
            }
        }
        let task = URLSession.shared.dataTask(with: req) { [weak self] data, resp, _ in
            guard let self = self,
                  let http = resp as? HTTPURLResponse,
                  (200...299).contains(http.statusCode),
                  let data = data,
                  let img = UIImage(data: data) else { return }
            DispatchQueue.main.async {
                self.artworkCache.setObject(img, forKey: urlString as NSString)
                guard self.currentArtworkUrl == urlString else { return }
                self.currentArtwork = MPMediaItemArtwork(boundsSize: img.size) { _ in img }
                self.publishNowPlaying()
            }
        }
        artworkTask = task
        task.resume()
    }

    // MARK: - Remote Commands & System Audio Interruptions

    private func setupRemoteCommands() {
        let rc = MPRemoteCommandCenter.shared()
        rc.skipForwardCommand.isEnabled = false
        rc.skipBackwardCommand.isEnabled = false

        rc.playCommand.isEnabled = true
        rc.playCommand.addTarget { [weak self] _ in
            self?.onRemoteAction?("play", nil)
            return .success
        }

        rc.pauseCommand.isEnabled = true
        rc.pauseCommand.addTarget { [weak self] _ in
            self?.onRemoteAction?("pause", nil)
            return .success
        }

        rc.togglePlayPauseCommand.isEnabled = true
        rc.togglePlayPauseCommand.addTarget { [weak self] _ in
            guard let self = self else { return .commandFailed }
            let nextAction = (self.playbackState == "playing") ? "pause" : "play"
            self.onRemoteAction?(nextAction, nil)
            return .success
        }

        rc.nextTrackCommand.isEnabled = true
        rc.nextTrackCommand.addTarget { [weak self] _ in
            self?.onRemoteAction?("next", nil)
            return .success
        }

        rc.previousTrackCommand.isEnabled = true
        rc.previousTrackCommand.addTarget { [weak self] _ in
            self?.onRemoteAction?("prev", nil)
            return .success
        }

        rc.changePlaybackPositionCommand.isEnabled = true
        rc.changePlaybackPositionCommand.addTarget { [weak self] event in
            guard let self = self,
                  let posEvent = event as? MPChangePlaybackPositionCommandEvent else {
                return .commandFailed
            }
            let ms = Int64(max(0, (posEvent.positionTime * 1000.0).rounded()))
            self.positionMs = ms
            self.positionAnchorDate = Date()
            self.publishNowPlaying()
            self.onRemoteAction?("seekto", String(ms))
            return .success
        }
    }

    private func setupAudioNotifications() {
        let nc = NotificationCenter.default
        nc.addObserver(
            self,
            selector: #selector(handleInterruption(_:)),
            name: AVAudioSession.interruptionNotification,
            object: AVAudioSession.sharedInstance()
        )
        nc.addObserver(
            self,
            selector: #selector(handleRouteChange(_:)),
            name: AVAudioSession.routeChangeNotification,
            object: AVAudioSession.sharedInstance()
        )
    }

    @objc private func handleInterruption(_ note: Notification) {
        guard let info = note.userInfo,
              let rawType = info[AVAudioSessionInterruptionTypeKey] as? UInt,
              let type = AVAudioSession.InterruptionType(rawValue: rawType) else { return }
        switch type {
        case .began:
            if playbackState == "playing" {
                onRemoteAction?("pause", nil)
            }
        case .ended:
            let rawOpts = (info[AVAudioSessionInterruptionOptionKey] as? UInt) ?? 0
            let opts = AVAudioSession.InterruptionOptions(rawValue: rawOpts)
            if opts.contains(.shouldResume) {
                ensureAudioSessionActive()
                onRemoteAction?("play", nil)
            }
        @unknown default:
            break
        }
    }

    @objc private func handleRouteChange(_ note: Notification) {
        guard let info = note.userInfo,
              let rawReason = info[AVAudioSessionRouteChangeReasonKey] as? UInt,
              let reason = AVAudioSession.RouteChangeReason(rawValue: rawReason) else { return }
        if reason == .oldDeviceUnavailable && playbackState == "playing" {
            onRemoteAction?("pause", nil)
        }
    }
}

// MARK: - Individual AVPlayer Deck

private final class DeckPlayer {
    private let deckId: Int
    private let emit: (Int, String, [String: Any]) -> Void
    private let player = AVPlayer()

    private var timeObserver: Any?
    private var itemStatusObs: NSKeyValueObservation?
    private var timeCtrlObs: NSKeyValueObservation?
    private var endToken: NSObjectProtocol?
    private var failToken: NSObjectProtocol?

    private var desiredVolume: Float = 1.0
    private var isMuted: Bool = false
    private var desiredRate: Float = 1.0
    private var wantsPlay: Bool = false
    private var metadataEmitted: Bool = false

    private var activeTempFile: URL?
    private var stagingFile: URL?
    private var stagingHandle: FileHandle?
    private var stagingMime: String = ""

    init(deckId: Int, emit: @escaping (Int, String, [String: Any]) -> Void) {
        self.deckId = deckId
        self.emit = emit
        player.automaticallyWaitsToMinimizeStalling = true
        player.actionAtItemEnd = .pause

        timeObserver = player.addPeriodicTimeObserver(
            forInterval: CMTime(seconds: 0.2, preferredTimescale: 600),
            queue: .main
        ) { [weak self] _ in
            guard let self = self else { return }
            if self.player.timeControlStatus == .playing {
                self.emit(self.deckId, "timeupdate", self.positionPayload())
            }
        }

        timeCtrlObs = player.observe(\.timeControlStatus, options: [.new]) { [weak self] p, _ in
            DispatchQueue.main.async {
                guard let self = self else { return }
                switch p.timeControlStatus {
                case .playing:
                    self.emit(self.deckId, "playing", self.positionPayload())
                case .waitingToPlayAtSpecifiedRate:
                    if self.wantsPlay {
                        self.emit(self.deckId, "waiting", self.positionPayload())
                    }
                case .paused:
                    if !self.wantsPlay && p.currentItem != nil {
                        self.emit(self.deckId, "pause", self.positionPayload())
                    }
                @unknown default:
                    break
                }
            }
        }
    }

    func teardown() {
        clearItemObservers()
        if let obs = timeObserver {
            player.removeTimeObserver(obs)
            timeObserver = nil
        }
        timeCtrlObs?.invalidate()
        timeCtrlObs = nil
        player.pause()
        player.replaceCurrentItem(with: nil)
        cleanupStaging()
        removeTempFile()
    }

    private func clearItemObservers() {
        itemStatusObs?.invalidate()
        itemStatusObs = nil
        if let tok = endToken {
            NotificationCenter.default.removeObserver(tok)
            endToken = nil
        }
        if let tok = failToken {
            NotificationCenter.default.removeObserver(tok)
            failToken = nil
        }
    }

    private func removeTempFile() {
        if let url = activeTempFile {
            try? FileManager.default.removeItem(at: url)
            activeTempFile = nil
        }
    }

    private func cleanupStaging() {
        try? stagingHandle?.close()
        stagingHandle = nil
        if let url = stagingFile {
            try? FileManager.default.removeItem(at: url)
            stagingFile = nil
        }
    }

    private func currentSeconds() -> Double {
        let s = player.currentTime().seconds
        return (s.isFinite && s >= 0) ? s : 0
    }

    private func durationSeconds() -> Double {
        guard let d = player.currentItem?.duration.seconds, d.isFinite, d > 0 else { return 0 }
        return d
    }

    private func positionPayload() -> [String: Any] {
        ["currentTime": currentSeconds(), "duration": durationSeconds()]
    }

    private func applyGain() {
        player.volume = isMuted ? 0.0 : max(0.0, min(1.0, desiredVolume))
    }

    func load(url: URL, cookies: [HTTPCookie], ownedTempFile: URL? = nil) {
        clearItemObservers()
        player.pause()
        metadataEmitted = false
        if ownedTempFile != activeTempFile {
            removeTempFile()
            activeTempFile = ownedTempFile
        }

        let asset: AVURLAsset
        if url.isFileURL || cookies.isEmpty {
            asset = AVURLAsset(url: url)
        } else {
            asset = AVURLAsset(url: url, options: [AVURLAssetHTTPCookiesKey: cookies])
        }

        let item = AVPlayerItem(asset: asset)
        applyGain()

        itemStatusObs = item.observe(\.status, options: [.initial, .new]) { [weak self] observed, _ in
            DispatchQueue.main.async {
                guard let self = self, self.player.currentItem === observed else { return }
                switch observed.status {
                case .readyToPlay:
                    if !self.metadataEmitted {
                        self.metadataEmitted = true
                        let payload = self.positionPayload()
                        self.emit(self.deckId, "loadedmetadata", payload)
                        self.emit(self.deckId, "canplay", payload)
                    }
                    if self.wantsPlay && self.player.timeControlStatus != .playing {
                        self.player.playImmediately(atRate: self.desiredRate)
                    }
                case .failed:
                    self.wantsPlay = false
                    let msg = observed.error?.localizedDescription ?? "Не удалось воспроизвести аудиофайл"
                    self.emit(self.deckId, "error", ["code": 3, "message": msg])
                default:
                    break
                }
            }
        }

        endToken = NotificationCenter.default.addObserver(
            forName: .AVPlayerItemDidPlayToEndTime,
            object: item,
            queue: .main
        ) { [weak self] _ in
            guard let self = self else { return }
            self.wantsPlay = false
            self.emit(self.deckId, "ended", self.positionPayload())
        }

        failToken = NotificationCenter.default.addObserver(
            forName: .AVPlayerItemFailedToPlayToEndTime,
            object: item,
            queue: .main
        ) { [weak self] note in
            guard let self = self else { return }
            self.wantsPlay = false
            let err = note.userInfo?[AVPlayerItemFailedToPlayToEndTimeErrorKey] as? Error
            self.emit(self.deckId, "error", ["code": 2, "message": err?.localizedDescription ?? "Обрыв потока"])
        }

        player.replaceCurrentItem(with: item)
        if wantsPlay {
            player.playImmediately(atRate: desiredRate)
        }
    }

    func play() {
        wantsPlay = true
        applyGain()
        guard let item = player.currentItem else { return }
        if item.status == .failed {
            wantsPlay = false
            emit(deckId, "error", ["code": 4, "message": item.error?.localizedDescription ?? "Ошибка файла"])
            return
        }
        player.playImmediately(atRate: desiredRate)
    }

    func pause() {
        let wasWanted = wantsPlay || player.timeControlStatus != .paused
        wantsPlay = false
        player.pause()
        if wasWanted {
            emit(deckId, "pause", positionPayload())
        }
    }

    func seek(seconds: Double) {
        guard player.currentItem != nil else { return }
        let target = max(0.0, seconds)
        emit(deckId, "seeking", ["currentTime": target, "duration": durationSeconds()])
        let cm = CMTime(seconds: target, preferredTimescale: 600)
        player.seek(to: cm, toleranceBefore: .zero, toleranceAfter: .zero) { [weak self] _ in
            DispatchQueue.main.async {
                guard let self = self else { return }
                if self.wantsPlay && self.player.timeControlStatus != .playing {
                    self.player.playImmediately(atRate: self.desiredRate)
                }
                self.emit(self.deckId, "seeked", self.positionPayload())
                self.emit(self.deckId, "timeupdate", self.positionPayload())
            }
        }
    }

    func setVolume(volume: Float, muted: Bool) {
        desiredVolume = max(0.0, min(1.0, volume))
        isMuted = muted
        applyGain()
    }

    func setRate(_ rate: Float) {
        desiredRate = (rate.isFinite && rate > 0) ? rate : 1.0
        if wantsPlay && player.timeControlStatus == .playing {
            player.rate = desiredRate
        }
    }

    func clear() {
        wantsPlay = false
        metadataEmitted = false
        clearItemObservers()
        player.pause()
        player.replaceCurrentItem(with: nil)
        cleanupStaging()
        removeTempFile()
    }

    // MARK: - Offline Blob File Assembly

    func beginBlob(mime: String) {
        cleanupStaging()
        stagingMime = mime.lowercased()
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("hm_stage_\(deckId)_\(UUID().uuidString).part")
        FileManager.default.createFile(atPath: url.path, contents: nil)
        stagingFile = url
        stagingHandle = try? FileHandle(forWritingTo: url)
    }

    func appendBlob(_ data: Data) {
        try? stagingHandle?.write(contentsOf: data)
    }

    func commitBlob(sequence: Int) {
        try? stagingHandle?.close()
        stagingHandle = nil
        guard let staged = stagingFile else {
            emit(deckId, "error", ["code": 4, "message": "Локальный аудиофайл не передан"])
            return
        }
        stagingFile = nil

        let ext = Self.detectAudioExtension(at: staged, fallbackMime: stagingMime)
        let finalURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("hm_deck_\(deckId)_\(sequence).\(ext)")
        try? FileManager.default.removeItem(at: finalURL)
        do {
            try FileManager.default.moveItem(at: staged, to: finalURL)
            load(url: finalURL, cookies: [], ownedTempFile: finalURL)
        } catch {
            try? FileManager.default.removeItem(at: staged)
            emit(deckId, "error", ["code": 4, "message": "Не удалось открыть локальный кэш трека"])
        }
    }

    private static func detectAudioExtension(at url: URL, fallbackMime: String) -> String {
        if let fh = try? FileHandle(forReadingFrom: url),
           let head = try? fh.read(upToCount: 12) {
            try? fh.close()
            let bytes = [UInt8](head)
            if bytes.count >= 4 {
                if bytes[0] == 0x66 && bytes[1] == 0x4C && bytes[2] == 0x61 && bytes[3] == 0x43 {
                    return "flac" // "fLaC"
                }
                if bytes[0] == 0x49 && bytes[1] == 0x44 && bytes[2] == 0x33 {
                    return "mp3" // "ID3"
                }
                if bytes[0] == 0xFF && (bytes[1] & 0xE0) == 0xE0 {
                    return (bytes[1] & 0x06) == 0x00 ? "aac" : "mp3"
                }
                if bytes[0] == 0x52 && bytes[1] == 0x49 && bytes[2] == 0x46 && bytes[3] == 0x46 {
                    return "wav" // "RIFF"
                }
                if bytes[0] == 0x63 && bytes[1] == 0x61 && bytes[2] == 0x66 && bytes[3] == 0x66 {
                    return "caf" // "caff"
                }
                if bytes[0] == 0x4F && bytes[1] == 0x67 && bytes[2] == 0x67 && bytes[3] == 0x53 {
                    return "ogg" // "OggS"
                }
            }
            if bytes.count >= 8 && bytes[4] == 0x66 && bytes[5] == 0x74 && bytes[6] == 0x79 && bytes[7] == 0x70 {
                return "m4a" // "...ftyp" (MP4 / M4A / Opus-in-MP4 / AAC)
            }
        }
        if fallbackMime.contains("flac") { return "flac" }
        if fallbackMime.contains("mp4") || fallbackMime.contains("m4a") { return "m4a" }
        if fallbackMime.contains("aac") { return "aac" }
        if fallbackMime.contains("wav") { return "wav" }
        return "mp3"
    }
}
