import SwiftUI

@main
struct OrganicEngineMonitorApp: App {
    @StateObject private var store = MonitorStore()

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(store)
                .preferredColorScheme(.dark)
                .task {
                    await store.keepFresh()
                }
        }
    }
}
