import Foundation
import SwiftUI

@MainActor
final class MonitorStore: ObservableObject {
    @Published var snapshot: DashboardSnapshot?
    @Published var bots: [BotStatus] = []
    @Published var isLoading = false
    @Published var errorMessage: String?

    private var projectId: String {
        (Bundle.main.object(forInfoDictionaryKey: "FirebaseProjectID") as? String) ?? "organic-engine-hub"
    }

    private var readKey: String {
        (Bundle.main.object(forInfoDictionaryKey: "FirebaseReadKey") as? String) ?? ""
    }

    /// Keeps the screen live while the app is open.
    func keepFresh() async {
        while !Task.isCancelled {
            await refresh()
            try? await Task.sleep(nanoseconds: 15_000_000_000)
        }
    }

    /// Pull to refresh cancels its own task when the screen redraws, so the request runs in a separate one.
    func refresh() async {
        await Task { await load() }.value
    }

    private func load() async {
        isLoading = snapshot == nil
        defer { isLoading = false }

        do {
            guard !readKey.isEmpty else {
                throw NSError(domain: "OrganicEngine", code: 1, userInfo: [NSLocalizedDescriptionKey: "Missing FirebaseReadKey in app bundle"])
            }
            guard let decoded = FirestoreDecoder.decodeSnapshot(from: try await document(readKey) ?? [:]) else {
                errorMessage = "Could not decode Firestore snapshot."
                return
            }
            snapshot = decoded
            bots = FirestoreDecoder.decodeBots(from: try await document("\(readKey)-bot") ?? [:])
            errorMessage = nil
        } catch {
            self.errorMessage = error.localizedDescription
        }
    }

    /// GitHub serves clips as downloads, which the player cannot stream, so fetch the file first.
    func downloadClip(_ clip: BotClip, from url: URL) async throws -> URL {
        let file = FileManager.default.temporaryDirectory.appendingPathComponent("\(clip.id).mp4")
        if FileManager.default.fileExists(atPath: file.path) { return file }
        let (download, response) = try await URLSession.shared.download(from: url)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200...299).contains(code) else {
            throw NSError(domain: "Clip", code: code, userInfo: [NSLocalizedDescriptionKey: "The clip could not be downloaded (HTTP \(code))."])
        }
        try FileManager.default.moveItem(at: download, to: file)
        return file
    }

    /// One bot's page, or nil when it has not been written yet.
    func botDetail(_ slug: String) async throws -> BotDetail? {
        try await document("\(readKey)-bot-\(slug)").map(FirestoreDecoder.decodeBotDetail)
    }

    /// Today's market report, or nil before the first one is made.
    func marketCard() async throws -> MarketCard? {
        try await document("\(readKey)-market").map(FirestoreDecoder.decodeMarketCard)
    }

    /// Returns nil when the document does not exist yet.
    private func document(_ name: String) async throws -> [String: Any]? {
        let url = URL(string: "https://firestore.googleapis.com/v1/projects/\(projectId)/databases/(default)/documents/organic_engine_feeds/\(name)")!
        var req = URLRequest(url: url)
        req.cachePolicy = .reloadIgnoringLocalCacheData
        let (data, response) = try await URLSession.shared.data(for: req)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        if code == 404 { return nil }
        guard (200...299).contains(code) else {
            let body = String(data: data, encoding: .utf8) ?? ""
            throw NSError(domain: "Firestore", code: code, userInfo: [NSLocalizedDescriptionKey: "Firestore HTTP \(code): \(body)"])
        }
        return try JSONSerialization.jsonObject(with: data) as? [String: Any]
    }
}
