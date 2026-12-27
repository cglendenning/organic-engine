import SwiftUI

@main
struct OrganicEngineMonitorApp: App {
    @StateObject private var store = MonitorStore()
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(store)
                .preferredColorScheme(.dark)
                .task {
                    await store.keepFresh()
                }
                .onChange(of: scenePhase) { phase in
                    // Coming back to the app must not leave old numbers up until the next timed refresh.
                    if phase == .active && store.snapshot != nil {
                        Task { await store.refresh(pulled: false) }
                    }
                }
        }
    }
}
