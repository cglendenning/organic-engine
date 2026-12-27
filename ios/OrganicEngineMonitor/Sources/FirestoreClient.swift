import Foundation
import SwiftUI

struct RefreshNote: Equatable {
    let text: String
    let spins: Bool
}

@MainActor
final class MonitorStore: ObservableObject {
    @Published var snapshot: DashboardSnapshot?
    @Published var bots: [BotStatus] = []
    /// Nil until the download page has been counting.
    @Published var clicks: DownloadClicks?
    @Published var isLoading = false
    @Published var errorMessage: String?
    /// What a refresh is doing right now, in words, and briefly how it ended.
    @Published private(set) var refreshNote: RefreshNote?

    private var projectId: String {
        (Bundle.main.object(forInfoDictionaryKey: "FirebaseProjectID") as? String) ?? "organic-engine-hub"
    }

    private var readKey: String {
        (Bundle.main.object(forInfoDictionaryKey: "FirebaseReadKey") as? String) ?? ""
    }

    /// Keeps the screen live while the app is open.
    func keepFresh() async {
        while !Task.isCancelled {
            await load()
            try? await Task.sleep(nanoseconds: 15_000_000_000)
        }
    }

    /// Refreshes and says what is being refreshed. Pulling down already shows a spinner, so the note adds one only otherwise.
    /// Pull to refresh cancels its own task when the screen redraws, so the request runs in a separate one.
    func refresh(pulled: Bool) async {
        await Task { await load { self.refreshNote = RefreshNote(text: $0, spins: !pulled) } }.value
        let last = RefreshNote(text: errorMessage.map { "Could not refresh. \($0)" } ?? "Up to date", spins: false)
        refreshNote = last
        Task {
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            if refreshNote == last { refreshNote = nil }
        }
    }

    private func load(announce: (String) -> Void = { _ in }) async {
        isLoading = snapshot == nil
        defer { isLoading = false }

        do {
            guard !readKey.isEmpty else {
                throw NSError(domain: "OrganicEngine", code: 1, userInfo: [NSLocalizedDescriptionKey: "Missing FirebaseReadKey in app bundle"])
            }
            announce("Refreshing download clicks and posts")
            clicks = try await document("\(readKey)-clicks").map(FirestoreDecoder.decodeClicks)
            guard let decoded = FirestoreDecoder.decodeSnapshot(from: try await document(readKey) ?? [:]) else {
                errorMessage = "Could not decode Firestore snapshot."
                return
            }
            snapshot = decoded
            announce("Refreshing gameplay bot activity")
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
