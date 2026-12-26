import CryptoKit
import Foundation
import UIKit
import WebKit

enum OfflineStoreError: Error {
    case invalidFolder
    case invalidURL
    case quotaExceeded
    case cancelled
    case httpStatus(Int)
    case emptyFile
    case tooLarge
    case io(String)

    var jsName: String {
        switch self {
        case .quotaExceeded:
            return "QuotaExceededError"
        case .cancelled:
            return "AbortError"
        default:
            return "Error"
        }
    }

    var jsMessage: String {
        switch self {
        case .invalidFolder:
            return "Недопустимая папка хранилища"
        case .invalidURL:
            return "Некорректный адрес файла"
        case .quotaExceeded:
            return "На устройстве закончилось свободное место"
        case .cancelled:
            return "Загрузка отменена"
        case .httpStatus(let code):
            return "сервер ответил \(code)"
        case .emptyFile:
            return "пустой файл"
        case .tooLarge:
            return "файл превышает допустимый размер"
        case .io(let msg):
            return msg
        }
    }
}

struct OfflineDownloadOutcome {
    let size: Int64
    let contentType: String
    let audioRef: String?
}

final class NativeOfflineStore {
    private static let validFolders: Set<String> = ["audio", "heard", "wave", "covers"]

    private struct Entry {
        let fileName: String
        let size: Int64
    }

    private struct StagingUpload {
        let folder: String
        let key: String
        let mime: String
        let tempURL: URL
        let handle: FileHandle
    }

    private let rootURL: URL
    private let stagingDirURL: URL
    private let queue = DispatchQueue(label: "ru.homemusic.offlinestore", qos: .userInitiated)
    private var indexLoaded = false
    private var entries: [String: Entry] = [:]
    private var totalBytes: Int64 = 0
    private var stagingUploads: [String: StagingUpload] = [:]

    private let dlLock = NSLock()
    private var inFlightTasks: [String: URLSessionDownloadTask] = [:]
    private var bgTask: UIBackgroundTaskIdentifier = .invalid
    private lazy var downloadSession: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 60
        cfg.timeoutIntervalForResource = 300
        cfg.httpShouldSetCookies = true
        return URLSession(configuration: cfg)
    }()

    init() {
        let fm = FileManager.default
        let appSupport = fm.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? fm.temporaryDirectory
        var root = appSupport.appendingPathComponent("HomeMusicOffline", isDirectory: true)
        try? fm.createDirectory(at: root, withIntermediateDirectories: true)
        var rv = URLResourceValues()
        rv.isExcludedFromBackup = true
        try? root.setResourceValues(rv)
        self.rootURL = root

        let stage = root.appendingPathComponent("_staging", isDirectory: true)
        try? fm.removeItem(at: stage)
        try? fm.createDirectory(at: stage, withIntermediateDirectories: true)
        self.stagingDirURL = stage

        queue.async { [weak self] in
            self?.ensureIndexLoadedLocked()
        }
    }

    // MARK: - Storage Estimate & File Lookup

    func estimateStorage(completion: @escaping (Int64, Int64) -> Void) {
        queue.async { [weak self] in
            guard let self = self else {
                completion(0, 0)
                return
            }
            self.ensureIndexLoadedLocked()
            let used = max(0, self.totalBytes)
            let free = Self.queryAvailableDiskBytes(at: self.rootURL)
            completion(used, used + free)
        }
    }

    func stat(folder: String, key: String, completion: @escaping (Int64?) -> Void) {
        guard Self.validFolders.contains(folder) else {
            completion(nil)
            return
        }
        let sha = Self.sha256Hex(key)
        queue.async { [weak self] in
            guard let self = self else {
                completion(nil)
                return
            }
            self.ensureIndexLoadedLocked()
            let idxKey = "\(folder):\(sha)"
            guard let entry = self.entries[idxKey] else {
                completion(nil)
                return
            }
            let fileURL = self.bucketDir(folder: folder, sha: sha).appendingPathComponent(entry.fileName)
            if FileManager.default.fileExists(atPath: fileURL.path) {
                if entry.fileName.hasSuffix(".m4a") && Self.isOpusInMp4(at: fileURL) {
                    try? FileManager.default.removeItem(at: fileURL)
                    self.entries.removeValue(forKey: idxKey)
                    self.totalBytes = max(0, self.totalBytes - entry.size)
                    completion(nil)
                    return
                }
                completion(entry.size)
            } else {
                self.entries.removeValue(forKey: idxKey)
                self.totalBytes = max(0, self.totalBytes - entry.size)
                completion(nil)
            }
        }
    }

    func existingFileURL(forSchemeURL url: URL) -> URL? {
        guard url.scheme?.lowercased() == "hmfile",
              let comps = URLComponents(url: url, resolvingAgainstBaseURL: false),
              let items = comps.queryItems,
              let folder = items.first(where: { $0.name == "f" })?.value,
              let key = items.first(where: { $0.name == "k" })?.value,
              Self.validFolders.contains(folder) else {
            return nil
        }
        let sha = Self.sha256Hex(key)
        return existingFileURL(folder: folder, sha: sha)
    }

    func existingCoverURL(forUrlString rawUrl: String) -> URL? {
        guard let url = URL(string: rawUrl) else { return nil }
        if url.scheme?.lowercased() == "hmfile" {
            return existingFileURL(forSchemeURL: url)
        }
        var rel = url.path
        if let q = url.query, !q.isEmpty {
            rel += "?\(q)"
        }
        for candidate in [rawUrl, rel] where !candidate.isEmpty {
            if let hit = existingFileURL(folder: "covers", sha: Self.sha256Hex(candidate)) {
                return hit
            }
        }
        return nil
    }

    private static func isOpusInMp4(at url: URL) -> Bool {
        guard let fh = try? FileHandle(forReadingFrom: url),
              let head = try? fh.read(upToCount: 8192) else { return false }
        try? fh.close()
        let opusTag = Data([0x4F, 0x70, 0x75, 0x73]) // "Opus" AudioSampleEntry
        let dOpsTag = Data([0x64, 0x4F, 0x70, 0x73]) // "dOps" OpusSpecificBox
        guard let opusRange = head.range(of: opusTag) else { return false }
        let searchEnd = min(head.count, opusRange.upperBound + 96)
        return head.range(of: dOpsTag, options: [], in: opusRange.upperBound..<searchEnd) != nil
    }

    private func existingFileURL(folder: String, sha: String) -> URL? {
        queue.sync {
            ensureIndexLoadedLocked()
            let idxKey = "\(folder):\(sha)"
            guard let entry = entries[idxKey] else { return nil }
            let target = bucketDir(folder: folder, sha: sha).appendingPathComponent(entry.fileName)
            guard FileManager.default.fileExists(atPath: target.path) else {
                entries.removeValue(forKey: idxKey)
                totalBytes = max(0, totalBytes - entry.size)
                return nil
            }
            return target
        }
    }

    // MARK: - Chunked Blob Write (writeFile)

    func writeBegin(uploadId: String, folder: String, key: String, mime: String) throws {
        guard Self.validFolders.contains(folder) else { throw OfflineStoreError.invalidFolder }
        try queue.sync {
            cleanupStagingLocked(uploadId: uploadId)
            try? FileManager.default.createDirectory(at: stagingDirURL, withIntermediateDirectories: true)
            let tmp = stagingDirURL.appendingPathComponent("up_\(UUID().uuidString).part")
            FileManager.default.createFile(atPath: tmp.path, contents: nil)
            guard let handle = try? FileHandle(forWritingTo: tmp) else {
                throw OfflineStoreError.io("Не удалось создать временный файл")
            }
            stagingUploads[uploadId] = StagingUpload(folder: folder, key: key, mime: mime, tempURL: tmp, handle: handle)
        }
    }

    func writeChunk(uploadId: String, data: Data) throws {
        try queue.sync {
            guard let up = stagingUploads[uploadId] else {
                throw OfflineStoreError.io("Поток записи не открыт")
            }
            do {
                try up.handle.write(contentsOf: data)
            } catch {
                cleanupStagingLocked(uploadId: uploadId)
                throw Self.translateIOError(error)
            }
        }
    }

    func writeCommit(uploadId: String, completion: @escaping (Result<Int64, OfflineStoreError>) -> Void) {
        queue.async { [weak self] in
            guard let self = self else { return }
            guard let up = self.stagingUploads.removeValue(forKey: uploadId) else {
                completion(.failure(.io("Поток записи не найден")))
                return
            }
            try? up.handle.close()
            do {
                let size = try self.commitTempFileLocked(tempURL: up.tempURL, folder: up.folder, key: up.key, fallbackMime: up.mime)
                completion(.success(size))
            } catch let err as OfflineStoreError {
                try? FileManager.default.removeItem(at: up.tempURL)
                completion(.failure(err))
            } catch {
                try? FileManager.default.removeItem(at: up.tempURL)
                completion(.failure(Self.translateIOError(error)))
            }
        }
    }

    // MARK: - Direct Native Network -> Disk Download (0 MB JS RAM)

    func downloadFile(
        downloadId: String,
        folder: String,
        key: String,
        urlString: String,
        headers: [String: String],
        maxBytes: Int64,
        cookies: [HTTPCookie],
        completion: @escaping (Result<OfflineDownloadOutcome, OfflineStoreError>) -> Void
    ) {
        guard Self.validFolders.contains(folder) else {
            completion(.failure(.invalidFolder))
            return
        }
        guard let url = URL(string: urlString) else {
            completion(.failure(.invalidURL))
            return
        }

        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 90)
        if !cookies.isEmpty {
            let cookieHeaders = HTTPCookie.requestHeaderFields(with: cookies)
            for (k, v) in cookieHeaders {
                req.setValue(v, forHTTPHeaderField: k)
            }
        }
        for (k, v) in headers {
            req.setValue(v, forHTTPHeaderField: k)
        }

        let task = downloadSession.downloadTask(with: req) { [weak self] tempLoc, resp, err in
            guard let self = self else { return }
            self.unregisterDownloadTask(downloadId)

            if let nsErr = err as NSError? {
                if nsErr.domain == NSURLErrorDomain && nsErr.code == NSURLErrorCancelled {
                    completion(.failure(.cancelled))
                    return
                }
                completion(.failure(Self.translateIOError(nsErr)))
                return
            }

            guard let http = resp as? HTTPURLResponse else {
                completion(.failure(.io("Нет ответа от сервера")))
                return
            }
            guard (200...299).contains(http.statusCode) else {
                completion(.failure(.httpStatus(http.statusCode)))
                return
            }
            guard let tempLoc = tempLoc else {
                completion(.failure(.emptyFile))
                return
            }

            let contentType = http.value(forHTTPHeaderField: "Content-Type") ?? "audio/mpeg"
            let audioRef = http.value(forHTTPHeaderField: "x-homemusic-audio-ref")

            // Move URLSession's ephemeral download file into staging synchronously before URLSession deletes it on return.
            let stagedURL = self.stagingDirURL.appendingPathComponent("dl_\(UUID().uuidString).part")
            do {
                try? FileManager.default.createDirectory(at: self.stagingDirURL, withIntermediateDirectories: true)
                try FileManager.default.moveItem(at: tempLoc, to: stagedURL)
            } catch {
                completion(.failure(Self.translateIOError(error)))
                return
            }

            self.queue.async {
                do {
                    let attrs = try FileManager.default.attributesOfItem(atPath: stagedURL.path)
                    let fileSize = (attrs[.size] as? NSNumber)?.int64Value ?? 0
                    if fileSize <= 0 {
                        try? FileManager.default.removeItem(at: stagedURL)
                        completion(.failure(.emptyFile))
                        return
                    }
                    if maxBytes > 0 && fileSize > maxBytes {
                        try? FileManager.default.removeItem(at: stagedURL)
                        completion(.failure(.tooLarge))
                        return
                    }
                    let committedSize = try self.commitTempFileLocked(
                        tempURL: stagedURL,
                        folder: folder,
                        key: key,
                        fallbackMime: contentType
                    )
                    completion(.success(OfflineDownloadOutcome(
                        size: committedSize,
                        contentType: contentType,
                        audioRef: audioRef
                    )))
                } catch let storeErr as OfflineStoreError {
                    try? FileManager.default.removeItem(at: stagedURL)
                    completion(.failure(storeErr))
                } catch {
                    try? FileManager.default.removeItem(at: stagedURL)
                    completion(.failure(Self.translateIOError(error)))
                }
            }
        }

        registerDownloadTask(downloadId, task: task)
        task.resume()
    }

    func cancelDownload(downloadId: String) {
        dlLock.lock()
        let task = inFlightTasks.removeValue(forKey: downloadId)
        let empty = inFlightTasks.isEmpty
        dlLock.unlock()
        task?.cancel()
        if empty {
            endBackgroundDownloadAssertion()
        }
    }

    // MARK: - Deletion

    func removeFile(folder: String, key: String, completion: @escaping () -> Void) {
        guard Self.validFolders.contains(folder) else {
            completion()
            return
        }
        let sha = Self.sha256Hex(key)
        queue.async { [weak self] in
            guard let self = self else {
                completion()
                return
            }
            self.ensureIndexLoadedLocked()
            let idxKey = "\(folder):\(sha)"
            if let old = self.entries.removeValue(forKey: idxKey) {
                let url = self.bucketDir(folder: folder, sha: sha).appendingPathComponent(old.fileName)
                try? FileManager.default.removeItem(at: url)
                self.totalBytes = max(0, self.totalBytes - old.size)
            }
            completion()
        }
    }

    func removeFolder(folder: String, completion: @escaping () -> Void) {
        guard Self.validFolders.contains(folder) else {
            completion()
            return
        }
        queue.async { [weak self] in
            guard let self = self else {
                completion()
                return
            }
            self.ensureIndexLoadedLocked()
            let folderURL = self.rootURL.appendingPathComponent(folder, isDirectory: true)
            try? FileManager.default.removeItem(at: folderURL)
            let prefix = "\(folder):"
            for (k, v) in self.entries where k.hasPrefix(prefix) {
                self.entries.removeValue(forKey: k)
                self.totalBytes = max(0, self.totalBytes - v.size)
            }
            completion()
        }
    }

    // MARK: - Internal Index & Atomic Commit

    private func ensureIndexLoadedLocked() {
        guard !indexLoaded else { return }
        indexLoaded = true
        entries.removeAll()
        totalBytes = 0

        let fm = FileManager.default
        for folder in Self.validFolders {
            let folderURL = rootURL.appendingPathComponent(folder, isDirectory: true)
            guard let enumerator = fm.enumerator(
                at: folderURL,
                includingPropertiesForKeys: [.isRegularFileKey, .fileSizeKey],
                options: [.skipsHiddenFiles]
            ) else { continue }
            for case let fileURL as URL in enumerator {
                guard let vals = try? fileURL.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey]),
                      vals.isRegularFile == true else { continue }
                let name = fileURL.lastPathComponent
                let sha = (name as NSString).deletingPathExtension
                guard sha.count == 64 else { continue }
                let size = Int64(vals.fileSize ?? 0)
                entries["\(folder):\(sha)"] = Entry(fileName: name, size: size)
                totalBytes += size
            }
        }
    }

    private func bucketDir(folder: String, sha: String) -> URL {
        let bucket = String(sha.prefix(2))
        return rootURL
            .appendingPathComponent(folder, isDirectory: true)
            .appendingPathComponent(bucket, isDirectory: true)
    }

    private func cleanupStagingLocked(uploadId: String) {
        if let old = stagingUploads.removeValue(forKey: uploadId) {
            try? old.handle.close()
            try? FileManager.default.removeItem(at: old.tempURL)
        }
    }

    private func commitTempFileLocked(tempURL: URL, folder: String, key: String, fallbackMime: String) throws -> Int64 {
        ensureIndexLoadedLocked()
        let fm = FileManager.default
        let attrs = try fm.attributesOfItem(atPath: tempURL.path)
        let size = (attrs[.size] as? NSNumber)?.int64Value ?? 0
        if size <= 0 {
            throw OfflineStoreError.emptyFile
        }

        let sha = Self.sha256Hex(key)
        let ext = Self.detectExtension(at: tempURL, fallbackMime: fallbackMime)
        let fileName = "\(sha).\(ext)"
        let bucket = bucketDir(folder: folder, sha: sha)
        try fm.createDirectory(at: bucket, withIntermediateDirectories: true)

        let idxKey = "\(folder):\(sha)"
        if let prev = entries[idxKey] {
            let prevURL = bucket.appendingPathComponent(prev.fileName)
            try? fm.removeItem(at: prevURL)
            totalBytes = max(0, totalBytes - prev.size)
            entries.removeValue(forKey: idxKey)
        }

        let finalURL = bucket.appendingPathComponent(fileName)
        try? fm.removeItem(at: finalURL)
        do {
            try fm.moveItem(at: tempURL, to: finalURL)
        } catch {
            throw Self.translateIOError(error)
        }

        entries[idxKey] = Entry(fileName: fileName, size: size)
        totalBytes += size
        return size
    }

    private func registerDownloadTask(_ id: String, task: URLSessionDownloadTask) {
        dlLock.lock()
        let wasEmpty = inFlightTasks.isEmpty
        inFlightTasks[id] = task
        dlLock.unlock()
        if wasEmpty {
            DispatchQueue.main.async { [weak self] in
                guard let self = self, self.bgTask == .invalid else { return }
                self.bgTask = UIApplication.shared.beginBackgroundTask(withName: "HomeMusicOfflineDownload") { [weak self] in
                    self?.endBackgroundDownloadAssertion()
                }
            }
        }
    }

    private func unregisterDownloadTask(_ id: String) {
        dlLock.lock()
        inFlightTasks.removeValue(forKey: id)
        let empty = inFlightTasks.isEmpty
        dlLock.unlock()
        if empty {
            endBackgroundDownloadAssertion()
        }
    }

    private func endBackgroundDownloadAssertion() {
        DispatchQueue.main.async { [weak self] in
            guard let self = self, self.bgTask != .invalid else { return }
            let task = self.bgTask
            self.bgTask = .invalid
            UIApplication.shared.endBackgroundTask(task)
        }
    }

    private static func queryAvailableDiskBytes(at url: URL) -> Int64 {
        if let vals = try? url.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey]),
           let important = vals.volumeAvailableCapacityForImportantUsage,
           important > 0 {
            return important
        }
        if let vals = try? url.resourceValues(forKeys: [.volumeAvailableCapacityKey]),
           let regular = vals.volumeAvailableCapacity,
           regular > 0 {
            return Int64(regular)
        }
        return 0
    }

    private static func translateIOError(_ error: Error) -> OfflineStoreError {
        let nsErr = error as NSError
        if nsErr.domain == NSCocoaErrorDomain && nsErr.code == NSFileWriteOutOfSpaceError {
            return .quotaExceeded
        }
        if nsErr.domain == NSPOSIXErrorDomain && nsErr.code == Int(ENOSPC) {
            return .quotaExceeded
        }
        if let underlying = nsErr.userInfo[NSUnderlyingErrorKey] as? NSError,
           underlying.domain == NSPOSIXErrorDomain && underlying.code == Int(ENOSPC) {
            return .quotaExceeded
        }
        return .io(error.localizedDescription)
    }

    private static func sha256Hex(_ input: String) -> String {
        let digest = SHA256.hash(data: Data(input.utf8))
        return digest.map { String(format: "%02x", $0) }.joined()
    }

    static func mimeType(forExtension ext: String) -> String {
        switch ext.lowercased() {
        case "flac": return "audio/flac"
        case "m4a": return "audio/mp4"
        case "mp3": return "audio/mpeg"
        case "aac": return "audio/aac"
        case "wav": return "audio/wav"
        case "caf": return "audio/x-caf"
        case "ogg": return "audio/ogg"
        case "jpg", "jpeg": return "image/jpeg"
        case "png": return "image/png"
        case "webp": return "image/webp"
        case "gif": return "image/gif"
        case "svg": return "image/svg+xml"
        default: return "application/octet-stream"
        }
    }

    private static func detectExtension(at url: URL, fallbackMime: String) -> String {
        if let fh = try? FileHandle(forReadingFrom: url),
           let head = try? fh.read(upToCount: 16) {
            try? fh.close()
            let b = [UInt8](head)
            if b.count >= 4 {
                if b[0] == 0xFF && b[1] == 0xD8 && b[2] == 0xFF { return "jpg" }
                if b[0] == 0x89 && b[1] == 0x50 && b[2] == 0x4E && b[3] == 0x47 { return "png" }
                if b[0] == 0x47 && b[1] == 0x49 && b[2] == 0x46 && b[3] == 0x38 { return "gif" }
                if b[0] == 0x66 && b[1] == 0x4C && b[2] == 0x61 && b[3] == 0x43 { return "flac" }
                if b[0] == 0x49 && b[1] == 0x44 && b[2] == 0x33 { return "mp3" }
                if b[0] == 0xFF && (b[1] & 0xE0) == 0xE0 {
                    return (b[1] & 0x06) == 0x00 ? "aac" : "mp3"
                }
                if b[0] == 0x52 && b[1] == 0x49 && b[2] == 0x46 && b[3] == 0x46 {
                    if b.count >= 12 && b[8] == 0x57 && b[9] == 0x45 && b[10] == 0x42 && b[11] == 0x50 {
                        return "webp"
                    }
                    return "wav"
                }
                if b[0] == 0x63 && b[1] == 0x61 && b[2] == 0x66 && b[3] == 0x66 { return "caf" }
                if b[0] == 0x4F && b[1] == 0x67 && b[2] == 0x67 && b[3] == 0x53 { return "ogg" }
            }
            if b.count >= 8 && b[4] == 0x66 && b[5] == 0x74 && b[6] == 0x79 && b[7] == 0x70 {
                return "m4a"
            }
        }
        let m = fallbackMime.lowercased()
        if m.contains("jpeg") || m.contains("jpg") { return "jpg" }
        if m.contains("png") { return "png" }
        if m.contains("webp") { return "webp" }
        if m.contains("svg") { return "svg" }
        if m.contains("flac") { return "flac" }
        if m.contains("mp4") || m.contains("m4a") { return "m4a" }
        if m.contains("aac") { return "aac" }
        if m.contains("wav") { return "wav" }
        if m.contains("mpeg") || m.contains("mp3") { return "mp3" }
        return "bin"
    }
}

// MARK: - WKURLSchemeHandler (`hmfile://offline/file?f=<folder>&k=<encodedKey>`)

final class OfflineSchemeHandler: NSObject, WKURLSchemeHandler {
    private let store: NativeOfflineStore
    private var activeTasks = Set<ObjectIdentifier>()

    init(store: NativeOfflineStore) {
        self.store = store
    }

    func webView(_ webView: WKWebView, start urlSchemeTask: WKURLSchemeTask) {
        let taskID = ObjectIdentifier(urlSchemeTask as AnyObject)
        activeTasks.insert(taskID)
        guard let reqURL = urlSchemeTask.request.url else {
            finishWithError(urlSchemeTask, taskID: taskID, code: 400)
            return
        }

        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self = self else { return }
            guard let fileURL = self.store.existingFileURL(forSchemeURL: reqURL),
                  let data = try? Data(contentsOf: fileURL, options: [.mappedIfSafe]) else {
                DispatchQueue.main.async {
                    self.finishWithError(urlSchemeTask, taskID: taskID, code: 404)
                }
                return
            }
            let mime = NativeOfflineStore.mimeType(forExtension: fileURL.pathExtension)
            let headers: [String: String] = [
                "Content-Type": mime,
                "Content-Length": String(data.count),
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "no-store",
            ]
            let resp = HTTPURLResponse(
                url: reqURL,
                statusCode: 200,
                httpVersion: "HTTP/1.1",
                headerFields: headers
            ) ?? URLResponse(url: reqURL, mimeType: mime, expectedContentLength: data.count, textEncodingName: nil)

            DispatchQueue.main.async {
                guard self.activeTasks.remove(taskID) != nil else { return }
                urlSchemeTask.didReceive(resp)
                urlSchemeTask.didReceive(data)
                urlSchemeTask.didFinish()
            }
        }
    }

    func webView(_ webView: WKWebView, stop urlSchemeTask: WKURLSchemeTask) {
        let taskID = ObjectIdentifier(urlSchemeTask as AnyObject)
        activeTasks.remove(taskID)
    }

    private func finishWithError(_ task: WKURLSchemeTask, taskID: ObjectIdentifier, code: Int) {
        guard activeTasks.remove(taskID) != nil else { return }
        let err = NSError(domain: NSURLErrorDomain, code: code == 404 ? NSURLErrorFileDoesNotExist : NSURLErrorBadURL)
        task.didFailWithError(err)
    }
}
