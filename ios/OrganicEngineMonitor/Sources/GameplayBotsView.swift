import AVKit
import SwiftUI

struct GameplayBotsCard: View {
    let bots: [BotStatus]

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Gameplay bots").font(.title3.bold())
            ForEach(bots) { bot in
                Divider()
                NavigationLink(destination: BotDetailView(slug: bot.slug)) {
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(bot.name).font(.subheadline.bold())
                            BotStatusText(bot: bot)
                        }
                        Spacer()
                        Image(systemName: "chevron.right").font(.caption.bold()).foregroundStyle(.secondary)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(14)
        .background(cardColor)
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }
}

private struct BotStatusText: View {
    let bot: BotStatus

    var body: some View {
        Text(bot.text).font(.subheadline).foregroundStyle(bot.isInTrouble ? amberColor : .primary)
        Text(shortDate(bot.updatedAt)).font(.caption).foregroundStyle(.secondary)
    }
}

struct BotDetailView: View {
    let slug: String

    @EnvironmentObject private var store: MonitorStore
    @State private var detail: BotDetail?
    @State private var problem: String?
    @State private var playing: BotClip?

    private var bot: BotStatus? { store.bots.first { $0.slug == slug } }

    var body: some View {
        List {
            if let problem {
                AlertBanner(title: "Could not load this bot", message: problem, isError: true)
                    .listRowBackground(Color.clear)
            }
            if let bot {
                Section("Right now") {
                    VStack(alignment: .leading, spacing: 4) {
                        BotStatusText(bot: bot)
                    }
                    if !bot.place.isEmpty {
                        LabeledContent("Where", value: bot.place)
                    }
                    if let url = bot.runURL {
                        Link("Open the live log on GitHub", destination: url).foregroundStyle(accentTeal)
                    }
                }
                .listRowBackground(cardColor)
            }
            if let detail {
                Section {
                    LabeledContent("Clips ready to post", value: "\(detail.readyToPost)")
                    LabeledContent("Recorded by the bot", value: "\(detail.clipsRecorded)")
                    LabeledContent("Bot clips posted", value: "\(detail.clipsPosted)")
                } header: {
                    Text("Stock")
                } footer: {
                    Text(detail.enabled ? detail.schedule : "Posting is switched off for this game until its channel is connected.")
                }
                .listRowBackground(cardColor)

                Section("Recording runs") {
                    if detail.runs.isEmpty { Text("None yet").foregroundStyle(.secondary) }
                    ForEach(detail.runs) { run in
                        VStack(alignment: .leading, spacing: 4) {
                            Text("\(run.clips) clips").font(.subheadline.bold())
                            Text(shortDate(run.recordedAt)).font(.caption).foregroundStyle(.secondary)
                            Text(run.place).font(.caption).foregroundStyle(.secondary)
                            if let url = run.url {
                                Link("Open log", destination: url).font(.caption.bold()).foregroundStyle(accentTeal)
                            }
                        }
                    }
                }
                .listRowBackground(cardColor)

                Section("Every clip") {
                    if detail.clips.isEmpty { Text("None yet").foregroundStyle(.secondary) }
                    ForEach(detail.clips) { clip in
                        BotClipRow(clip: clip) { playing = clip }
                    }
                }
                .listRowBackground(cardColor)
            } else if problem == nil {
                ProgressView().listRowBackground(Color.clear)
            }
        }
        .scrollContentBackground(.hidden)
        .background(bgColor.ignoresSafeArea())
        .navigationTitle(bot?.name ?? slug)
        .navigationBarTitleDisplayMode(.inline)
        .sheet(item: $playing) { ClipPlayer(clip: $0) }
        .task { await load() }
        // The clip list changes when the bot reports something new.
        .onChange(of: bot?.updatedAt) { _ in Task { await load() } }
        .refreshable { await Task { await load() }.value }
    }

    private func load() async {
        do {
            detail = try await store.botDetail(slug)
            problem = detail == nil ? "Nothing has been recorded for this game yet." : nil
        } catch {
            problem = error.localizedDescription
        }
    }
}

private struct BotClipRow: View {
    let clip: BotClip
    let play: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(clip.title).font(.subheadline)
            Text("Recorded \(shortDate(clip.recordedAt))").font(.caption).foregroundStyle(.secondary)
            if let postedAt = clip.postedAt {
                Text("Posted \(shortDate(postedAt))" + (clip.views.map { ", \($0) views" } ?? ""))
                    .font(.caption).foregroundStyle(greenColor)
            } else {
                Text("Waiting to post").font(.caption).foregroundStyle(amberColor)
            }
            HStack(spacing: 16) {
                if clip.videoURL != nil {
                    Button("Play clip", action: play)
                }
                if let url = clip.youtubeURL {
                    Link("Watch on YouTube", destination: url)
                }
            }
            .buttonStyle(.borderless)
            .font(.caption.bold())
            .foregroundStyle(accentTeal)
        }
    }
}

private struct ClipPlayer: View {
    let clip: BotClip

    @EnvironmentObject private var store: MonitorStore
    @Environment(\.dismiss) private var dismiss
    @State private var player: AVPlayer?
    @State private var problem: String?

    var body: some View {
        NavigationStack {
            Group {
                if let player {
                    VideoPlayer(player: player)
                } else if let problem {
                    AlertBanner(title: "Could not play this clip", message: problem, isError: true).padding()
                } else {
                    ProgressView("Loading clip...")
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(bgColor.ignoresSafeArea())
            .navigationTitle(clip.title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { Button("Close") { dismiss() } }
        }
        .task {
            guard let url = clip.videoURL else { return }
            do {
                let loaded = AVPlayer(url: try await store.downloadClip(clip, from: url))
                player = loaded
                loaded.play()
            } catch {
                problem = error.localizedDescription
            }
        }
        .onDisappear { player?.pause() }
    }
}
