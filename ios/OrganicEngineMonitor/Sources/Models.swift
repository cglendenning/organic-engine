import Foundation

/// Every time and day in the app is Pacific, wherever the phone is.
enum Pacific {
    static let calendar: Calendar = {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "America/Los_Angeles")!
        return calendar
    }()

    /// The day as the download page writes it, such as "2026-12-27".
    static func day(_ moment: Date) -> String {
        let parts = calendar.dateComponents([.year, .month, .day], from: moment)
        return String(format: "%04d-%02d-%02d", parts.year!, parts.month!, parts.day!)
    }

    static func text(_ moment: Date, date: DateFormatter.Style, time: DateFormatter.Style) -> String {
        let writer = DateFormatter()
        writer.timeZone = calendar.timeZone
        writer.dateStyle = date
        writer.timeStyle = time
        return writer.string(from: moment)
    }
}

struct DashboardSnapshot: Identifiable {
    let id = "snapshot"
    let generatedAt: String
    let summary: SummaryMetrics
    let fleetAlerts: [String]
    let fleetPauseAll: Bool
    let fleetPauseReason: String?
    let volume: VolumeConstraint?
    let apps: [AppSnapshot]
    let appsInSetup: [AppInSetup]
    let topPosts: [PostMetric]
    let recentPosts: [RecentPost]
}

/// The one thing stopping the fleet from posting more, and how to fix it.
/// Taps on a download link in the last seven days, and in the seven before.
struct DownloadClicks {
    let thisWeek: Int
    let weekBefore: Int
    let apps: [ClickCount]
    /// Every click from YouTube since counting began, by game slug, to set beside its YouTube views.
    let allTime: [String: Int]
    let checkedAt: Date
}

/// What Unity LevelPlay estimates the ads earned in the last seven days, and in the seven before, in millionths of a dollar.
struct Earnings {
    let thisWeek: Int
    let weekBefore: Int
    let games: [GameEarnings]
    let measuredAt: String

    static func dollars(_ micros: Int) -> String {
        (Decimal(micros) / 1_000_000).formatted(.currency(code: "USD").locale(Locale(identifier: "en_US")))
    }

    /// A game's earnings beside its download clicks from the same week. Apps the engine does not promote have no clicks.
    static func text(_ game: GameEarnings, clicks: DownloadClicks?) -> String {
        guard let count = clicks?.apps.first(where: { $0.name == game.name })?.clicks else { return dollars(game.micros) }
        return "\(dollars(game.micros)) • \(count) \(count == 1 ? "click" : "clicks")"
    }
}

struct GameEarnings: Identifiable {
    var id: String { name }
    let name: String
    let micros: Int
}

/// Actual first-time downloads reported by Apple App Store Connect and Google Play (all traffic, organic + paid).
struct StoreDownloads {
    enum Window: String, CaseIterable, Identifiable {
        case week = "7 days"
        case month = "30 days"

        var id: String { rawValue }
    }

    let thisWeek: Int
    let weekBefore: Int
    let total30d: Int
    let iosThisWeek: Int?
    let iosWeekBefore: Int?
    let ios30d: Int?
    let androidThisWeek: Int?
    let androidWeekBefore: Int?
    let android30d: Int?
    let iosThrough: String?
    let androidThrough: String?
    let iosError: String?
    let androidError: String?
    let measuredAt: String
    let apps: [AppStoreDownloads]

    func total(for window: Window) -> Int {
        window == .week ? thisWeek : total30d
    }

    func iosTotal(for window: Window) -> Int? {
        window == .week ? iosThisWeek : ios30d
    }

    func androidTotal(for window: Window) -> Int? {
        window == .week ? androidThisWeek : android30d
    }

    func sortedApps(for window: Window) -> [AppStoreDownloads] {
        apps.sorted {
            let left = $0.total(for: window)
            let right = $1.total(for: window)
            return left == right ? $0.name < $1.name : left > right
        }
    }

    static func countText(_ count: Int?) -> String {
        count.map { $0.formatted() } ?? "—"
    }

    static func breakdownText(_ app: AppStoreDownloads, window: Window) -> String {
        "App Store \(countText(app.ios(for: window))) • Google Play \(countText(app.android(for: window)))"
    }
}

struct AppStoreDownloads: Identifiable {
    var id: String { slug }
    let slug: String
    let name: String
    let total7d: Int
    let weekBefore: Int
    let total30d: Int
    let ios7d: Int?
    let iosWeekBefore: Int?
    let ios30d: Int?
    let android7d: Int?
    let androidWeekBefore: Int?
    let android30d: Int?

    func total(for window: StoreDownloads.Window) -> Int {
        window == .week ? total7d : total30d
    }

    func ios(for window: StoreDownloads.Window) -> Int? {
        window == .week ? ios7d : ios30d
    }

    func android(for window: StoreDownloads.Window) -> Int? {
        window == .week ? android7d : android30d
    }
}

/// Each game's clicks from YouTube up to the end of a day, added up by the engine.
struct ClickTotals {
    var through = ""
    var games: [String: Int] = [:]
}

struct ClickCount: Identifiable {
    var id: String { name }
    let name: String
    let clicks: Int
}

/// Every count seen so far, by document name. The counts of past days no longer change, so only recent ones are read again.
struct ClickLedger {
    private var counts: [String: Int] = [:]

    /// The day to read from: two weeks back at first, then yesterday, in case a tap landed just before midnight.
    func firstDayToRead(now: Date) -> String {
        Self.day(now, back: counts.isEmpty ? 13 : 1)
    }

    mutating func add(_ latest: [String: Int]) {
        counts.merge(latest) { $1 }
    }

    /// The last seven days beside the seven before, by game, most clicks first.
    func summary(names: [String: String], now: Date, totals: ClickTotals = ClickTotals()) -> DownloadClicks {
        let (weekStart, start) = (Self.day(now, back: 6), Self.day(now, back: 13))
        var before = 0
        var games = names.mapValues { _ in 0 }
        var allTime = totals.games
        for (name, clicks) in counts {
            let parts = name.components(separatedBy: "__")
            guard parts.count == 4, names[parts[1]] != nil else { continue }
            if parts[0] > totals.through, parts[2] == "youtube" { allTime[parts[1], default: 0] += clicks }
            guard parts[0] >= start else { continue }
            if parts[0] < weekStart {
                before += clicks
            } else {
                games[parts[1], default: 0] += clicks
            }
        }
        return DownloadClicks(
            thisWeek: games.values.reduce(0, +), weekBefore: before,
            apps: games.map { ClickCount(name: names[$0.key] ?? $0.key, clicks: $0.value) }
                .sorted { $0.clicks == $1.clicks ? $0.name < $1.name : $0.clicks > $1.clicks },
            allTime: allTime, checkedAt: now)
    }

    private static func day(_ now: Date, back days: Int) -> String {
        Pacific.day(Pacific.calendar.date(byAdding: .day, value: -days, to: now)!)
    }
}

struct VolumeConstraint {
    let title: String
    let detail: String
    let fix: String
    let needsYou: Bool
    let appNames: [String]
    let postsPerDay: Int
    let maxPostsPerDay: Int
    let evidence: [Evidence]

    var who: String { appNames.count > 2 ? "\(appNames.count) games" : appNames.joined(separator: ", ") }
}

/// One measured fact, and the moment it is about when it has one.
struct Evidence: Identifiable {
    let id: Int
    let text: String
    let at: String?
}

/// A registered app that is not posting yet, and what it still needs.
/// A game in the stores that the engine does not know yet.
struct NewApp: Identifiable, Equatable {
    let slug: String
    let name: String

    var id: String { slug }
    var question: String { "I noticed a new app: \(name). Would you like me to add it?" }
}

struct NewApps {
    var questions: [NewApp] = []
    var adding: [String] = []

    /// Takes in answers the engine has not read yet, so a question is gone as soon as it is answered.
    func after(_ answers: [String: Bool]) -> NewApps {
        NewApps(questions: questions.filter { answers[$0.slug] == nil },
                adding: adding + questions.filter { answers[$0.slug] == true }.map(\.name))
    }
}

struct AppInSetup: Identifiable {
    let slug: String
    let name: String
    let needs: String
    let clipsReady: Int

    var id: String { slug }
}

/// What one app's gameplay bot is doing right now.
struct BotStatus: Identifiable {
    let slug: String
    let name: String
    let state: String
    let text: String
    let updatedAt: String
    let place: String
    let runURL: URL?

    var id: String { slug }
    var isInTrouble: Bool { state == "failed" }
}

/// Anything the app lists with its view count.
protocol ViewCounted {
    var viewCount: Int? { get }
}

extension Sequence where Element: ViewCounted {
    /// Most views first. Whatever has no count yet comes last, in the order it already had.
    func mostViewedFirst() -> [Element] {
        enumerated().sorted {
            let (left, right) = ($0.element.viewCount ?? -1, $1.element.viewCount ?? -1)
            return left == right ? $0.offset < $1.offset : left > right
        }.map(\.element)
    }
}

extension AppSnapshot: ViewCounted { var viewCount: Int? { views } }

extension AppSnapshot {
    /// Download clicks for every hundred views since clicks were counted. Too few views say nothing.
    func conversionText(clicks: Int) -> String {
        let needed = 100
        guard viewsSinceCounting >= needed else { return "\(viewsSinceCounting) of \(needed) new views needed for conversion" }
        return String(format: "%.2f%% conversion", 100 * Double(clicks) / Double(viewsSinceCounting))
    }
}
extension PersonaMetric: ViewCounted { var viewCount: Int? { views } }
extension PostMetric: ViewCounted { var viewCount: Int? { views } }
extension RecentPost: ViewCounted { var viewCount: Int? { views } }
extension BotClip: ViewCounted { var viewCount: Int? { views } }

/// One gameplay bot's page: its stock, recording runs and every clip it made.
struct BotDetail {
    let enabled: Bool
    let schedule: String
    let readyToPost: Int
    let clipsRecorded: Int
    let clipsPosted: Int
    let runs: [BotRun]
    let clips: [BotClip]
}

struct BotRun: Identifiable {
    let recordedAt: String
    let place: String
    let clips: Int
    let url: URL?

    var id: String { recordedAt }
}

struct BotClip: Identifiable {
    let id: String
    let title: String
    let recordedAt: String
    let postedAt: String?
    let views: Int?
    let youtubeURL: URL?
    let videoURL: URL?
}

/// The daily report on what other games are doing well.
struct MarketCard {
    let date: String
    let note: String
    let findings: [MarketFinding]
    let move: MarketMove?

    var day: String { MarketCard.readable(date) }

    static func readable(_ date: String) -> String {
        let parser = DateFormatter()
        parser.locale = Locale(identifier: "en_US_POSIX")
        parser.dateFormat = "yyyy-MM-dd"
        return parser.date(from: date)?.formatted(date: .abbreviated, time: .omitted) ?? date
    }
}

struct MarketFinding: Identifiable {
    let id: Int
    let text: String
    let sources: [MarketSource]
}

/// The single thing worth doing next: a new game, a change to one we have, or something else in the business.
struct MarketMove {
    let kind: String
    let game: String
    let constraint: String
    let diagnosis: String
    let headline: String
    let why: String
    let attributes: [MarketAttribute]
    let considered: [MarketOption]
    let proof: String
    let strength: String
    let since: String
    let sources: [MarketSource]

    var target: String {
        switch kind {
        case "new_game": return "Build a new game"
        case "change_game": return "Change \(game)"
        default: return "Do this"
        }
    }
    var partsTitle: String { kind == "new_game" ? "What it must have" : "How to do it" }
    var isWeak: Bool { strength == "weak" }
    var footnote: String { "\(strength.capitalized) evidence. Suggested \(MarketCard.readable(since))." }
}

struct MarketAttribute: Identifiable {
    let id: Int
    let name: String
    let build: String
    let seenIn: String
}

struct MarketOption: Identifiable {
    let id: Int
    let option: String
    let lost: String
}

struct MarketSource: Identifiable {
    let id: Int
    let label: String
    let url: URL
}

struct SummaryMetrics {
    let totalApps: Int
    let healthyApps: Int
    let attentionApps: Int
    let totalViews: Int
    let totalLikes: Int
    let totalComments: Int
    let engagementRate: Double
    let totalPublished: Int
    let totalRemaining: Int
}

struct AppSnapshot: Identifiable {
    var id: String { slug }
    let slug: String
    let name: String
    let status: String
    let statusReason: String?
    let mediaMode: String
    let lintOk: Bool
    let lintErrors: [String]
    let channelIdConfigured: Bool
    let channelId: String?
    let repeatPolicy: String
    let adaptivePace: Bool
    let paceRate: Int
    let paceCeiling: Int
    let pacePaused: String?
    let youtubeToday: Int
    let youtubeDailyCap: Int
    let stockTotal: Int
    let stockPublished: Int
    let stockRemaining: Int
    let stockHeldForStore: Int
    let stockRunwayDays: Double
    let stockByLanguage: [(String, Int)]
    let views: Int
    let viewsSinceCounting: Int
    let likes: Int
    let comments: Int
    let avgViewPct: Double?
    let retentionAvailable: Bool
    let installsTotal: Int?
    let nextPostId: String?
    let nextPostPersona: String?
    let learning: LearningSnapshot
    let personas: [PersonaMetric]
    let topPosts: [PostMetric]
    let recentPosts: [RecentPost]
    let incidents: [IncidentRecord]
}

struct LearningSnapshot {
    let policy: String
    let policyVersion: String
    let configuredObjective: String
    let activeObjective: String
    let usingProxy: Bool
    let modelType: String
    let armGranularity: String
    let eligiblePublicationCount: Int
    let dataCompleteness: Double
    let scoreAfterHours: Int
    let nextScoreAt: String?

    /// What the engine is doing now when it picks the next clip.
    var stage: String {
        guard policy == "thompson" else { return "Not learning" }
        return eligiblePublicationCount == 0 ? "Testing every style" : "Favoring winners"
    }

    var explanation: String {
        guard policy == "thompson" else { return "Clips are picked without learning from results." }
        let measure = usingProxy ? "views" : "installs"
        guard eligiblePublicationCount > 0 else {
            return "Every style is getting a turn. A clip is scored on its \(measure) \(scoreAfterHours) hours after it goes up. After the first score, the engine starts posting more of what wins."
        }
        return "Clips scored so far: \(eligiblePublicationCount), on their \(measure). Styles that score higher get more of the posts."
    }
}

struct PersonaMetric: Identifiable {
    var id: String { "\(language):\(persona)" }
    let language: String
    let persona: String
    let clipsPosted: Int
    let clipsLeft: Int
    let views: Int
    let likes: Int
    let avgViewPct: Double?
    let settledScore: Double?
}

/// How one style of clip is doing for one game.
struct StyleResult: Identifiable, ViewCounted {
    let id: String
    let name: String
    let posted: Int
    let waiting: Int
    /// Average views a clip, or nil when the style has not been tried.
    let viewCount: Int?

    var countText: String { "\(posted) posted, \(waiting) waiting" }
    var viewsText: String { viewCount.map { "\($0) views a clip" } ?? "Not tried yet" }
}

extension AppSnapshot {
    private static let fewestClipsToTrust = 3

    /// Every style of clip, best average first.
    var styles: [StyleResult] {
        let severalLanguages = Set(personas.map(\.language)).count > 1
        return personas.map { persona in
            let words = persona.persona.replacingOccurrences(of: "-", with: " ")
            let name = words.prefix(1).uppercased() + words.dropFirst()
            let language = Locale(identifier: "en_US").localizedString(forLanguageCode: persona.language)
            return StyleResult(
                id: persona.id,
                name: severalLanguages ? "\(name), \(language ?? persona.language)" : name,
                posted: persona.clipsPosted,
                waiting: persona.clipsLeft,
                viewCount: persona.clipsPosted > 0 ? persona.views / persona.clipsPosted : nil
            )
        }.mostViewedFirst()
    }

    /// The style in front right now, and whether that means much yet.
    var leader: String {
        guard let best = styles.first, best.viewCount != nil else { return "No clips posted yet" }
        let clips = best.posted == 1 ? "1 clip" : "\(best.posted) clips"
        let doubt = best.posted < Self.fewestClipsToTrust ? " Too few to be sure." : ""
        return "Ahead so far: \(best.name), \(best.viewsText) from \(clips).\(doubt)"
    }

    var bestClip: PostMetric? { topPosts.mostViewedFirst().first { $0.views > 0 } }
}

struct PostMetric: Identifiable {
    var id: String { "\(slug):\(postId)" }
    let slug: String
    let appName: String
    let postId: String
    let title: String
    let persona: String
    let views: Int
    let likes: Int
    let avgViewPct: Double?
    let scoreMultiplier: Double
    let url: String?
    let studioUrl: String?
}

struct RecentPost: Identifiable {
    var id: String { "\(slug):\(postId):\(publishedAt)" }
    let slug: String
    let appName: String
    let postId: String
    let title: String
    let target: String
    let publishedAt: String
    let views: Int?
    let avgViewPct: Double?
    let url: String?
    let studioUrl: String?

    var viewsText: String { views.map { "\($0.formatted()) views" } ?? "Views not counted yet" }
}

/// The posts loaded so far, most viewed first as the engine ranks them.
struct PostList {
    private(set) var posts: [RecentPost] = []
    private(set) var total = 0
    private(set) var pagesLoaded = 0
    private var ended = false

    var hasMore: Bool { pagesLoaded == 0 || (!ended && posts.count < total) }

    /// The ranking can move between two pages, so a post already listed is not listed twice.
    mutating func add(_ page: (total: Int, posts: [RecentPost])) {
        let known = Set(posts.map(\.id))
        posts += page.posts.filter { !known.contains($0.id) }
        total = page.total
        pagesLoaded += 1
        ended = page.posts.isEmpty
    }
}

struct IncidentRecord: Identifiable {
    var id: String { "\(at):\(problem)" }
    let at: String
    let rate: Int
    let problem: String
}

// MARK: - Firestore REST Document Decoder

enum FirestoreDecoder {
    static func unwrap(_ raw: Any?) -> Any? {
        guard let dict = raw as? [String: Any] else { return raw }
        if dict["nullValue"] != nil { return nil }
        if let v = dict["stringValue"] as? String { return v }
        if let v = dict["booleanValue"] as? Bool { return v }
        if let v = dict["integerValue"] as? String { return Int(v) ?? 0 }
        if let v = dict["integerValue"] as? Int { return v }
        if let v = dict["doubleValue"] as? Double { return v }
        if let v = dict["doubleValue"] as? NSNumber { return v.doubleValue }
        if let arr = dict["arrayValue"] as? [String: Any] {
            let values = arr["values"] as? [Any] ?? []
            return values.map { unwrap($0) as Any }
        }
        if let map = dict["mapValue"] as? [String: Any] {
            let fields = map["fields"] as? [String: Any] ?? [:]
            return unwrapFields(fields)
        }
        return nil
    }

    static func unwrapFields(_ fields: [String: Any]) -> [String: Any] {
        var out: [String: Any] = [:]
        for (k, v) in fields {
            if let decoded = unwrap(v) {
                out[k] = decoded
            }
        }
        return out
    }

    static func intVal(_ obj: [String: Any], _ key: String, default fallback: Int = 0) -> Int {
        if let i = obj[key] as? Int { return i }
        if let d = obj[key] as? Double { return Int(d) }
        if let s = obj[key] as? String, let i = Int(s) { return i }
        return fallback
    }

    static func optInt(_ obj: [String: Any], _ key: String) -> Int? {
        if let i = obj[key] as? Int { return i }
        if let d = obj[key] as? Double { return Int(d) }
        if let s = obj[key] as? String, let i = Int(s) { return i }
        return nil
    }

    static func dblVal(_ obj: [String: Any], _ key: String, default fallback: Double = 0.0) -> Double {
        if let d = obj[key] as? Double { return d }
        if let i = obj[key] as? Int { return Double(i) }
        if let s = obj[key] as? String, let d = Double(s) { return d }
        return fallback
    }

    static func optDbl(_ obj: [String: Any], _ key: String) -> Double? {
        if let d = obj[key] as? Double { return d }
        if let i = obj[key] as? Int { return Double(i) }
        if let s = obj[key] as? String, let d = Double(s) { return d }
        return nil
    }

    static func strVal(_ obj: [String: Any], _ key: String, default fallback: String = "") -> String {
        (obj[key] as? String) ?? fallback
    }

    static func optStr(_ obj: [String: Any], _ key: String) -> String? {
        guard let s = obj[key] as? String, !s.isEmpty else { return nil }
        return s
    }

    static func boolVal(_ obj: [String: Any], _ key: String, default fallback: Bool = false) -> Bool {
        (obj[key] as? Bool) ?? fallback
    }

    static func decodePostPage(from document: [String: Any]) -> (total: Int, posts: [RecentPost]) {
        let root = unwrapFields(document["fields"] as? [String: Any] ?? [:])
        let posts = (root["posts"] as? [Any] ?? []).compactMap { $0 as? [String: Any] }
        return (intVal(root, "total"), posts.map {
            decodeRecentPost($0, fallbackSlug: strVal($0, "slug"), fallbackApp: strVal($0, "app_name"))
        })
    }

    static func decodeVideoIds(from document: [String: Any]) -> [String] {
        unwrapFields(document["fields"] as? [String: Any] ?? [:])["ids"] as? [String] ?? []
    }

    static func decodeClickTotals(from document: [String: Any]) -> ClickTotals {
        let root = unwrapFields(document["fields"] as? [String: Any] ?? [:])
        return ClickTotals(through: strVal(root, "through"), games: root["totals"] as? [String: Int] ?? [:])
    }

    /// Nil until the engine has read Unity LevelPlay once.
    static func decodeEarnings(from document: [String: Any]) -> Earnings? {
        let root = unwrapFields(document["fields"] as? [String: Any] ?? [:])
        guard let games = root["apps"] as? [[String: Any]] else { return nil }
        return Earnings(
            thisWeek: intVal(root, "this_week"), weekBefore: intVal(root, "week_before"),
            games: games.map { GameEarnings(name: strVal($0, "name"), micros: intVal($0, "micros")) },
            measuredAt: strVal(root, "measured_at"))
    }

    /// Nil until the engine has read Apple App Store Connect or Google Play once.
    static func decodeStoreDownloads(from document: [String: Any]) -> StoreDownloads? {
        let root = unwrapFields(document["fields"] as? [String: Any] ?? [:])
        guard let rawApps = root["apps"] as? [[String: Any]] else { return nil }
        return StoreDownloads(
            thisWeek: intVal(root, "this_week"),
            weekBefore: intVal(root, "week_before"),
            total30d: intVal(root, "total_30d"),
            iosThisWeek: optInt(root, "ios_this_week"),
            iosWeekBefore: optInt(root, "ios_week_before"),
            ios30d: optInt(root, "ios_30d"),
            androidThisWeek: optInt(root, "android_this_week"),
            androidWeekBefore: optInt(root, "android_week_before"),
            android30d: optInt(root, "android_30d"),
            iosThrough: optStr(root, "ios_through"),
            androidThrough: optStr(root, "android_through"),
            iosError: optStr(root, "ios_error"),
            androidError: optStr(root, "android_error"),
            measuredAt: strVal(root, "measured_at"),
            apps: rawApps.map {
                AppStoreDownloads(
                    slug: strVal($0, "slug"),
                    name: strVal($0, "name"),
                    total7d: intVal($0, "total"),
                    weekBefore: intVal($0, "week_before"),
                    total30d: intVal($0, "total_30d"),
                    ios7d: optInt($0, "ios"),
                    iosWeekBefore: optInt($0, "ios_week_before"),
                    ios30d: optInt($0, "ios_30d"),
                    android7d: optInt($0, "android"),
                    androidWeekBefore: optInt($0, "android_week_before"),
                    android30d: optInt($0, "android_30d")
                )
            }
        )
    }

    /// A database query's reply: each count by its document name, such as "2026-12-27__tread-shred__youtube__ios".
    static func decodeCounts(from reply: [[String: Any]]) -> [String: Int] {
        reply.compactMap { $0["document"] as? [String: Any] }.reduce(into: [:]) { counts, document in
            guard let name = (document["name"] as? String)?.split(separator: "/").last else { return }
            counts[String(name)] = intVal(unwrapFields(document["fields"] as? [String: Any] ?? [:]), "n")
        }
    }

    static func decodeNewApps(from document: [String: Any]) -> NewApps {
        let root = unwrapFields(document["fields"] as? [String: Any] ?? [:])
        let questions = (root["questions"] as? [Any] ?? []).compactMap { $0 as? [String: Any] }
        return NewApps(questions: questions.map { NewApp(slug: strVal($0, "slug"), name: strVal($0, "name")) },
                       adding: (root["adding"] as? [Any] ?? []).compactMap { $0 as? String })
    }

    static func decodeBots(from document: [String: Any]) -> [BotStatus] {
        let bots = unwrapFields(document["fields"] as? [String: Any] ?? [:])
        let statuses: [BotStatus] = bots.keys.sorted().compactMap { slug in
            guard let bot = bots[slug] as? [String: Any] else { return nil }
            return BotStatus(
                slug: slug,
                name: strVal(bot, "name", default: slug),
                state: strVal(bot, "state"),
                text: strVal(bot, "text"),
                updatedAt: strVal(bot, "updated_at"),
                place: strVal(bot, "where"),
                runURL: url(bot, "run_url")
            )
        }
        // The dates are all written the same way in UTC, so they sort as text.
        return statuses.sorted { $0.updatedAt > $1.updatedAt }
    }

    static func decodeBotDetail(from document: [String: Any]) -> BotDetail {
        let root = unwrapFields(document["fields"] as? [String: Any] ?? [:])
        let runs = (root["runs"] as? [Any] ?? []).compactMap { $0 as? [String: Any] }
        let clips = (root["clips"] as? [Any] ?? []).compactMap { $0 as? [String: Any] }
        return BotDetail(
            enabled: boolVal(root, "enabled", default: true),
            schedule: strVal(root, "schedule"),
            readyToPost: intVal(root, "ready_to_post"),
            clipsRecorded: intVal(root, "clips_recorded"),
            clipsPosted: intVal(root, "clips_posted"),
            runs: runs.map {
                BotRun(
                    recordedAt: strVal($0, "recorded_at"),
                    place: strVal($0, "where"),
                    clips: intVal($0, "clips"),
                    url: url($0, "run_url")
                )
            },
            clips: clips.map {
                BotClip(
                    id: strVal($0, "id"),
                    title: strVal($0, "title"),
                    recordedAt: strVal($0, "recorded_at"),
                    postedAt: optStr($0, "posted_at"),
                    views: optInt($0, "views"),
                    youtubeURL: url($0, "url"),
                    videoURL: url($0, "video_url")
                )
            }.mostViewedFirst()
        )
    }

    static func decodeMarketCard(from document: [String: Any]) -> MarketCard {
        let root = unwrapFields(document["fields"] as? [String: Any] ?? [:])
        func items(_ obj: [String: Any], _ key: String) -> [[String: Any]] {
            (obj[key] as? [Any] ?? []).compactMap { $0 as? [String: Any] }
        }
        func sources(_ obj: [String: Any]) -> [MarketSource] {
            items(obj, "sources").enumerated().compactMap { index, item in
                url(item, "url").map { MarketSource(id: index, label: strVal(item, "label"), url: $0) }
            }
        }
        return MarketCard(
            date: strVal(root, "date"),
            note: strVal(root, "note"),
            findings: items(root, "findings").enumerated().map { index, item in
                MarketFinding(id: index, text: strVal(item, "text"), sources: sources(item))
            },
            move: (root["move"] as? [String: Any]).map { move in
                MarketMove(
                    kind: strVal(move, "kind"),
                    game: strVal(move, "game"),
                    constraint: strVal(move, "constraint"),
                    diagnosis: strVal(move, "diagnosis"),
                    headline: strVal(move, "headline"),
                    why: strVal(move, "why"),
                    attributes: items(move, "attributes").enumerated().map { index, item in
                        MarketAttribute(id: index, name: strVal(item, "name"), build: strVal(item, "build"), seenIn: strVal(item, "seen_in"))
                    },
                    considered: items(move, "considered").enumerated().map { index, item in
                        MarketOption(id: index, option: strVal(item, "option"), lost: strVal(item, "lost"))
                    },
                    proof: strVal(move, "proof"),
                    strength: strVal(move, "strength"),
                    since: strVal(move, "since"),
                    sources: sources(move)
                )
            }
        )
    }

    private static func url(_ obj: [String: Any], _ key: String) -> URL? {
        optStr(obj, key).flatMap(URL.init(string:))
    }

    static func decodeSnapshot(from document: [String: Any]) -> DashboardSnapshot? {
        guard let rawFields = document["fields"] as? [String: Any] else { return nil }
        let root = unwrapFields(rawFields)
        let summaryObj = root["summary"] as? [String: Any] ?? [:]
        let fleetObj = root["fleet"] as? [String: Any] ?? [:]
        let fleetStateObj = fleetObj["state"] as? [String: Any] ?? [:]
        let alerts = (fleetObj["alerts"] as? [Any])?.compactMap { $0 as? String } ?? []

        let summary = SummaryMetrics(
            totalApps: intVal(summaryObj, "total_apps"),
            healthyApps: intVal(summaryObj, "healthy_apps"),
            attentionApps: intVal(summaryObj, "attention_apps"),
            totalViews: intVal(summaryObj, "total_views"),
            totalLikes: intVal(summaryObj, "total_likes"),
            totalComments: intVal(summaryObj, "total_comments"),
            engagementRate: dblVal(summaryObj, "engagement_rate"),
            totalPublished: intVal(summaryObj, "total_published"),
            totalRemaining: intVal(summaryObj, "total_remaining")
        )

        let rawApps = root["apps"] as? [Any] ?? []
        let apps: [AppSnapshot] = rawApps.compactMap { item in
            guard let a = item as? [String: Any] else { return nil }
            let slug = strVal(a, "slug")
            let name = strVal(a, "name", default: slug)
            let lint = a["lint"] as? [String: Any] ?? [:]
            let safety = a["safety"] as? [String: Any] ?? [:]
            let pace = a["pace"] as? [String: Any] ?? [:]
            let stock = a["stock"] as? [String: Any] ?? [:]
            let perf = a["performance"] as? [String: Any] ?? [:]
            let learn = a["learning"] as? [String: Any] ?? [:]
            let nextPost = a["next_post"] as? [String: Any]

            let langMap = stock["by_language"] as? [String: Any] ?? [:]
            let stockByLang = langMap.keys.sorted().map { k in (k, intVal(langMap, k)) }

            let learningSnap = LearningSnapshot(
                policy: strVal(learn, "policy", default: "legacy"),
                policyVersion: strVal(learn, "policy_version"),
                configuredObjective: strVal(learn, "configured_objective", default: "downloads"),
                activeObjective: strVal(learn, "active_objective", default: "views"),
                usingProxy: boolVal(learn, "using_proxy", default: true),
                modelType: strVal(learn, "model_type", default: "log_nig"),
                armGranularity: strVal(learn, "arm_granularity", default: "archetype"),
                eligiblePublicationCount: intVal(learn, "eligible_publication_count"),
                dataCompleteness: dblVal(learn, "data_completeness"),
                scoreAfterHours: intVal(learn, "score_after_hours", default: 24),
                nextScoreAt: optStr(learn, "next_score_at")
            )

            let personas: [PersonaMetric] = (a["personas"] as? [Any] ?? []).compactMap { p in
                guard let m = p as? [String: Any] else { return nil }
                return PersonaMetric(
                    language: strVal(m, "language", default: "-"),
                    persona: strVal(m, "persona", default: "default"),
                    clipsPosted: intVal(m, "videos"),
                    clipsLeft: intVal(m, "clips_left"),
                    views: intVal(m, "views"),
                    likes: intVal(m, "likes"),
                    avgViewPct: optDbl(m, "avg_view_pct"),
                    settledScore: optDbl(m, "settled_score")
                )
            }

            let appTop: [PostMetric] = (a["top_posts"] as? [Any] ?? []).compactMap { p in
                guard let m = p as? [String: Any] else { return nil }
                return decodePostMetric(m, fallbackSlug: slug, fallbackApp: name)
            }

            let appRecent: [RecentPost] = (a["recent_posts"] as? [Any] ?? []).compactMap { p in
                guard let m = p as? [String: Any] else { return nil }
                return decodeRecentPost(m, fallbackSlug: slug, fallbackApp: name)
            }

            let incidents: [IncidentRecord] = (a["incidents"] as? [Any] ?? []).compactMap { inc in
                guard let m = inc as? [String: Any] else { return nil }
                return IncidentRecord(
                    at: strVal(m, "at"),
                    rate: intVal(m, "rate"),
                    problem: strVal(m, "problem")
                )
            }

            return AppSnapshot(
                slug: slug,
                name: name,
                status: strVal(a, "status", default: "unknown"),
                statusReason: optStr(a, "status_reason"),
                mediaMode: strVal(a, "media_mode", default: "unknown"),
                lintOk: boolVal(lint, "ok", default: true),
                lintErrors: (lint["errors"] as? [Any])?.compactMap { $0 as? String } ?? [],
                channelIdConfigured: boolVal(safety, "channel_id_configured"),
                channelId: optStr(safety, "channel_id"),
                repeatPolicy: strVal(safety, "repeat_policy", default: "never"),
                adaptivePace: boolVal(pace, "adaptive"),
                paceRate: intVal(pace, "rate"),
                paceCeiling: intVal(pace, "ceiling"),
                pacePaused: optStr(pace, "paused"),
                youtubeToday: intVal(pace, "youtube_today"),
                youtubeDailyCap: intVal(pace, "youtube_daily_cap"),
                stockTotal: intVal(stock, "total"),
                stockPublished: intVal(stock, "published"),
                stockRemaining: intVal(stock, "remaining_total"),
                stockHeldForStore: intVal(stock, "held_for_store"),
                stockRunwayDays: dblVal(stock, "runway_days"),
                stockByLanguage: stockByLang,
                views: intVal(perf, "views"),
                viewsSinceCounting: intVal(perf, "views_since_counting"),
                likes: intVal(perf, "likes"),
                comments: intVal(perf, "comments"),
                avgViewPct: optDbl(perf, "avg_view_pct"),
                retentionAvailable: boolVal(perf, "retention_available"),
                installsTotal: optInt(perf, "installs_total"),
                nextPostId: nextPost.flatMap { optStr($0, "id") },
                nextPostPersona: nextPost.flatMap { optStr($0, "persona") },
                learning: learningSnap,
                personas: personas.mostViewedFirst(),
                topPosts: appTop,
                recentPosts: appRecent,
                incidents: incidents
            )
        }

        let topPosts: [PostMetric] = (root["top_posts"] as? [Any] ?? []).compactMap { item in
            guard let m = item as? [String: Any] else { return nil }
            return decodePostMetric(m, fallbackSlug: strVal(m, "slug"), fallbackApp: strVal(m, "app_name"))
        }

        let recentPosts: [RecentPost] = (root["recent_posts"] as? [Any] ?? []).compactMap { item in
            guard let m = item as? [String: Any] else { return nil }
            return decodeRecentPost(m, fallbackSlug: strVal(m, "slug"), fallbackApp: strVal(m, "app_name"))
        }

        let volume: VolumeConstraint? = (root["volume"] as? [String: Any]).map { v in
            VolumeConstraint(
                title: strVal(v, "title"),
                detail: strVal(v, "detail"),
                fix: strVal(v, "fix"),
                needsYou: boolVal(v, "needs_you", default: true),
                appNames: (v["apps"] as? [Any] ?? []).compactMap { $0 as? String },
                postsPerDay: intVal(v, "posts_per_day"),
                maxPostsPerDay: intVal(v, "max_posts_per_day"),
                evidence: (v["evidence"] as? [Any] ?? []).compactMap { $0 as? [String: Any] }.enumerated().map {
                    Evidence(id: $0.offset, text: strVal($0.element, "text"), at: optStr($0.element, "at"))
                }
            )
        }

        return DashboardSnapshot(
            generatedAt: strVal(root, "generated_at"),
            summary: summary,
            fleetAlerts: alerts,
            fleetPauseAll: boolVal(fleetStateObj, "pause_all"),
            fleetPauseReason: optStr(fleetStateObj, "pause_reason"),
            volume: volume,
            apps: apps.mostViewedFirst(),
            appsInSetup: (root["apps_in_setup"] as? [Any] ?? []).compactMap { $0 as? [String: Any] }.map {
                AppInSetup(
                    slug: strVal($0, "slug"),
                    name: strVal($0, "name"),
                    needs: strVal($0, "needs"),
                    clipsReady: intVal($0, "clips_ready")
                )
            },
            topPosts: topPosts.mostViewedFirst(),
            recentPosts: recentPosts.mostViewedFirst()
        )
    }

    private static func decodePostMetric(_ m: [String: Any], fallbackSlug: String, fallbackApp: String) -> PostMetric {
        PostMetric(
            slug: strVal(m, "slug", default: fallbackSlug),
            appName: strVal(m, "app_name", default: fallbackApp),
            postId: strVal(m, "post_id"),
            title: strVal(m, "title"),
            persona: strVal(m, "persona", default: "-"),
            views: intVal(m, "views"),
            likes: intVal(m, "likes"),
            avgViewPct: optDbl(m, "avg_view_pct"),
            scoreMultiplier: dblVal(m, "score_multiplier", default: 1.0),
            url: optStr(m, "url"),
            studioUrl: optStr(m, "studio_url")
        )
    }

    private static func decodeRecentPost(_ m: [String: Any], fallbackSlug: String, fallbackApp: String) -> RecentPost {
        RecentPost(
            slug: strVal(m, "slug", default: fallbackSlug),
            appName: strVal(m, "app_name", default: fallbackApp),
            postId: strVal(m, "post_id"),
            title: strVal(m, "title"),
            target: strVal(m, "target"),
            publishedAt: strVal(m, "published_at"),
            views: optInt(m, "views"),
            avgViewPct: optDbl(m, "avg_view_pct"),
            url: optStr(m, "url"),
            studioUrl: optStr(m, "studio_url")
        )
    }
}
