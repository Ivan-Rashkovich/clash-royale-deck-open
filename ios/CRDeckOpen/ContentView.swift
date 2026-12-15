import ReplayKit
import SwiftUI

struct SampleBufferViewRepresentable: UIViewRepresentable {
    let hostView: SampleBufferHostView

    func makeUIView(context: Context) -> SampleBufferHostView {
        hostView
    }

    func updateUIView(_ uiView: SampleBufferHostView, context: Context) {}
}

struct BroadcastPickerView: UIViewRepresentable {
    func makeUIView(context: Context) -> RPSystemBroadcastPickerView {
        let picker = RPSystemBroadcastPickerView(frame: CGRect(x: 0, y: 0, width: 52, height: 52))
        if let mainBundleID = Bundle.main.bundleIdentifier {
            picker.preferredExtension = mainBundleID + SharedConfig.broadcastBundleSuffix
        }
        picker.showsMicrophoneButton = false
        for subview in picker.subviews {
            if let btn = subview as? UIButton {
                btn.imageView?.tintColor = .white
            }
        }
        return picker
    }

    func updateUIView(_ uiView: RPSystemBroadcastPickerView, context: Context) {}
}

struct ContentView: View {
    @ObservedObject var controller: PiPDeckController
    @State private var showConnectSheet = false
    @State private var manualServer = ""
    @State private var manualToken = ""
    @State private var pasteAlertText: String?

    var body: some View {
        ZStack {
            Color(red: 8/255, green: 10/255, blue: 15/255)
                .ignoresSafeArea()

            ScrollView {
                VStack(spacing: 16) {
                    // Header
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
                                .font(.system(size: 12, weight: .bold))
                                .foregroundColor(controller.isConnected ? .green : .orange)
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(Color(red: 18/255, green: 22/255, blue: 32/255))
                        .clipShape(Capsule())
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

                    // Primary PiP Button
                    Button(action: { controller.togglePiP() }) {
                        Text(controller.isPiPActive ? "Закрыть плавающее окошко" : "🪟 Открыть плавающее окошко (PiP)")
                            .font(.system(size: 16, weight: .bold))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 16)
                            .background(Color.white)
                            .foregroundColor(.black)
                            .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                    }

                    // Native ReplayKit Scanner Card (included in Full build)
                    if hasBroadcastExtension {
                        VStack(spacing: 12) {
                            HStack(spacing: 12) {
                                BroadcastPickerView()
                                    .frame(width: 48, height: 48)
                                    .background(Color.red.opacity(0.9))
                                    .clipShape(Circle())
                                VStack(alignment: .leading, spacing: 3) {
                                    Text("Захват экрана (ReplayKit)")
                                        .font(.system(size: 15, weight: .bold))
                                        .foregroundColor(.white)
                                    Text("1 раз нажми красную кнопку → «Начать вещание»")
                                        .font(.system(size: 12))
                                        .foregroundColor(Color(white: 0.65))
                                }
                                Spacer()
                            }

                            Picker("Режим сканера", selection: $controller.scannerMode) {
                                Text("👆 По кнопке ▶ в окошке").tag("manual")
                                Text("🤖 Авто-скан").tag("auto")
                            }
                            .pickerStyle(.segmented)

                            Text(
                                controller.scannerMode == "manual"
                                    ? "Экономит батарею и не сканирует впустую: в начале боя просто нажми ▶ по центру плавающего окошка."
                                    : "Ловит начало боя сам (не закрывай окошком ник соперника). Кнопка ⏸ в окошке ставит на паузу."
                            )
                            .font(.system(size: 12))
                            .foregroundColor(Color(white: 0.65))
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .padding(14)
                        .background(Color(red: 18/255, green: 22/255, blue: 32/255))
                        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 14, style: .continuous)
                                .stroke(Color(red: 38/255, green: 46/255, blue: 66/255), lineWidth: 1)
                        )
                    }

                    // Quick Actions Row
                    HStack(spacing: 10) {
                        Button(action: pasteFromClipboard) {
                            Text("📋 Вставить ключ")
                                .font(.system(size: 14, weight: .semibold))
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 13)
                                .background(Color(red: 18/255, green: 22/255, blue: 32/255))
                                .foregroundColor(.white)
                                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                        }

                        Button(action: { controller.sendTestFrame() }) {
                            Text("🧪 Тест кадра")
                                .font(.system(size: 14, weight: .semibold))
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 13)
                                .background(Color(red: 18/255, green: 22/255, blue: 32/255))
                                .foregroundColor(.white)
                                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                        }
                    }

                    Button(action: {
                        manualServer = controller.serverURL
                        manualToken = controller.userToken
                        showConnectSheet = true
                    }) {
                        Text("⚙️ Настройки сервера вручную")
                            .font(.system(size: 13, weight: .medium))
                            .foregroundColor(Color(white: 0.55))
                            .padding(.top, 4)
                    }

                    if let msg = pasteAlertText {
                        Text(msg)
                            .font(.system(size: 12, weight: .medium))
                            .foregroundColor(.green)
                    }

                    // Short Guide
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Как пользоваться:")
                            .font(.system(size: 14, weight: .bold))
                            .foregroundColor(.white)
                        Text("1. В @open_deck_bot скопируй ключ и нажми «📋 Вставить ключ».")
                        Text("2. Включи вещание (красная кнопка) и нажми «🪟 Открыть плавающее окошко (PiP)».")
                        Text("3. В начале боя нажми ▶ по центру окошка — 8 карт соперника появятся через ~2 сек, а звук игры сохранится!")
                    }
                    .font(.system(size: 13))
                    .foregroundColor(Color(white: 0.65))
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(14)
                    .background(Color(red: 18/255, green: 22/255, blue: 32/255))
                    .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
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
        .sheet(isPresented: $showConnectSheet) {
            NavigationStack {
                Form {
                    Section("Подключение к серверу") {
                        TextField("http://192.168.1.158:8080", text: $manualServer)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                        TextField("Персональный токен", text: $manualToken)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                    }
                    Section {
                        Button("Сохранить и подключиться") {
                            controller.applyConnection(server: manualServer, token: manualToken)
                            showConnectSheet = false
                        }
                    }
                }
                .navigationTitle("Сервер")
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Закрыть") { showConnectSheet = false }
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
