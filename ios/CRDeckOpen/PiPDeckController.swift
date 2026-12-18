import AVFoundation
import AVKit
import Combine
import CoreMedia
import CoreVideo
import UIKit

/// UIView backed directly by AVSampleBufferDisplayLayer so Apple PiP stays mounted and crisp.
final class SampleBufferHostView: UIView {
    override class var layerClass: AnyClass {
        AVSampleBufferDisplayLayer.self
    }

    var displayLayer: AVSampleBufferDisplayLayer {
        layer as! AVSampleBufferDisplayLayer
    }

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = UIColor(red: 10/255, green: 12/255, blue: 18/255, alpha: 1)
        displayLayer.videoGravity = .resizeAspect
        setupTimebase()
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    private func setupTimebase() {
        var tb: CMTimebase?
        if CMTimebaseCreateWithSourceClock(
            allocator: kCFAllocatorDefault,
            sourceClock: CMClockGetHostTimeClock(),
            timebaseOut: &tb
        ) == noErr, let timebase = tb {
            CMTimebaseSetTime(timebase, time: CMClockGetTime(CMClockGetHostTimeClock()))
            CMTimebaseSetRate(timebase, rate: 1.0)
            displayLayer.controlTimebase = timebase
        }
    }
}

struct PendingServerConnection: Identifiable {
    let id = UUID()
    let server: String
    let token: String
}

/// Thread-safe scanner mode state shared between MainActor UI, AVPiP delegate, and LocalReplayBridge.
final class ScannerStateBox: @unchecked Sendable {
    private let lock = NSLock()
    private var mode: String = SharedConfig.scannerMode // "manual" | "auto"
    private var autoPaused: Bool = false
    private var oneShotRequested: Bool = false

    func setMode(_ newMode: String) {
        lock.lock()
        defer { lock.unlock() }
        mode = (newMode == "auto") ? "auto" : "manual"
        autoPaused = false
        oneShotRequested = false
    }

    func setAutoPaused(_ paused: Bool) {
        lock.lock()
        defer { lock.unlock() }
        autoPaused = paused
    }

    func requestOneShotScan() {
        lock.lock()
        defer { lock.unlock() }
        oneShotRequested = true
    }

    func clearOneShotScan() {
        lock.lock()
        defer { lock.unlock() }
        oneShotRequested = false
    }

    func isOneShotPending() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return oneShotRequested
    }

    func currentMode() -> String {
        lock.lock()
        defer { lock.unlock() }
        return mode
    }

    func desiredBridgeState() -> String {
        lock.lock()
        defer { lock.unlock() }
        if oneShotRequested {
            return "SCAN"
        }
        if mode == "auto" && !autoPaused {
            return "AUTO"
        }
        return "IDLE"
    }

    /// Drives the ▶ / ⏸ button shown in the center of the floating PiP window.
    /// - In "manual" mode: shows ▶ ("Scan now") while idle, ⏸ briefly while capturing.
    /// - In "auto" mode: shows ⏸ ("Pause") while scanning, ▶ ("Resume") while paused.
    func isPiPButtonPaused() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        if mode == "manual" {
            return !oneShotRequested
        }
        return autoPaused
    }
}

/// Manages native iOS Picture-in-Picture (AVSampleBufferDisplayLayer) WITHOUT muting Clash Royale,
/// plus a lightweight SSE listener to receive 16:9 PNG deck cards from our open-source server.
@MainActor
final class PiPDeckController: NSObject, ObservableObject {
    @Published var isPiPActive: Bool = false
    @Published var isConnected: Bool = false
    @Published var isScreenCaptured: Bool = UIScreen.main.isCaptured
    @Published var statusText: String = "Не подключено — вставь ключ из @open_deck_bot"
    @Published var currentImage: UIImage?
    @Published var serverURL: String = SharedConfig.serverURL
    @Published var userToken: String = SharedConfig.userToken
    @Published var pendingConnection: PendingServerConnection?
    @Published var scannerMode: String = SharedConfig.scannerMode {
        didSet {
            SharedConfig.scannerMode = scannerMode
            stateBox.setMode(scannerMode)
            isScannerPaused = false
            syncModeToExtension()
            pipController?.invalidatePlaybackState()
        }
    }
    @Published var isScannerPaused: Bool = false

    let hostView = SampleBufferHostView(frame: CGRect(x: 0, y: 0, width: 320, height: 180))

    nonisolated private let stateBox = ScannerStateBox()
    private var pipController: AVPictureInPictureController?
    private var sseTask: Task<Void, Never>?
    private var keepAliveTimer: Timer?
    private var lastRenderedImage: UIImage?
    private var replayBridge: LocalReplayBridge?
    private var isUploadingHUD: Bool = false
    private var oneShotTimeoutTask: Task<Void, Never>?
    private var pendingAutoStartPiP: Bool = false
    private var captureObserver: NSObjectProtocol?

    override init() {
        super.init()
        configureAudioSession()
        setupPiP()
        startReplayBridge()
        observeScreenCapture()
        renderPlaceholder(title: "CR Deck Open", subtitle: SharedConfig.isConfigured ? "Подключаюсь к серверу…" : "Подключи бота в настройках")
        if SharedConfig.isConfigured {
            connect()
        }
    }

    private func observeScreenCapture() {
        isScreenCaptured = UIScreen.main.isCaptured
        captureObserver = NotificationCenter.default.addObserver(
            forName: UIScreen.capturedDidChangeNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self else { return }
                let captured = UIScreen.main.isCaptured
                self.isScreenCaptured = captured
                if captured {
                    self.syncModeToExtension()
                    if self.pendingAutoStartPiP && !self.isPiPActive {
                        self.pendingAutoStartPiP = false
                        // Small delay so Apple's broadcast picker sheet finishes dismissing before PiP starts
                        try? await Task.sleep(nanoseconds: 400_000_000)
                        self.startPiPOnly()
                    }
                }
            }
        }
    }

    private func syncModeToExtension() {
        if scannerMode == "auto" {
            SharedConfig.postDarwinNotification(
                isScannerPaused ? SharedConfig.notifyModePaused : SharedConfig.notifyModeAuto
            )
        } else {
            SharedConfig.postDarwinNotification(SharedConfig.notifyModeManual)
        }
    }

    /// Single-button entry point:
    /// - If PiP is active -> closes PiP.
    /// - If broadcast extension exists and screen capture isn't active yet -> opens Apple's broadcast sheet,
    ///   then automatically starts PiP the moment the user taps "Начать вещание"!
    /// - Otherwise -> starts PiP immediately.
    func primaryLaunchAction(hasBroadcastExtension: Bool, triggerBroadcastPicker: () -> Void) {
        if isPiPActive {
            pendingAutoStartPiP = false
            togglePiP()
            return
        }
        if hasBroadcastExtension && !UIScreen.main.isCaptured {
            pendingAutoStartPiP = true
            statusText = "Подтверди «Начать вещание» — окошко откроется само"
            triggerBroadcastPicker()
        } else {
            startPiPOnly()
        }
    }

    func startPiPOnly() {
        pendingAutoStartPiP = false
        configureAudioSession()
        if let img = lastRenderedImage {
            enqueueImage(img)
        }
        guard let pip = pipController else {
            statusText = "PiP контроллер не готов"
            return
        }
        if !pip.isPictureInPictureActive {
            pip.startPictureInPicture()
        }
    }

    private func startReplayBridge() {
        let box = stateBox
        let bridge = LocalReplayBridge(
            getDesiredState: {
                box.desiredBridgeState()
            },
            onHUDCrop: { [weak self] jpegData, isManual in
                Task { @MainActor [weak self] in
                    await self?.forwardHUDCropToServer(jpegData, isManual: isManual)
                }
            }
        )
        bridge.start()
        replayBridge = bridge
    }

    func handlePiPPlayPause(playing: Bool) {
        if scannerMode == "manual" {
            // Tapping ▶ in the floating PiP window triggers ONE instant HUD capture & goes back to sleep!
            triggerOneShotScan()
        } else {
            let paused = !playing
            isScannerPaused = paused
            stateBox.setAutoPaused(paused)
            syncModeToExtension()
            if !paused {
                // Immediately scan once on resume
                stateBox.requestOneShotScan()
                SharedConfig.postDarwinNotification(SharedConfig.notifyScanNow)
                statusText = "🤖 Авто-скан возобновлён"
            } else {
                stateBox.clearOneShotScan()
                statusText = "⏸ Авто-скан на паузе"
            }
            pipController?.invalidatePlaybackState()
        }
    }

    func triggerOneShotScan() {
        oneShotTimeoutTask?.cancel()
        if !UIScreen.main.isCaptured {
            stateBox.clearOneShotScan()
            pipController?.invalidatePlaybackState()
            statusText = "Захват экрана выключен — нажми «Открыть окошко» в приложении"
            renderPlaceholder(
                title: "Захват выключен",
                subtitle: "Открой CR Deck Open и нажми «Открыть окошко»"
            )
            return
        }

        stateBox.requestOneShotScan()
        SharedConfig.postDarwinNotification(SharedConfig.notifyScanNow)
        pipController?.invalidatePlaybackState()
        statusText = "🔍 Сканирую экран…"

        // Safety reset if the screen was completely frozen and produced no video frames for 4.5s
        oneShotTimeoutTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 4_500_000_000)
            guard !Task.isCancelled, let self else { return }
            if self.stateBox.isOneShotPending() {
                self.stateBox.clearOneShotScan()
                self.pipController?.invalidatePlaybackState()
                self.statusText = "Попробуй нажать ▶ ещё раз на арене"
            }
        }
    }

    private func forwardHUDCropToServer(_ jpegData: Data, isManual: Bool) async {
        oneShotTimeoutTask?.cancel()
        stateBox.clearOneShotScan()
        pipController?.invalidatePlaybackState()

        guard !isUploadingHUD, SharedConfig.isConfigured else { return }
        let base = SharedConfig.serverURL
        let token = SharedConfig.userToken
        let manualFlag = isManual ? "1" : "0"
        guard SharedConfig.isAllowedServerURL(base),
              let url = URL(string: "\(base)/api/v1/lookup?format=json&crop=hud&manual=\(manualFlag)") else {
            return
        }

        isUploadingHUD = true
        defer { isUploadingHUD = false }

        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = 14
        req.setValue("image/jpeg", forHTTPHeaderField: "Content-Type")
        req.setValue(token, forHTTPHeaderField: "X-API-Token")
        req.httpBody = jpegData

        do {
            let (_, resp) = try await URLSession.shared.data(for: req)
            if let http = resp as? HTTPURLResponse {
                if http.statusCode == 200 {
                    statusText = isManual ? "✅ Колода обновлена (по кнопке)" : "🤖 Авто-скан: колода обновлена!"
                    await fetchLatestDeckPNG(base: base, token: token)
                } else if isManual {
                    // Show server's status frame (e.g. "Игрок без клана" / "Ник не прочитан") in PiP
                    await fetchLatestDeckPNG(base: base, token: token)
                }
            }
        } catch {
            if isManual {
                statusText = "Нет ответа от сервера"
            }
        }
    }

    /// Critical: `.playback` + `.mixWithOthers` lets iOS run PiP while Clash Royale keeps 100% sound!
    private func configureAudioSession() {
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playback, mode: .default, options: [.mixWithOthers])
            try session.setActive(true)
        } catch {
            statusText = "AudioSession: \(error.localizedDescription)"
        }
    }

    private func setupPiP() {
        guard AVPictureInPictureController.isPictureInPictureSupported() else {
            statusText = "PiP не поддерживается на этом устройстве"
            return
        }
        let source = AVPictureInPictureController.ContentSource(
            sampleBufferDisplayLayer: hostView.displayLayer,
            playbackDelegate: self
        )
        let controller = AVPictureInPictureController(contentSource: source)
        controller.delegate = self
        controller.canStartPictureInPictureAutomaticallyFromInline = true
        controller.requiresLinearPlayback = true
        pipController = controller
    }

    func applyConnection(server: String, token: String) {
        guard SharedConfig.isAllowedServerURL(server) else {
            statusText = "Разрешён только HTTPS (или локальный Wi-Fi)"
            return
        }
        SharedConfig.serverURL = server
        SharedConfig.userToken = token
        serverURL = SharedConfig.serverURL
        userToken = SharedConfig.userToken
        pendingConnection = nil
        connect()
    }

    /// Anti-phishing: always confirm server domain before switching servers via deep link or clipboard.
    func requestConnectString(_ raw: String) -> Bool {
        guard let parsed = SharedConfig.parseConnectString(raw) else { return false }
        if !serverURL.isEmpty && serverURL == parsed.server {
            applyConnection(server: parsed.server, token: parsed.token)
        } else {
            pendingConnection = PendingServerConnection(server: parsed.server, token: parsed.token)
        }
        return true
    }

    func confirmPendingConnection() {
        guard let pending = pendingConnection else { return }
        applyConnection(server: pending.server, token: pending.token)
    }

    func cancelPendingConnection() {
        pendingConnection = nil
    }

    func togglePiP() {
        configureAudioSession()
        if let img = lastRenderedImage {
            enqueueImage(img)
        }
        guard let pip = pipController else {
            statusText = "PiP контроллер не готов"
            return
        }
        if pip.isPictureInPictureActive {
            pip.stopPictureInPicture()
        } else {
            pip.startPictureInPicture()
        }
    }

    func connect() {
        sseTask?.cancel()
        guard SharedConfig.isConfigured else {
            isConnected = false
            statusText = "Вставь ключ подключения из @open_deck_bot"
            return
        }

        statusText = "Подключаюсь к серверу…"
        let base = SharedConfig.serverURL
        let token = SharedConfig.userToken

        sseTask = Task { [weak self] in
            guard let self else { return }
            await self.fetchLatestDeckPNG(base: base, token: token)

            while !Task.isCancelled {
                do {
                    guard let url = URL(string: "\(base)/api/v1/client/events") else {
                        self.statusText = "Неверный адрес сервера"
                        return
                    }
                    var req = URLRequest(url: url)
                    req.timeoutInterval = 300
                    req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
                    req.setValue(token, forHTTPHeaderField: "X-API-Token")

                    let (bytes, resp) = try await URLSession.shared.bytes(for: req)
                    guard let http = resp as? HTTPURLResponse, http.statusCode == 200 else {
                        self.isConnected = false
                        self.statusText = "Сервер отклонил токен (проверь ключ из бота)"
                        try? await Task.sleep(nanoseconds: 4_000_000_000)
                        continue
                    }

                    self.isConnected = true
                    self.statusText = "Онлайн • Нажми «Открыть окошко» и заходи в КР"

                    var currentEvent = ""
                    for try await line in bytes.lines {
                        if Task.isCancelled { break }
                        if line.hasPrefix("event:") {
                            currentEvent = line.dropFirst(6).trimmingCharacters(in: .whitespaces)
                        } else if line.hasPrefix("data:") {
                            if currentEvent == "deck" || currentEvent == "ready" {
                                await self.fetchLatestDeckPNG(base: base, token: token)
                            }
                            currentEvent = ""
                        }
                    }
                } catch {
                    if !Task.isCancelled {
                        self.isConnected = false
                        self.statusText = "Переподключение к серверу…"
                        try? await Task.sleep(nanoseconds: 3_000_000_000)
                    }
                }
            }
        }

        startKeepAlive()
    }

    func sendTestFrame() {
        guard SharedConfig.isConfigured else { return }
        let base = SharedConfig.serverURL
        let token = SharedConfig.userToken
        Task {
            guard let url = URL(string: "\(base)/api/v1/client/test") else { return }
            var req = URLRequest(url: url)
            req.httpMethod = "POST"
            req.setValue(token, forHTTPHeaderField: "X-API-Token")
            _ = try? await URLSession.shared.data(for: req)
        }
    }

    private func fetchLatestDeckPNG(base: String, token: String) async {
        guard let url = URL(string: "\(base)/api/v1/client/deck.png?_=\(Int(Date().timeIntervalSince1970))") else {
            return
        }
        do {
            var req = URLRequest(url: url)
            req.setValue(token, forHTTPHeaderField: "X-API-Token")
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard let http = resp as? HTTPURLResponse, http.statusCode == 200,
                  let image = UIImage(data: data) else {
                return
            }
            currentImage = image
            lastRenderedImage = image
            enqueueImage(image)
        } catch {
            // Transient network error; SSE reconnect will retry
        }
    }

    private func startKeepAlive() {
        keepAliveTimer?.invalidate()
        keepAliveTimer = Timer.scheduledTimer(withTimeInterval: 3.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self, let img = self.lastRenderedImage else { return }
                if self.hostView.displayLayer.status == .failed {
                    self.hostView.displayLayer.flush()
                }
                if self.isPiPActive {
                    self.enqueueImage(img)
                }
            }
        }
    }

    private func renderPlaceholder(title: String, subtitle: String) {
        let size = CGSize(width: 960, height: 540)
        let renderer = UIGraphicsImageRenderer(size: size)
        let img = renderer.image { ctx in
            UIColor(red: 10/255, green: 12/255, blue: 18/255, alpha: 1).setFill()
            ctx.fill(CGRect(origin: .zero, size: size))

            let cardRect = CGRect(x: 28, y: 28, width: size.width - 56, height: size.height - 56)
            let path = UIBezierPath(roundedRect: cardRect, cornerRadius: 24)
            UIColor(red: 18/255, green: 22/255, blue: 32/255, alpha: 1).setFill()
            path.fill()
            UIColor(red: 52/255, green: 64/255, blue: 88/255, alpha: 1).setStroke()
            path.lineWidth = 3
            path.stroke()

            let para = NSMutableParagraphStyle()
            para.alignment = .center

            let titleAttrs: [NSAttributedString.Key: Any] = [
                .font: UIFont.systemFont(ofSize: 44, weight: .bold),
                .foregroundColor: UIColor.white,
                .paragraphStyle: para
            ]
            let subAttrs: [NSAttributedString.Key: Any] = [
                .font: UIFont.systemFont(ofSize: 26, weight: .medium),
                .foregroundColor: UIColor(white: 0.72, alpha: 1),
                .paragraphStyle: para
            ]
            (title as NSString).draw(in: CGRect(x: 60, y: 190, width: size.width - 120, height: 64), withAttributes: titleAttrs)
            (subtitle as NSString).draw(in: CGRect(x: 60, y: 274, width: size.width - 120, height: 80), withAttributes: subAttrs)
        }
        currentImage = img
        lastRenderedImage = img
        enqueueImage(img)
    }

    private func enqueueImage(_ image: UIImage) {
        guard let sampleBuffer = Self.makeSampleBuffer(from: image) else { return }
        let layer = hostView.displayLayer
        if layer.status == .failed {
            layer.flush()
        }
        layer.enqueue(sampleBuffer)
    }

    private static func makeSampleBuffer(from image: UIImage) -> CMSampleBuffer? {
        guard let cgImage = image.cgImage else { return nil }
        let width = cgImage.width
        let height = cgImage.height

        let attrs: [CFString: Any] = [
            kCVPixelBufferCGImageCompatibilityKey: true,
            kCVPixelBufferCGBitmapContextCompatibilityKey: true,
            kCVPixelBufferIOSurfacePropertiesKey: [:]
        ]
        var pixelBuffer: CVPixelBuffer?
        let status = CVPixelBufferCreate(
            kCFAllocatorDefault,
            width,
            height,
            kCVPixelFormatType_32BGRA,
            attrs as CFDictionary,
            &pixelBuffer
        )
        guard status == kCVReturnSuccess, let buffer = pixelBuffer else { return nil }

        CVPixelBufferLockBaseAddress(buffer, [])
        defer { CVPixelBufferUnlockBaseAddress(buffer, []) }

        guard let baseAddress = CVPixelBufferGetBaseAddress(buffer) else { return nil }
        let colorSpace = CGColorSpaceCreateDeviceRGB()
        let bitmapInfo = CGBitmapInfo.byteOrder32Little.rawValue | CGImageAlphaInfo.premultipliedFirst.rawValue
        guard let ctx = CGContext(
            data: baseAddress,
            width: width,
            height: height,
            bitsPerComponent: 8,
            bytesPerRow: CVPixelBufferGetBytesPerRow(buffer),
            space: colorSpace,
            bitmapInfo: bitmapInfo
        ) else { return nil }

        ctx.draw(cgImage, in: CGRect(x: 0, y: 0, width: width, height: height))

        var formatDesc: CMVideoFormatDescription?
        guard CMVideoFormatDescriptionCreateForImageBuffer(
            allocator: kCFAllocatorDefault,
            imageBuffer: buffer,
            formatDescriptionOut: &formatDesc
        ) == noErr, let desc = formatDesc else { return nil }

        let now = CMClockGetTime(CMClockGetHostTimeClock())
        var timing = CMSampleTimingInfo(
            duration: CMTime(value: 1, timescale: 2),
            presentationTimeStamp: now,
            decodeTimeStamp: .invalid
        )
        var sampleBuffer: CMSampleBuffer?
        guard CMSampleBufferCreateReadyWithImageBuffer(
            allocator: kCFAllocatorDefault,
            imageBuffer: buffer,
            formatDescription: desc,
            sampleTiming: &timing,
            sampleBufferOut: &sampleBuffer
        ) == noErr, let sb = sampleBuffer else { return nil }

        if let attachments = CMSampleBufferGetSampleAttachmentsArray(sb, createIfNecessary: true) as? [NSMutableDictionary],
           let dict = attachments.first {
            dict[kCMSampleAttachmentKey_DisplayImmediately as String] = true
        }
        return sb
    }
}

extension PiPDeckController: AVPictureInPictureControllerDelegate {
    nonisolated func pictureInPictureControllerDidStartPictureInPicture(_ pictureInPictureController: AVPictureInPictureController) {
        Task { @MainActor in
            self.isPiPActive = true
            self.statusText = self.scannerMode == "manual"
                ? "Окошко активно • В бою жми ▶ по центру"
                : "Окошко активно • Авто-скан включён"
            pictureInPictureController.invalidatePlaybackState()
            if let img = self.lastRenderedImage {
                self.enqueueImage(img)
            }
        }
    }

    nonisolated func pictureInPictureControllerDidStopPictureInPicture(_ pictureInPictureController: AVPictureInPictureController) {
        Task { @MainActor in
            self.isPiPActive = false
            self.statusText = self.isConnected ? "Окошко закрыто • Онлайн" : "Окошко закрыто"
        }
    }

    nonisolated func pictureInPictureController(_ pictureInPictureController: AVPictureInPictureController, failedToStartPictureInPictureWithError error: Error) {
        Task { @MainActor in
            self.isPiPActive = false
            self.statusText = "Ошибка PiP: \(error.localizedDescription)"
        }
    }
}

extension PiPDeckController: AVPictureInPictureSampleBufferPlaybackDelegate {
    nonisolated func pictureInPictureController(_ pictureInPictureController: AVPictureInPictureController, setPlaying playing: Bool) {
        Task { @MainActor in
            self.handlePiPPlayPause(playing: playing)
        }
    }

    nonisolated func pictureInPictureControllerTimeRangeForPlayback(_ pictureInPictureController: AVPictureInPictureController) -> CMTimeRange {
        CMTimeRange(start: .zero, duration: .positiveInfinity)
    }

    nonisolated func pictureInPictureControllerIsPlaybackPaused(_ pictureInPictureController: AVPictureInPictureController) -> Bool {
        stateBox.isPiPButtonPaused()
    }

    nonisolated func pictureInPictureController(_ pictureInPictureController: AVPictureInPictureController, didTransitionToRenderSize newRenderSize: CMVideoDimensions) {}

    nonisolated func pictureInPictureController(_ pictureInPictureController: AVPictureInPictureController, skipByInterval skipInterval: CMTime, completion completionHandler: @escaping () -> Void) {
        completionHandler()
    }
}
