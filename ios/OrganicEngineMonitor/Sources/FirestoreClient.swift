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
    @Published var clicks: DownloadClicks?
    @Published var earnings: Earnings?
    @Published var storeDownloads: StoreDownloads?
    @Published private(set) var storeDownloadsError: String?
    @Published private(set) var hasLoadedStoreDownloads = false
    @Published private(set) var totalViews: TotalViews?
    @Published private(set) var viewsError: String?
    private static let cachedDownloadsKey = "cachedStoreDownloadsDoc"

    init() {
        if let raw = UserDefaults.standard.data(forKey: Self.cachedDownloadsKey),
           let doc = (try? JSONSerialization.jsonObject(with: raw)) as? [String: Any],
           let decoded = FirestoreDecoder.decodeStoreDownloads(from: doc) {
            storeDownloads = decoded
        }
    }
    private var ledger = ClickLedger()
    @Published private(set) var postList = PostList()
    @Published private(set) var postsError: String?
    private var loadingPosts = false
    @Published private var newAppsFound = NewApps()
    @Published private var answers = UserDefaults.standard.dictionary(forKey: "newAppAnswers") as? [String: Bool] ?? [:]
    @Published private(set) var answerError: String?
    var newApps: NewApps { newAppsFound.after(answers) }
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

    private var youtube: YouTubeViews {
        YouTubeViews(key: (Bundle.main.object(forInfoDictionaryKey: "YouTubeKey") as? String) ?? "", bundleId: Bundle.main.bundleIdentifier ?? "")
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
        await Task { await load(recountViews: true) { self.refreshNote = RefreshNote(text: $0, spins: !pulled) } }.value
        let last = RefreshNote(text: errorMessage.map { "Could not refresh. \($0)" } ?? "Up to date", spins: false)
        refreshNote = last
        Task {
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            if refreshNote == last { refreshNote = nil }
        }
    }

    /// Fetches the next page of posts. `fromTop` starts the list again with fresh view counts.
    func loadPosts(fromTop: Bool = false) async {
        guard !loadingPosts, fromTop || postList.hasMore else { return }
        loadingPosts = true
        defer { loadingPosts = false }
        do {
            var list = fromTop ? PostList() : postList
            list.add(FirestoreDecoder.decodePostPage(from: try await document("\(readKey)-posts-\(list.pagesLoaded)") ?? [:]))
            postList = list
            postsError = nil
        } catch {
            postsError = error.localizedDescription
        }
    }

    private func load(recountViews: Bool = false, announce: (String) -> Void = { _ in }) async {
        isLoading = snapshot == nil
        defer { isLoading = false }

        do {
            guard !readKey.isEmpty else {
                throw NSError(domain: "OrganicEngine", code: 1, userInfo: [NSLocalizedDescriptionKey: "Missing FirebaseReadKey in app bundle"])
            }
            // Load store downloads independently so a hiccup in clicks/YouTube never blocks the Stores tab.
            await refreshStoreDownloads()
            announce("Refreshing download clicks and posts")
            guard let decoded = FirestoreDecoder.decodeSnapshot(from: try await document(readKey) ?? [:]) else {
                errorMessage = "Could not decode Firestore snapshot."
                return
            }
            snapshot = decoded
            let now = Date()
            ledger.add(try await clickCounts(from: ledger.firstDayToRead(now: now)))
            let totals = FirestoreDecoder.decodeClickTotals(from: try await document("\(readKey)-clicks") ?? [:])
            let names = Dictionary(uniqueKeysWithValues: decoded.apps.map { ($0.slug, $0.name) })
            clicks = ledger.summary(names: names, now: now, totals: totals)
            newAppsFound = FirestoreDecoder.decodeNewApps(from: try await document("\(readKey)-new-apps") ?? [:])
            earnings = FirestoreDecoder.decodeEarnings(from: try await document("\(readKey)-earnings") ?? [:])
            if recountViews || YouTubeViews.isDue(totalViews, now: now) {
                announce("Refreshing views from YouTube")
                await countViews()
            }
            announce("Refreshing gameplay bot activity")
            bots = FirestoreDecoder.decodeBots(from: try await document("\(readKey)-bot") ?? [:])
            errorMessage = nil
        } catch {
            self.errorMessage = error.localizedDescription
        }
    }

    private func refreshStoreDownloads() async {
        do {
            let doc = try await document("\(readKey)-downloads")
            if let doc, let decoded = FirestoreDecoder.decodeStoreDownloads(from: doc) {
                storeDownloads = decoded
                if let raw = try? JSONSerialization.data(withJSONObject: doc) {
                    UserDefaults.standard.set(raw, forKey: Self.cachedDownloadsKey)
                }
            }
            storeDownloadsError = nil
        } catch {
            storeDownloadsError = error.localizedDescription
        }
        hasLoadedStoreDownloads = true
    }

    private func countViews() async {
        do {
            let ids = FirestoreDecoder.decodeVideoIds(from: try await document("\(readKey)-videos") ?? [:])
            guard !ids.isEmpty else { return }
            totalViews = try await youtube.total(of: ids)
            viewsError = nil
        } catch {
            viewsError = error.localizedDescription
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

    /// Saves a yes or no to a new game where the engine reads it.
    func answer(_ app: NewApp, add: Bool) async {
        do {
            var req = URLRequest(url: URL(string: "https://firestore.googleapis.com/v1/\(documents)/organic_engine_feeds/\(readKey)/answers/\(app.slug)")!)
            req.httpMethod = "PATCH"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: ["fields": ["add": ["booleanValue": add]]])
            _ = try await json(req)
            answers[app.slug] = add
            UserDefaults.standard.set(answers, forKey: "newAppAnswers")
            answerError = nil
        } catch {
            answerError = "Your answer was not saved. \(error.localizedDescription)"
        }
    }

    /// One bot's page, or nil when it has not been written yet.
    func botDetail(_ slug: String) async throws -> BotDetail? {
        try await document("\(readKey)-bot-\(slug)").map(FirestoreDecoder.decodeBotDetail)
    }

    /// Today's market report, or nil before the first one is made.
    func marketCard() async throws -> MarketCard? {
        try await document("\(readKey)-market").map(FirestoreDecoder.decodeMarketCard)
    }

    /// The taps themselves, from `day` on, as the download page counts them.
    private func clickCounts(from day: String) async throws -> [String: Int] {
        let collection = "organic_engine_clicks"
        var req = URLRequest(url: URL(string: "https://firestore.googleapis.com/v1/\(documents):runQuery")!)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: ["structuredQuery": [
            "from": [["collectionId": collection]],
            "orderBy": [["field": ["fieldPath": "__name__"]]],
            "startAt": ["values": [["referenceValue": "\(documents)/\(collection)/\(day)"]], "before": true],
            "limit": 1000,
        ] as [String: Any]])
        return FirestoreDecoder.decodeCounts(from: try await json(req) as? [[String: Any]] ?? [])
    }

    private var documents: String { "projects/\(projectId)/databases/(default)/documents" }

    /// Returns nil when the document does not exist yet.
    private func document(_ name: String) async throws -> [String: Any]? {
        try await json(URLRequest(url: URL(string: "https://firestore.googleapis.com/v1/\(documents)/organic_engine_feeds/\(name)")!)) as? [String: Any]
    }

    /// The database's reply, or nil when there is nothing at that address.
    private func json(_ request: URLRequest) async throws -> Any? {
        var req = request
        req.cachePolicy = .reloadIgnoringLocalCacheData
        let (data, response) = try await URLSession.shared.data(for: req)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        if code == 404 { return nil }
        guard (200...299).contains(code) else {
            let body = String(data: data, encoding: .utf8) ?? ""
            throw NSError(domain: "Firestore", code: code, userInfo: [NSLocalizedDescriptionKey: "Firestore HTTP \(code): \(body)"])
        }
        return try JSONSerialization.jsonObject(with: data)
    }
}
