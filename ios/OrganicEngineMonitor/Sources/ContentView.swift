import SwiftUI

let bgColor = Color(red: 11/255, green: 16/255, blue: 32/255)
let cardColor = Color(red: 19/255, green: 26/255, blue: 46/255)
let accentTeal = Color(red: 79/255, green: 209/255, blue: 197/255)
let amberColor = Color(red: 246/255, green: 173/255, blue: 85/255)
private let redColor = Color(red: 252/255, green: 129/255, blue: 129/255)
let greenColor = Color(red: 104/255, green: 211/255, blue: 145/255)

struct ContentView: View {
    @EnvironmentObject var store: MonitorStore

    var body: some View {
        TabView {
            OverviewTab()
                .tabItem { Label("Overview", systemImage: "gauge.with.dots.needle.67percent") }

            AppsTab()
                .tabItem { Label("Apps", systemImage: "square.grid.2x2.fill") }

            LearningTab()
                .tabItem { Label("Learning", systemImage: "brain.head.profile") }

            ActivityTab()
                .tabItem { Label("Activity", systemImage: "play.rectangle.on.rectangle.fill") }
        }
        .tint(accentTeal)
    }
}

private extension View {
    /// Pull down to refresh, with a line at the top saying what is being refreshed.
    func pullToRefresh(_ store: MonitorStore) -> some View {
        refreshable { await store.refresh(pulled: true) }
            .safeAreaInset(edge: .top, spacing: 0) {
                if let note = store.refreshNote {
                    HStack(spacing: 8) {
                        if note.spins { ProgressView().controlSize(.small) }
                        Text(note.text).font(.subheadline).multilineTextAlignment(.center)
                    }
                    .foregroundStyle(.secondary)
                    .padding(.horizontal)
                    .padding(.vertical, 8)
                    .frame(maxWidth: .infinity)
                    .background(bgColor)
                    .accessibilityElement(children: .combine)
                }
            }
            .animation(.default, value: store.refreshNote)
    }
}

// MARK: - Overview Tab

struct OverviewTab: View {
    @EnvironmentObject var store: MonitorStore
    @State private var showsMarketReport = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 16) {
                    if let err = store.errorMessage {
                        AlertBanner(title: "Sync Error", message: err, isError: true)
                    }

                    if let snap = store.snapshot {
                        if let volume = snap.volume {
                            VolumeConstraintPanel(volume: volume, measuredAt: snap.generatedAt)
                        }

                        if !store.bots.isEmpty {
                            GameplayBotsCard(bots: store.bots)
                        }

                        if snap.fleetPauseAll || !snap.fleetAlerts.isEmpty {
                            AlertBanner(
                                title: "Fleet Safety Brake Active",
                                message: snap.fleetPauseReason ?? snap.fleetAlerts.joined(separator: " • "),
                                isError: true
                            )
                        } else {
                            FleetHealthyBanner(generatedAt: snap.generatedAt)
                        }

                        LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 12) {
                            KpiCard(title: "Apps", value: "\(snap.apps.count + snap.appsInSetup.count)", subtitle: "\(snap.apps.count) posting")
                            KpiCard(title: "Total Views", value: formatNumber(snap.summary.totalViews), subtitle: "\(snap.summary.totalLikes) likes")
                            KpiCard(title: "Engagement", value: String(format: "%.1f%%", snap.summary.engagementRate * 100), subtitle: "likes + comments")
                            KpiCard(title: "Published", value: "\(snap.summary.totalPublished)", subtitle: "\(snap.summary.totalRemaining) clips left")
                        }

                        ForEach(snap.apps) { app in
                            AppSummaryCard(app: app)
                        }
                        ForEach(snap.appsInSetup) { app in
                            AppInSetupRow(app: app)
                                .padding(14)
                                .background(cardColor)
                                .clipShape(RoundedRectangle(cornerRadius: 14))
                        }
                    } else if store.isLoading {
                        ProgressView("Syncing from Firestore...")
                            .padding(.top, 60)
                    } else {
                        Text("Pull down to load Organic Engine status.")
                            .foregroundStyle(.secondary)
                            .padding(.top, 60)
                    }
                }
                .padding()
            }
            .background(bgColor.ignoresSafeArea())
            .navigationTitle("Organic Engine")
            .navigationDestination(isPresented: $showsMarketReport) { MarketCardView() }
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Menu {
                        Button("Market report") { showsMarketReport = true }
                    } label: {
                        Image(systemName: "line.3.horizontal")
                    }
                    .accessibilityLabel("Menu")
                }
            }
            .pullToRefresh(store)
        }
    }
}

// MARK: - Apps Tab

struct AppsTab: View {
    @EnvironmentObject var store: MonitorStore

    var body: some View {
        NavigationStack {
            List {
                if let snap = store.snapshot {
                    ForEach(snap.apps) { app in
                        NavigationLink(destination: AppDetailView(app: app)) {
                            HStack {
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(app.name).font(.headline)
                                    Text("\(app.views) views • \(app.stockRemaining) clips left • \(app.paceRate)/day")
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                                Spacer()
                                StatusPill(status: app.status)
                            }
                            .padding(.vertical, 4)
                        }
                        .listRowBackground(cardColor)
                    }
                    ForEach(snap.appsInSetup) { app in
                        AppInSetupRow(app: app)
                            .padding(.vertical, 4)
                            .listRowBackground(cardColor)
                    }
                }
            }
            .scrollContentBackground(.hidden)
            .background(bgColor.ignoresSafeArea())
            .navigationTitle("Registered Apps")
            .pullToRefresh(store)
        }
    }
}

struct AppDetailView: View {
    let app: AppSnapshot

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                HStack {
                    VStack(alignment: .leading) {
                        Text(app.name).font(.title2.bold())
                        Text("\(app.slug) • \(app.mediaMode)").font(.caption.monospaced()).foregroundStyle(.secondary)
                    }
                    Spacer()
                    StatusPill(status: app.status)
                }

                if let paused = app.pacePaused {
                    AlertBanner(title: "Posting Paused", message: paused, isError: true)
                }

                VStack(alignment: .leading, spacing: 10) {
                    Text("SAFETY & PACE").font(.caption.bold()).foregroundStyle(accentTeal)
                    DetailRow(label: "Channel Guard", value: app.channelId ?? "Not set")
                    DetailRow(label: "Lint Check", value: app.lintOk ? "Passing" : "\(app.lintErrors.count) errors")
                    DetailRow(label: "Repeat Policy", value: app.repeatPolicy)
                    DetailRow(label: "Daily Pace", value: app.adaptivePace ? "Adaptive \(app.paceRate)/\(app.paceCeiling) per day" : "Fixed \(app.youtubeDailyCap)/day")
                    DetailRow(label: "Today (UTC)", value: "\(app.youtubeTodayUtc) / \(app.youtubeDailyCap)")
                    DetailRow(label: "Queue Runway", value: "\(app.stockRunwayDays) days (\(app.stockRemaining)/\(app.stockTotal))")
                    DetailRow(label: "Retention Avg %", value: app.avgViewPct.map { String(format: "%.1f%%", $0) } ?? "Waiting (24–48h lag)")
                    DetailRow(label: "Attributed Installs", value: app.installsTotal.map { "\($0)" } ?? "Unknown (proxy active)")
                }
                .padding()
                .background(cardColor)
                .clipShape(RoundedRectangle(cornerRadius: 14))

                if !app.personas.isEmpty {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("AUDIENCE BREAKDOWN").font(.caption.bold()).foregroundStyle(accentTeal)
                        ForEach(app.personas) { p in
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(p.persona).font(.subheadline.bold())
                                    Text("Lang: \(p.language) • \(p.clipsLeft) clips left").font(.caption).foregroundStyle(.secondary)
                                }
                                Spacer()
                                VStack(alignment: .trailing, spacing: 2) {
                                    Text("\(p.views) views").font(.subheadline.monospaced())
                                    Text(p.avgViewPct.map { String(format: "Avg %.1f%%", $0) } ?? "Settling")
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                            }
                            Divider()
                        }
                    }
                    .padding()
                    .background(cardColor)
                    .clipShape(RoundedRectangle(cornerRadius: 14))
                }

                if !app.incidents.isEmpty {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("RECENT INCIDENTS").font(.caption.bold()).foregroundStyle(redColor)
                        ForEach(app.incidents) { inc in
                            VStack(alignment: .leading, spacing: 2) {
                                Text(inc.problem).font(.subheadline)
                                Text("\(inc.at) (at \(inc.rate)/day)").font(.caption).foregroundStyle(.secondary)
                            }
                            Divider()
                        }
                    }
                    .padding()
                    .background(cardColor)
                    .clipShape(RoundedRectangle(cornerRadius: 14))
                }
            }
            .padding()
        }
        .background(bgColor.ignoresSafeArea())
        .navigationTitle(app.name)
        .navigationBarTitleDisplayMode(.inline)
    }
}

// MARK: - Learning Tab

struct LearningTab: View {
    @EnvironmentObject var store: MonitorStore

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 16) {
                    if let snap = store.snapshot {
                        ForEach(snap.apps) { app in
                            VStack(alignment: .leading, spacing: 10) {
                                HStack {
                                    Text(app.name).font(.headline)
                                    Spacer()
                                    Text(app.learning.stage)
                                        .font(.caption.bold())
                                        .padding(.horizontal, 8)
                                        .padding(.vertical, 3)
                                        .background(accentTeal.opacity(0.2))
                                        .foregroundStyle(accentTeal)
                                        .clipShape(Capsule())
                                }

                                Text(app.leader).font(.subheadline.bold())
                                if let clip = app.bestClip {
                                    Text("Best clip: \(clip.title), \(clip.views) views").font(.subheadline)
                                    if let link = clip.url, let url = URL(string: link) {
                                        Link("Watch it", destination: url).font(.caption.bold()).foregroundStyle(accentTeal)
                                    }
                                }

                                Divider()

                                ForEach(app.styles) { style in
                                    HStack {
                                        VStack(alignment: .leading, spacing: 2) {
                                            Text(style.name).font(.subheadline)
                                            Text(style.countText).font(.caption).foregroundStyle(.secondary)
                                        }
                                        Spacer()
                                        Text(style.viewsText)
                                            .font(.subheadline)
                                            .foregroundStyle(style.viewCount == nil ? .secondary : .primary)
                                    }
                                }

                                Divider()

                                Text(app.learning.explanation).font(.caption).foregroundStyle(.secondary)
                                if let next = app.learning.nextScoreAt {
                                    Text("Next score: \(shortDate(next))").font(.caption.bold())
                                }
                            }
                            .padding()
                            .background(cardColor)
                            .clipShape(RoundedRectangle(cornerRadius: 14))
                        }
                    }
                }
                .padding()
            }
            .background(bgColor.ignoresSafeArea())
            .navigationTitle("Self-Learning")
            .pullToRefresh(store)
        }
    }
}

// MARK: - Activity Tab

struct ActivityTab: View {
    @EnvironmentObject var store: MonitorStore

    var body: some View {
        NavigationStack {
            List {
                if let snap = store.snapshot {
                    Section("Recent Publishes") {
                        ForEach(snap.recentPosts) { post in
                            VStack(alignment: .leading, spacing: 4) {
                                Text(post.title).font(.subheadline)
                                HStack {
                                    Text("\(post.appName) • \(post.target)").font(.caption).foregroundStyle(.secondary)
                                    Spacer()
                                    Text(post.viewsText).font(.caption.monospaced())
                                }
                                HStack(spacing: 16) {
                                    if let u = post.url, let url = URL(string: u) {
                                        Link("Open", destination: url).font(.caption).foregroundStyle(accentTeal)
                                    }
                                    if let s = post.studioUrl, let url = URL(string: s) {
                                        Link("Studio", destination: url).font(.caption).foregroundStyle(amberColor)
                                    }
                                }
                            }
                            .padding(.vertical, 2)
                            .listRowBackground(cardColor)
                        }
                    }

                    Section("Top Hooks") {
                        ForEach(snap.topPosts) { post in
                            VStack(alignment: .leading, spacing: 6) {
                                Text(post.title).font(.subheadline.bold())
                                HStack {
                                    Text("\(post.appName) • \(post.persona)").font(.caption).foregroundStyle(.secondary)
                                    Spacer()
                                    Text("\(post.views) views").font(.caption.bold().monospaced())
                                    if let pct = post.avgViewPct {
                                        Text(String(format: "• %.0f%%", pct)).font(.caption.monospaced()).foregroundStyle(accentTeal)
                                    }
                                }
                                HStack(spacing: 16) {
                                    if let u = post.url, let url = URL(string: u) {
                                        Link("Watch Short", destination: url).font(.caption.bold()).foregroundStyle(accentTeal)
                                    }
                                    if let s = post.studioUrl, let url = URL(string: s) {
                                        Link("YouTube Studio", destination: url).font(.caption.bold()).foregroundStyle(amberColor)
                                    }
                                }
                            }
                            .padding(.vertical, 4)
                            .listRowBackground(cardColor)
                        }
                    }
                }
            }
            .scrollContentBackground(.hidden)
            .background(bgColor.ignoresSafeArea())
            .navigationTitle("Activity")
            .pullToRefresh(store)
        }
    }
}

// MARK: - Reusable Components

struct VolumeConstraintPanel: View {
    let volume: VolumeConstraint
    let measuredAt: String

    private var tint: Color { volume.needsYou ? amberColor : greenColor }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Can we do more volume?").font(.caption.bold()).foregroundStyle(.secondary)
            Text(volume.title).font(.title3.bold())
            Text("\(volume.who): \(volume.detail)").font(.subheadline)
            Text("Evidence").font(.caption.bold()).foregroundStyle(.secondary)
            ForEach(volume.evidence) { fact in
                Text(fact.at.map { "\(fact.text) \(shortDate($0))." } ?? fact.text).font(.subheadline)
            }
            Text("Fix: \(volume.fix)").font(.subheadline.bold())
            Text("Now \(volume.postsPerDay) posts a day, built for \(volume.maxPostsPerDay). Measured \(shortDate(measuredAt)).")
                .font(.caption).foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(14)
        .background(cardColor)
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(tint, lineWidth: 2))
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }
}

struct FleetHealthyBanner: View {
    let generatedAt: String

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "checkmark.shield.fill").foregroundStyle(greenColor).font(.title3)
            VStack(alignment: .leading, spacing: 2) {
                Text("All Channels Healthy").font(.subheadline.bold())
                Text("Synced \(shortDate(generatedAt))").font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
        }
        .padding(12)
        .background(greenColor.opacity(0.12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(greenColor.opacity(0.35), lineWidth: 1))
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }
}

struct AlertBanner: View {
    let title: String
    let message: String
    let isError: Bool

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundStyle(isError ? redColor : amberColor)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.subheadline.bold())
                Text(message).font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
        }
        .padding(12)
        .background((isError ? redColor : amberColor).opacity(0.14))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke((isError ? redColor : amberColor).opacity(0.5), lineWidth: 1))
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }
}

struct KpiCard: View {
    let title: String
    let value: String
    let subtitle: String

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title.uppercased()).font(.caption2.bold()).foregroundStyle(.secondary)
            Text(value).font(.title2.bold())
            Text(subtitle).font(.caption).foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(14)
        .background(cardColor)
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }
}

struct AppSummaryCard: View {
    let app: AppSnapshot

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text(app.name).font(.headline)
                    Text("\(app.views) views • \(app.paceRate)/day • \(app.learning.stage)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                StatusPill(status: app.status)
            }

            let ratio = app.stockTotal > 0 ? Double(app.stockRemaining) / Double(app.stockTotal) : 0
            ProgressView(value: ratio)
                .tint(accentTeal)

            HStack {
                Text("\(app.stockRemaining)/\(app.stockTotal) clips left (\(String(format: "%.0f", app.stockRunwayDays))d runway)")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Spacer()
                if let nextId = app.nextPostId {
                    Text("Next: \(nextId)").font(.caption2.monospaced()).foregroundStyle(accentTeal).lineLimit(1)
                }
            }
        }
        .padding(14)
        .background(cardColor)
        .clipShape(RoundedRectangle(cornerRadius: 14))
    }
}

struct AppInSetupRow: View {
    let app: AppInSetup

    var body: some View {
        HStack {
            VStack(alignment: .leading, spacing: 4) {
                Text(app.name).font(.headline)
                Text("\(app.needs) \(app.clipsReady) clips ready.").font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            StatusPill(status: "not posting yet")
        }
    }
}

struct StatusPill: View {
    let status: String

    private var color: Color {
        switch status.lowercased() {
        case "healthy": return greenColor
        case "warning": return amberColor
        case "paused", "lint_error": return redColor
        default: return .secondary
        }
    }

    var body: some View {
        Text(status.uppercased())
            .font(.caption2.bold())
            .padding(.horizontal, 9)
            .padding(.vertical, 4)
            .background(color.opacity(0.18))
            .foregroundStyle(color)
            .clipShape(Capsule())
    }
}

struct DetailRow: View {
    let label: String
    let value: String

    var body: some View {
        HStack {
            Text(label).font(.caption).foregroundStyle(.secondary)
            Spacer()
            Text(value).font(.caption.monospaced()).multilineTextAlignment(.trailing)
        }
    }
}

private func formatNumber(_ n: Int) -> String {
    let formatter = NumberFormatter()
    formatter.numberStyle = .decimal
    return formatter.string(from: NSNumber(value: n)) ?? "\(n)"
}

func shortDate(_ iso: String) -> String {
    let parser = ISO8601DateFormatter()
    parser.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    if let dt = parser.date(from: iso) ?? ISO8601DateFormatter().date(from: iso) {
        let out = DateFormatter()
        out.dateStyle = .short
        out.timeStyle = .short
        return out.string(from: dt)
    }
    return iso
}
