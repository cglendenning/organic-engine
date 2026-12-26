import SwiftUI

/// What is working in other games, and one change for each of ours. Refreshed daily.
struct MarketCardView: View {
    @EnvironmentObject private var store: MonitorStore
    @State private var card: MarketCard?
    @State private var problem: String?
    @State private var hasLoaded = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                if let problem {
                    AlertBanner(title: "Could not load the report", message: problem, isError: true)
                }
                if let card {
                    content(card)
                        .padding(16)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(cardColor)
                        .clipShape(RoundedRectangle(cornerRadius: 12))
                } else if hasLoaded && problem == nil {
                    Text("The first report has not been made yet.").foregroundStyle(.secondary)
                } else if problem == nil {
                    ProgressView().frame(maxWidth: .infinity).padding(.top, 60)
                }
            }
            .padding()
        }
        .background(bgColor.ignoresSafeArea())
        .navigationTitle("Market report")
        .navigationBarTitleDisplayMode(.inline)
        .task { await load() }
        .refreshable { await Task { await load() }.value }
    }

    @ViewBuilder
    private func content(_ card: MarketCard) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 4) {
                Text("What's working in other games").font(.title3.bold())
                if !card.day.isEmpty {
                    Text(card.day).font(.caption).foregroundStyle(.secondary)
                }
                if !card.note.isEmpty {
                    Text(card.note).font(.subheadline).foregroundStyle(amberColor)
                }
            }
            ForEach(card.findings) { finding in
                VStack(alignment: .leading, spacing: 6) {
                    Text(finding.text).font(.subheadline)
                    MarketSources(sources: finding.sources)
                }
            }
            if !card.suggestions.isEmpty {
                Text("One change for each game").font(.title3.bold()).padding(.top, 6)
            }
            ForEach(card.suggestions) { suggestion in
                Divider()
                VStack(alignment: .leading, spacing: 6) {
                    Text(suggestion.name).font(.caption.bold()).foregroundStyle(accentTeal)
                    Text(suggestion.change).font(.headline)
                    Text(suggestion.reason).font(.subheadline).foregroundStyle(.secondary)
                    Text(suggestion.footnote).font(.caption).foregroundStyle(suggestion.isWeak ? amberColor : .secondary)
                    MarketSources(sources: suggestion.sources)
                }
            }
        }
    }

    private func load() async {
        do {
            card = try await store.marketCard()
            problem = nil
        } catch {
            problem = error.localizedDescription
        }
        hasLoaded = true
    }
}

private struct MarketSources: View {
    let sources: [MarketSource]

    var body: some View {
        if !sources.isEmpty {
            DisclosureGroup("Evidence (\(sources.count))") {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(sources) { source in
                        Link(source.label, destination: source.url).multilineTextAlignment(.leading)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.top, 6)
            }
            .font(.caption)
            .tint(accentTeal)
        }
    }
}
