import CoreImage
import CoreMedia
import ReplayKit
import UIKit

/// ReplayKit Broadcast Upload Extension:
/// Stays lightweight (< 20 MB RAM) by cropping ONLY the top-left Clash Royale opponent HUD
/// (~10 KB JPEG), checking local pixel-change stability, and uploading to our open-source server.
final class SampleHandler: RPBroadcastSampleHandler {
    private let ciContext = CIContext(options: [.useSoftwareRenderer: false])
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
        // Scan the first stable frame right away if broadcast started mid-match
        pendingChange = true
        isUploading = false
    }

    override func processSampleBuffer(_ sampleBuffer: CMSampleBuffer, with sampleBufferType: RPSampleBufferType) {
        guard sampleBufferType == .video else { return }

        let now = CFAbsoluteTimeGetCurrent()
        // Privacy safeguard: auto-stop screen broadcast after 90 min if left running accidentally
        if sessionStartTime > 0 && (now - sessionStartTime) > maxSessionDurationSec {
            let err = NSError(
                domain: "com.crdeckopen.app.broadcast",
                code: 0,
                userInfo: [NSLocalizedDescriptionKey: "Авто-скан остановлен по таймеру безопасности (90 мин)."]
            )
            finishBroadcastWithError(err)
            return
        }
        guard now - lastSampleTime >= 1.2 else { return }
        lastSampleTime = now

        guard !isUploading else { return }
        guard let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }

        autoreleasepool {
            let fullImage = CIImage(cvPixelBuffer: pixelBuffer)
            let extent = fullImage.extent
            let w = extent.width
            let h = extent.height
            // Only process portrait Clash Royale frames
            guard h > w, w >= 300 else { return }

            // Top-left opponent HUD crop calibrated for iPhone (x: 5.5%..54.5%, y_top: 4.2%..14.5%)
            // CoreImage uses bottom-left origin, so convert top-down y fractions cleanly:
            let aspect = h / max(1, w)
            let yTop0: CGFloat = aspect > 1.85 ? 0.042 : 0.010
            let yTop1: CGFloat = 0.145
            let cropRect = CGRect(
                x: w * 0.055,
                y: h * (1.0 - yTop1),
                width: w * 0.49,
                height: h * (yTop1 - yTop0)
            ).integral

            let hudCI = fullImage.cropped(to: cropRect)
            let sig = computeSignature(hudCI)

            if let prev = prevSignature {
                let diff = meanAbsoluteDiff(prev, sig)
                if diff > 9.0 {
                    // HUD changed significantly (possible match start / screen switch) -> wait 1 tick to stabilize
                    pendingChange = true
                    prevSignature = sig
                    return
                } else if pendingChange && diff < 7.0 && (now - lastUploadTime >= 6.0) {
                    // HUD changed and is now stable -> forward tiny ~8KB JPEG crop to main app / server!
                    pendingChange = false
                    prevSignature = sig
                    uploadHUDCrop(hudCI, at: now)
                    return
                }
            }
            prevSignature = sig
        }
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

    private func uploadHUDCrop(_ hudCI: CIImage, at timestamp: CFAbsoluteTime) {
        guard let cgImg = ciContext.createCGImage(hudCI, from: hudCI.extent) else { return }
        let uiImg = UIImage(cgImage: cgImg)
        guard let jpeg = uiImg.jpegData(compressionQuality: 0.80) else { return }

        isUploading = true
        lastUploadTime = timestamp

        // Primary path: send to main app's 127.0.0.1 loopback bridge (works even without App Groups on free Apple IDs!)
        if let bridgeURL = URL(string: "http://127.0.0.1:47821/hud") {
            var bridgeReq = URLRequest(url: bridgeURL)
            bridgeReq.httpMethod = "POST"
            bridgeReq.timeoutInterval = 3
            bridgeReq.setValue("image/jpeg", forHTTPHeaderField: "Content-Type")
            bridgeReq.setValue("1", forHTTPHeaderField: "X-CRDeck-Bridge")
            bridgeReq.httpBody = jpeg

            URLSession.shared.dataTask(with: bridgeReq) { [weak self] _, resp, err in
                guard let self else { return }
                if err == nil, let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                    self.isUploading = false
                    return
                }
                // Fallback path: direct upload via SharedConfig (e.g. paid cert with working App Group)
                self.uploadDirectToServer(jpeg)
            }.resume()
            return
        }

        uploadDirectToServer(jpeg)
    }

    private func uploadDirectToServer(_ jpeg: Data) {
        let base = SharedConfig.serverURL
        let token = SharedConfig.userToken
        guard SharedConfig.isConfigured,
              SharedConfig.isAllowedServerURL(base),
              let url = URL(string: "\(base)/api/v1/lookup?format=json&crop=hud") else {
            isUploading = false
            return
        }

        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = 12
        req.setValue("image/jpeg", forHTTPHeaderField: "Content-Type")
        req.setValue(token, forHTTPHeaderField: "X-API-Token")
        req.httpBody = jpeg

        URLSession.shared.dataTask(with: req) { [weak self] _, _, _ in
            self?.isUploading = false
        }.resume()
    }
}
