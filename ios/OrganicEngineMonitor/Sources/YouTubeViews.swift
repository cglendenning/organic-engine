import Foundation

struct TotalViews: Equatable {
    let views: Int
    let checkedAt: Date
}

/// YouTube's own public view counts, asked for directly. The key works only for this app.
struct YouTubeViews {
    /// YouTube allows 10,000 questions a day, so the app asks by itself once a minute. Pulling down always asks.
    static let secondsBetweenChecks: TimeInterval = 60
    /// The most videos YouTube answers for at once.
    static let videosPerQuestion = 50

    let key: String
    let bundleId: String

    static func isDue(_ last: TotalViews?, now: Date) -> Bool {
        last.map { now.timeIntervalSince($0.checkedAt) >= secondsBetweenChecks } ?? true
    }

    static func questions(for ids: [String]) -> [[String]] {
        stride(from: 0, to: ids.count, by: videosPerQuestion).map { Array(ids[$0..<min($0 + videosPerQuestion, ids.count)]) }
    }

    /// YouTube writes counts as text and leaves out videos that were taken down.
    static func views(in reply: [String: Any]) -> Int {
        (reply["items"] as? [[String: Any]] ?? []).reduce(0) { sum, item in
            sum + (Int((item["statistics"] as? [String: Any])?["viewCount"] as? String ?? "") ?? 0)
        }
    }

    func total(of ids: [String]) async throws -> TotalViews {
        var views = 0
        for question in Self.questions(for: ids) {
            views += Self.views(in: try await ask(question))
        }
        return TotalViews(views: views, checkedAt: Date())
    }

    private func ask(_ ids: [String]) async throws -> [String: Any] {
        var address = URLComponents(string: "https://www.googleapis.com/youtube/v3/videos")!
        address.queryItems = [
            URLQueryItem(name: "part", value: "statistics"),
            URLQueryItem(name: "fields", value: "items(statistics/viewCount)"),
            URLQueryItem(name: "id", value: ids.joined(separator: ",")),
        ]
        var request = URLRequest(url: address.url!)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.setValue(key, forHTTPHeaderField: "X-Goog-Api-Key")
        request.setValue(bundleId, forHTTPHeaderField: "X-Ios-Bundle-Identifier")
        let (data, response) = try await URLSession.shared.data(for: request)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard code == 200, let reply = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw NSError(domain: "YouTube", code: code, userInfo: [NSLocalizedDescriptionKey: "YouTube did not give the views (HTTP \(code))."])
        }
        return reply
    }
}
