import Foundation
import SwiftUI

@MainActor
final class MonitorStore: ObservableObject {
    @Published var snapshot: DashboardSnapshot?
    @Published var isLoading = false
    @Published var errorMessage: String?

    private var projectId: String {
        (Bundle.main.object(forInfoDictionaryKey: "FirebaseProjectID") as? String) ?? "organic-engine-hub"
    }

    private var readKey: String {
        (Bundle.main.object(forInfoDictionaryKey: "FirebaseReadKey") as? String) ?? ""
    }

    /// Pull to refresh cancels its own task when the screen redraws, so the request runs in a separate one.
    func refresh() async {
        await Task { await load() }.value
    }

    private func load() async {
        isLoading = true
        errorMessage = nil
        defer { isLoading = false }

        do {
            guard !readKey.isEmpty else {
                throw NSError(domain: "OrganicEngine", code: 1, userInfo: [NSLocalizedDescriptionKey: "Missing FirebaseReadKey in app bundle"])
            }
            let url = URL(string: "https://firestore.googleapis.com/v1/projects/\(projectId)/databases/(default)/documents/organic_engine_feeds/\(readKey)")!
            var req = URLRequest(url: url)
            req.httpMethod = "GET"
            req.cachePolicy = .reloadIgnoringLocalCacheData

            let (data, response) = try await URLSession.shared.data(for: req)
            if let http = response as? HTTPURLResponse, !(200...299).contains(http.statusCode) {
                let body = String(data: data, encoding: .utf8) ?? ""
                throw NSError(domain: "Firestore", code: http.statusCode, userInfo: [NSLocalizedDescriptionKey: "Firestore HTTP \(http.statusCode): \(body)"])
            }
            let doc = (try JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
            if let decoded = FirestoreDecoder.decodeSnapshot(from: doc) {
                self.snapshot = decoded
            } else {
                self.errorMessage = "Could not decode Firestore snapshot."
            }
        } catch {
            self.errorMessage = error.localizedDescription
        }
    }
}
