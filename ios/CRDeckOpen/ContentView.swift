import ReplayKit
import SwiftUI

struct SampleBufferViewRepresentable: UIViewRepresentable {
    let hostView: SampleBufferHostView

    func makeUIView(context: Context) -> SampleBufferHostView {
        hostView
    }

    func updateUIView(_ uiView: SampleBufferHostView, context: Context) {}
}

final class BroadcastPickerTrigger {
    weak var picker: RPSystemBroadcastPickerView?

    func trigger() {
        guard let picker else { return }
        for subview in picker.subviews {
            if let btn = subview as? UIButton {
                btn.sendActions(for: .touchUpInside)
                return
            }
        }
    }
}

struct HiddenBroadcastPickerView: UIViewRepresentable {
    let trigger: BroadcastPickerTrigger

    func makeUIView(context: Context) -> RPSystemBroadcastPickerView {
        let picker = RPSystemBroadcastPickerView(frame: CGRect(x: 0, y: 0, width: 44, height: 44))
        if let mainBundleID = Bundle.main.bundleIdentifier {
            picker.preferredExtension = mainBundleID + SharedConfig.broadcastBundleSuffix
        }
        picker.showsMicrophoneButton = false
        trigger.picker = picker
        return picker
    }

    func updateUIView(_ uiView: RPSystemBroadcastPickerView, context: Context) {
        trigger.picker = uiView
    }
}

struct ContentView: View {
    @ObservedObject var controller: PiPDeckController
    @State private var pickerTrigger = BroadcastPickerTrigger()
    @State private var showSettingsSheet = false
    @State private var manualServer = ""
    @State private var manualToken = ""
    @State private var pasteAlertText: String?

    var body: some View {
        ZStack {
            Color(red: 8/255, green: 10/255, blue: 15/255)
                .ignoresSafeArea()

            // Mounted invisible (not .hidden!) so our single main button can open Apple's broadcast sheet
            if hasBroadcastExtension {
                HiddenBroadcastPickerView(trigger: pickerTrigger)
                    .frame(width: 1, height: 1)
                    .opacity(0.01)
                    .allowsHitTesting(false)
            }

            ScrollView {
                VStack(spacing: 16) {
                    // Compact Header with online status + Settings gear
                    HStack {
                        Text("CR Deck Open")
                            .font(.system(size: 22, weight: .bold))
                            .foregroundColor(.white)
                        Spacer()
                        HStack(spacing: 6) {
                            Circle()
                                .fill(controller.isConnected ? Color.green : Color.orange)
                                .frame(width: 8, height: 8)
                            Text(controller.isConnected ? "ОНЛАЙН" : "НЕТ СВЯЗИ")
                                .font(.system(size: 11, weight: .bold))
                                .foregroundColor(controller.isConnected ? .green : .orange)
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(Color(red: 18/255, green: 22/255, blue: 32/255))
                        .clipShape(Capsule())

                        Button(action: {
                            manualServer = controller.serverURL
                            manualToken = controller.userToken
                            showSettingsSheet = true
                        }) {
                            Image(systemName: "gearshape.fill")
                                .font(.system(size: 16))
                                .foregroundColor(Color(white: 0.72))
                                .padding(8)
                                .background(Color(red: 18/255, green: 22/255, blue: 32/255))
                                .clipShape(Circle())
                        }
                    }
                    .padding(.top, 8)

                    // Live 16:9 PiP Host Layer Preview
                    SampleBufferViewRepresentable(hostView: controller.hostView)
                        .aspectRatio(16.0 / 9.0, contentMode: .fit)
                        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 16, style: .continuous)
                                .stroke(Color(red: 38/255, green: 46/255, blue: 66/255), lineWidth: 1.5)
                        )

                    Text(controller.statusText)
                        .font(.system(size: 13, weight: .medium))
                        .foregroundColor(Color(white: 0.65))
                        .multilineTextAlignment(.center)

                    // First-time onboarding: if not configured yet, show prominent Paste Key button
                    if controller.serverURL.isEmpty || controller.userToken.isEmpty {
                        Button(action: pasteFromClipboard) {
                            Text("📋 Вставить ключ из @open_deck_bot")
                                .font(.system(size: 16, weight: .bold))
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 16)
                                .background(Color.white)
                                .foregroundColor(.black)
                                .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                        }
                    } else {
                        // 2 Modes Selector
                        if hasBroadcastExtension {
                            VStack(spacing: 10) {
                                Picker("Режим", selection: $controller.scannerMode) {
                                    Text("👆 По кнопке ▶").tag("manual")
                                    Text("🤖 Авто-скан").tag("auto")
                                }
                                .pickerStyle(.segmented)

                                HStack(spacing: 6) {
                                    Circle()
                                        .fill(controller.isScreenCaptured ? Color.green : Color.gray)
                                        .frame(width: 7, height: 7)
                                    Text(
                                        controller.isScreenCaptured
                                            ? "Захват экрана активен"
                                            : (controller.scannerMode == "manual"
                                                ? "В бою просто жми ▶ по центру окошка"
                                                : "Сам ловит начало боя (⏸ в окошке = пауза)")
                                    )
                                    .font(.system(size: 12))
                                    .foregroundColor(Color(white: 0.65))
                                    Spacer()
                                }
                            }
                            .padding(14)
                            .background(Color(red: 18/255, green: 22/255, blue: 32/255))
                            .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                        }

                        // ONE Primary Action Button: starts capture (if needed) + opens floating PiP window!
                        Button(action: {
                            controller.primaryLaunchAction(
                                hasBroadcastExtension: hasBroadcastExtension,
                                triggerBroadcastPicker: { pickerTrigger.trigger() }
                            )
                        }) {
                            Text(
                                controller.isPiPActive
                                    ? "Закрыть окошко"
                                    : (hasBroadcastExtension && !controller.isScreenCaptured
                                        ? "🪟 Запустить окошко и сканер"
                                        : "🪟 Открыть плавающее окошко")
                            )
                            .font(.system(size: 17, weight: .bold))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 17)
                            .background(Color.white)
                            .foregroundColor(.black)
                            .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                        }

                        if hasBroadcastExtension && !controller.isScreenCaptured && !controller.isPiPActive {
                            Button(action: { controller.startPiPOnly() }) {
                                Text("Открыть без захвата (для 2 тапов по спинке)")
                                    .font(.system(size: 13, weight: .medium))
                                    .foregroundColor(Color(white: 0.52))
                                    .padding(.top, 2)
                            }
                        }
                    }

                    if let msg = pasteAlertText {
                        Text(msg)
                            .font(.system(size: 12, weight: .medium))
                            .foregroundColor(.green)
                            .multilineTextAlignment(.center)
                    }
                }
                .padding(.horizontal, 16)
                .padding(.bottom, 28)
            }
        }
        .alert(
            "Подтверди адрес сервера",
            isPresented: Binding(
                get: { controller.pendingConnection != nil },
                set: { if !$0 { controller.cancelPendingConnection() } }
            ),
            presenting: controller.pendingConnection
        ) { _ in
            Button("Подключиться", role: .destructive) {
                controller.confirmPendingConnection()
                pasteAlertText = "✅ Сервер подтверждён! Подключаюсь…"
            }
            Button("Отмена", role: .cancel) {
                controller.cancelPendingConnection()
                pasteAlertText = "Подключение отменено."
            }
        } message: { pending in
            Text("Приложение подключится к серверу:\n\(pending.server)\n\nПодтверждай только если получил эту ссылку лично в @open_deck_bot.")
        }
        .sheet(isPresented: $showSettingsSheet) {
            NavigationStack {
                Form {
                    Section("Быстрые действия") {
                        Button("📋 Вставить ключ из буфера обмена") {
                            pasteFromClipboard()
                            showSettingsSheet = false
                        }
                        Button("🧪 Отправить тестовый кадр в окошко") {
                            controller.sendTestFrame()
                            showSettingsSheet = false
                        }
                    }
                    Section("Подключение вручную") {
                        TextField("https://...", text: $manualServer)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                        TextField("Персональный токен", text: $manualToken)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                        Button("Сохранить и подключиться") {
                            controller.applyConnection(server: manualServer, token: manualToken)
                            showSettingsSheet = false
                        }
                    }
                }
                .navigationTitle("Настройки")
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Закрыть") { showSettingsSheet = false }
                    }
                }
            }
        }
    }

    private var hasBroadcastExtension: Bool {
        guard let pluginsURL = Bundle.main.builtInPlugInsURL,
              let contents = try? FileManager.default.contentsOfDirectory(atPath: pluginsURL.path) else {
            return false
        }
        return contents.contains { $0.hasSuffix(".appex") }
    }

    private func pasteFromClipboard() {
        guard let raw = UIPasteboard.general.string, !raw.isEmpty else {
            pasteAlertText = "Буфер обмена пуст — скопируй ключ в @open_deck_bot"
            return
        }
        if controller.requestConnectString(raw) {
            pasteAlertText = controller.pendingConnection != nil
                ? "Проверь и подтверди адрес сервера в окне."
                : "✅ Ключ обновлён! Подключаюсь к серверу…"
        } else {
            pasteAlertText = "Неверный или небезопасный адрес (в интернете нужен HTTPS). Скопируй ключ в @open_deck_bot."
        }
    }
}
