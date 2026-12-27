import SwiftUI

/// What is working in other games, and the one move worth making next. Refreshed daily.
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
            if let move = card.move {
                Divider().padding(.vertical, 4)
                MarketMoveView(move: move)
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

private struct MarketMoveView: View {
    let move: MarketMove

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("The one thing to do").font(.title3.bold())
            VStack(alignment: .leading, spacing: 6) {
                Text("What's holding you back: \(move.constraint)").font(.caption.bold()).foregroundStyle(amberColor)
                Text(move.diagnosis).font(.subheadline)
                Text(move.target).font(.caption.bold()).foregroundStyle(accentTeal).padding(.top, 6)
                Text(move.headline).font(.headline)
                Text(move.why).font(.subheadline).foregroundStyle(.secondary)
                Text(move.footnote).font(.caption).foregroundStyle(move.isWeak ? amberColor : .secondary)
            }
            Text(move.partsTitle).font(.headline).padding(.top, 4)
            ForEach(move.attributes) { attribute in
                VStack(alignment: .leading, spacing: 3) {
                    Text(attribute.name).font(.caption.bold()).foregroundStyle(accentTeal)
                    Text(attribute.build).font(.subheadline)
                    Text("Working in: \(attribute.seenIn)").font(.caption).foregroundStyle(.secondary)
                }
            }
            Text("Prove it first").font(.headline).padding(.top, 4)
            Text(move.proof).font(.subheadline)
            DisclosureGroup("What else was considered") {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(move.considered) { other in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(other.option).font(.caption.bold())
                            Text(other.lost).font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.top, 6)
            }
            .font(.caption)
            .tint(accentTeal)
            MarketSources(sources: move.sources)
        }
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
