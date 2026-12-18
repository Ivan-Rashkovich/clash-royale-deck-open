import CoreImage
import CoreMedia
import ReplayKit
import UIKit

/// ReplayKit Broadcast Upload Extension (ultra-low memory < 15 MB RAM):
/// - ZERO HTTP polling! Uses zero-overhead iOS Darwin Notifications (`CFNotificationCenter`)
///   so tapping ▶ in the PiP window triggers an instant capture without ever hitting Apple's 50 MB RAM cap.
/// - Uses an ephemeral URLSession (no URLCache) to send tiny ~8 KB HUD JPEGs over 127.0.0.1 to the main app.
final class SampleHandler: RPBroadcastSampleHandler {
    private let ciContext = CIContext(options: [
        .useSoftwareRenderer: false,
        .cacheIntermediates: false
    ])
    private let uploadSession: URLSession = {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.urlCache = nil
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        cfg.timeoutIntervalForRequest = 4
        cfg.timeoutIntervalForResource = 6
        return URLSession(configuration: cfg)
    }()

    private let stateLock = NSLock()
    private var desiredMode: String = "IDLE" // "IDLE" | "AUTO"
    private var oneShotPending: Bool = false

    private let maxSessionDurationSec: CFAbsoluteTime = 90 * 60
    private var sessionStartTime: CFAbsoluteTime = 0
    private var lastSampleTime: CFAbsoluteTime = 0
    private var lastUploadTime: CFAbsoluteTime = 0
    private var prevSignature: [UInt8]?
    private var pendingChange = false
    private var isUploading = false

    override func broadcastStarted(withSetupInfo setupInfo: [String: NSObject]?) {
        sessionStartTime = CFAbsoluteTimeGetCurrent()
        lastSampleTime = 0
        lastUploadTime = 0
        prevSignature = nil
        pendingChange = true
        isUploading = false

        stateLock.lock()
        desiredMode = "IDLE"
        oneShotPending = false
        stateLock.unlock()

        registerDarwinObservers()
        fetchInitialStateOnce()
    }

    override func broadcastFinished() {
        unregisterDarwinObservers()
    }

    deinit {
        unregisterDarwinObservers()
    }

    private func registerDarwinObservers() {
        unregisterDarwinObservers()
        let center = CFNotificationCenterGetDarwinNotifyCenter()
        let observer = Unmanaged.passUnretained(self).toOpaque()

        let callback: CFNotificationCallback = { _, observerPtr, cfName, _, _ in
            guard let observerPtr, let cfName else { return }
            let handler = Unmanaged<SampleHandler>.fromOpaque(observerPtr).takeUnretainedValue()
            let name = cfName.rawValue as String
            handler.handleDarwinNotification(name)
        }

        let names = [
            SharedConfig.notifyScanNow,
            SharedConfig.notifyModeManual,
            SharedConfig.notifyModeAuto,
            SharedConfig.notifyModePaused
        ]
        for n in names {
            CFNotificationCenterAddObserver(
                center,
                observer,
                callback,
                n as CFString,
                nil,
                .deliverImmediately
            )
        }
    }

    private func unregisterDarwinObservers() {
        let center = CFNotificationCenterGetDarwinNotifyCenter()
        let observer = Unmanaged.passUnretained(self).toOpaque()
        CFNotificationCenterRemoveEveryObserver(center, observer)
    }

    private func handleDarwinNotification(_ name: String) {
        stateLock.lock()
        defer { stateLock.unlock() }
        switch name {
        case SharedConfig.notifyScanNow:
            oneShotPending = true
        case SharedConfig.notifyModeAuto:
            desiredMode = "AUTO"
        case SharedConfig.notifyModeManual, SharedConfig.notifyModePaused:
            desiredMode = "IDLE"
        default:
            break
        }
    }

    /// Single 1-time state fetch right when broadcast starts (never polled again!).
    private func fetchInitialStateOnce() {
        guard let url = URL(string: "http://127.0.0.1:47821/state") else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.setValue("1", forHTTPHeaderField: "X-CRDeck-Bridge")

        uploadSession.dataTask(with: req) { [weak self] data, resp, err in
            guard let self,
                  err == nil,
                  let http = resp as? HTTPURLResponse,
                  http.statusCode == 200,
                  let data,
                  let text = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) else {
                return
            }
            self.stateLock.lock()
            if text == "AUTO" {
                self.desiredMode = "AUTO"
            } else if text == "SCAN" {
                self.oneShotPending = true
                self.desiredMode = "IDLE"
            } else {
                self.desiredMode = "IDLE"
            }
            self.stateLock.unlock()
        }.resume()
    }

    override func processSampleBuffer(_ sampleBuffer: CMSampleBuffer, with sampleBufferType: RPSampleBufferType) {
        guard sampleBufferType == .video else { return }

        let now = CFAbsoluteTimeGetCurrent()
        // Privacy safeguard: auto-stop screen broadcast after 90 min if left running accidentally
        if sessionStartTime > 0 && (now - sessionStartTime) > maxSessionDurationSec {
            let err = NSError(
                domain: "com.crdeckopen.app.broadcast",
                code: 0,
                userInfo: [NSLocalizedDescriptionKey: "Сканер остановлен по таймеру безопасности (90 мин)."]
            )
            finishBroadcastWithError(err)
            return
        }

        stateLock.lock()
        let mode = desiredMode
        let wantOneShot = oneShotPending
        if wantOneShot && !isUploading {
            oneShotPending = false
        }
        stateLock.unlock()

        // Fast path: completely idle -> 0% GPU, 0% CPU, 0 bytes allocated!
        if !wantOneShot && mode == "IDLE" {
            prevSignature = nil
            pendingChange = true
            return
        }

        guard !isUploading else { return }

        if wantOneShot {
            guard let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
            autoreleasepool {
                guard let hudCI = cropTopLeftHUD(from: pixelBuffer) else { return }
                uploadHUDCrop(hudCI, at: now, isManual: true)
            }
            return
        }

        // AUTO mode: check HUD every 1.2s and upload only after screen change stabilizes
        guard now - lastSampleTime >= 1.2 else { return }
        lastSampleTime = now

        guard let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        autoreleasepool {
            guard let hudCI = cropTopLeftHUD(from: pixelBuffer) else { return }
            let sig = computeSignature(hudCI)

            if let prev = prevSignature {
                let diff = meanAbsoluteDiff(prev, sig)
                if diff > 9.0 {
                    pendingChange = true
                    prevSignature = sig
                    return
                } else if pendingChange && diff < 7.0 && (now - lastUploadTime >= 6.0) {
                    pendingChange = false
                    prevSignature = sig
                    uploadHUDCrop(hudCI, at: now, isManual: false)
                    return
                }
            }
            prevSignature = sig
        }
    }

    private func cropTopLeftHUD(from pixelBuffer: CVPixelBuffer) -> CIImage? {
        let fullImage = CIImage(cvPixelBuffer: pixelBuffer)
        let extent = fullImage.extent
        let w = extent.width
        let h = extent.height
        // Only process portrait Clash Royale frames
        guard h > w, w >= 300 else { return nil }

        // Top-left opponent HUD crop calibrated for iPhone (x: 5.5%..54.5%, y_top: 4.2%..14.5%)
        let aspect = h / max(1, w)
        let yTop0: CGFloat = aspect > 1.85 ? 0.042 : 0.010
        let yTop1: CGFloat = 0.145
        let cropRect = CGRect(
            x: w * 0.055,
            y: h * (1.0 - yTop1),
            width: w * 0.49,
            height: h * (yTop1 - yTop0)
        ).integral

        return fullImage.cropped(to: cropRect)
    }

    private func computeSignature(_ image: CIImage) -> [UInt8] {
        let tw = 16
        let th = 8
        let sx = CGFloat(tw) / max(1, image.extent.width)
        let sy = CGFloat(th) / max(1, image.extent.height)
        let scaled = image
            .transformed(by: CGAffineTransform(translationX: -image.extent.minX, y: -image.extent.minY))
            .transformed(by: CGAffineTransform(scaleX: sx, y: sy))

        var bytes = [UInt8](repeating: 0, count: tw * th * 4)
        ciContext.render(
            scaled,
            toBitmap: &bytes,
            rowBytes: tw * 4,
            bounds: CGRect(x: 0, y: 0, width: tw, height: th),
            format: .RGBA8,
            colorSpace: CGColorSpaceCreateDeviceRGB()
        )
        var luma = [UInt8](repeating: 0, count: tw * th)
        for i in 0..<(tw * th) {
            let r = Int(bytes[i * 4])
            let g = Int(bytes[i * 4 + 1])
            let b = Int(bytes[i * 4 + 2])
            luma[i] = UInt8((r * 3 + g * 6 + b) / 10)
        }
        return luma
    }

    private func meanAbsoluteDiff(_ a: [UInt8], _ b: [UInt8]) -> Double {
        let n = min(a.count, b.count)
        guard n > 0 else { return 0 }
        var total = 0
        for i in 0..<n {
            total += abs(Int(a[i]) - Int(b[i]))
        }
        return Double(total) / Double(n)
    }

    private func uploadHUDCrop(_ hudCI: CIImage, at timestamp: CFAbsoluteTime, isManual: Bool) {
        guard let cgImg = ciContext.createCGImage(hudCI, from: hudCI.extent) else { return }
        let uiImg = UIImage(cgImage: cgImg)
        guard let jpeg = uiImg.jpegData(compressionQuality: 0.80) else { return }

        isUploading = true
        lastUploadTime = timestamp

        guard let bridgeURL = URL(string: "http://127.0.0.1:47821/hud") else {
            isUploading = false
            return
        }
        var bridgeReq = URLRequest(url: bridgeURL)
        bridgeReq.httpMethod = "POST"
        bridgeReq.setValue("image/jpeg", forHTTPHeaderField: "Content-Type")
        bridgeReq.setValue("1", forHTTPHeaderField: "X-CRDeck-Bridge")
        if isManual {
            bridgeReq.setValue("1", forHTTPHeaderField: "X-CRDeck-Manual")
        }
        bridgeReq.httpBody = jpeg

        uploadSession.dataTask(with: bridgeReq) { [weak self] _, _, _ in
            self?.isUploading = false
        }.resume()
    }
}
