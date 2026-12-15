import CoreImage
import CoreMedia
import ReplayKit
import UIKit

/// ReplayKit Broadcast Upload Extension:
/// Stays completely idle (0% GPU/CPU) when the main app's scanner is IDLE/paused,
/// performs an instant 1-frame HUD capture on PiP button press ("SCAN"),
/// or monitors HUD change stabilization in "AUTO" mode.
final class SampleHandler: RPBroadcastSampleHandler {
    private let ciContext = CIContext(options: [.useSoftwareRenderer: false])
    private let maxSessionDurationSec: CFAbsoluteTime = 90 * 60
    private var sessionStartTime: CFAbsoluteTime = 0

    // Bridge state polling (localhost only, ~0.1 ms, zero GPU/CPU)
    private var desiredState: String = "IDLE" // "IDLE" | "SCAN" | "AUTO"
    private var lastStatePollTime: CFAbsoluteTime = 0
    private var isPollingState = false

    // Frame sampling / auto-diff state
    private var lastSampleTime: CFAbsoluteTime = 0
    private var lastUploadTime: CFAbsoluteTime = 0
    private var prevSignature: [UInt8]?
    private var pendingChange = false
    private var isUploading = false

    override func broadcastStarted(withSetupInfo setupInfo: [String: NSObject]?) {
        sessionStartTime = CFAbsoluteTimeGetCurrent()
        desiredState = "IDLE"
        lastStatePollTime = 0
        isPollingState = false
        lastSampleTime = 0
        lastUploadTime = 0
        prevSignature = nil
        pendingChange = true
        isUploading = false
        pollBridgeState(at: sessionStartTime)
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

        // Poll lightweight localhost /state every 0.45s so PiP ▶ button feels instant
        if !isPollingState && (now - lastStatePollTime >= 0.45) {
            pollBridgeState(at: now)
        }

        let mode = desiredState
        // In IDLE mode do ZERO image processing (0% GPU/CPU, 0 network requests)
        if mode == "IDLE" {
            prevSignature = nil
            pendingChange = true
            return
        }

        guard !isUploading else { return }

        if mode == "SCAN" {
            // Instant 1-shot capture triggered by ▶ button inside the floating PiP window!
            guard now - lastUploadTime >= 1.5 else { return }
            guard let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
            desiredState = "IDLE"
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

    private func pollBridgeState(at timestamp: CFAbsoluteTime) {
        guard let url = URL(string: "http://127.0.0.1:47821/state") else { return }
        isPollingState = true
        lastStatePollTime = timestamp

        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.timeoutInterval = 1.0
        req.setValue("1", forHTTPHeaderField: "X-CRDeck-Bridge")

        URLSession.shared.dataTask(with: req) { [weak self] data, resp, err in
            guard let self else { return }
            if err == nil,
               let http = resp as? HTTPURLResponse,
               http.statusCode == 200,
               let data,
               let text = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines),
               (text == "IDLE" || text == "SCAN" || text == "AUTO") {
                self.desiredState = text
            } else {
                // If main app isn't reachable, stay safely IDLE (do not burn battery or spam)
                self.desiredState = "IDLE"
            }
            self.isPollingState = false
        }.resume()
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
        bridgeReq.timeoutInterval = 3
        bridgeReq.setValue("image/jpeg", forHTTPHeaderField: "Content-Type")
        bridgeReq.setValue("1", forHTTPHeaderField: "X-CRDeck-Bridge")
        if isManual {
            bridgeReq.setValue("1", forHTTPHeaderField: "X-CRDeck-Manual")
        }
        bridgeReq.httpBody = jpeg

        URLSession.shared.dataTask(with: bridgeReq) { [weak self] _, _, _ in
            self?.isUploading = false
        }.resume()
    }
}
