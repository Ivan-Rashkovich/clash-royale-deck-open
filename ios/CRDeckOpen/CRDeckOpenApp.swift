import SwiftUI

@main
struct CRDeckOpenApp: App {
    @StateObject private var controller = PiPDeckController()

    var body: some Scene {
        WindowGroup {
            ContentView(controller: controller)
                .preferredColorScheme(.dark)
                .onOpenURL { url in
                    _ = controller.requestConnectString(url.absoluteString)
                }
        }
    }
}
