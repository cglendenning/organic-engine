# Organic Engine

## The goal
**Get as many people as possible to tap a download link for Craig's games, for free, with no work from Craig.**

Craig confirmed these words on 2026-12-27. Check every change, report and suggestion against them:

- **One number.** Download link clicks is the only result shown to Craig, in the app, in reports and in chat. Never show likes, comments, reach or engagement as results. Views show where Craig asked for them back, as a sign the system is working: the total on a small card under the downloads (Overview), on each game's row with its conversion (Apps tab) and on each video (Posts tab). They are not a result either. Unity LevelPlay earnings show on their own card (Overview), beside each game's clicks, since Craig asked for them on 2026-12-28; the goal stays download clicks, and Tread Shred is left out because it earns from in-app purchases. Never print earnings in logs or commit them: this repository is public. Never guess clicks for a video whose channel cannot tell which one they came from. The engine may use them internally only until clicks can take their place.
- **Channels are our choice.** Pick free channels by the download clicks they bring, preferring those where one tap opens the link. Move effort away from channels that bring none.
- **Choose the channel likelier to bring game downloads.** When comparing two channels, judge how likely someone who sees a game there is to download it, from outside evidence about games and general knowledge. Do not wait for our own numbers or favor a channel we already have. Order the channels in a binary search tree by that likelihood: compare two at a time, go right if likelier, left if less likely, and always choose the rightmost. Say which channel won, why, and whether evidence or judgment decided it.
- **When Craig suggests a channel, compare it with the one at the top.** Read this file first, then say plainly whether it is likelier or less likely than the top channel to turn a view into a download, and why. If likelier, it becomes the top channel and the work moves to it. Always work on the top channel.
  - Top channel since 2026-12-27: **friend invites**, a player sending a friend a game's link.
  - Likeliest first, as downloads per 1,000 people who see the game there. Published: friend invites (80 to 150), App Store search (57, from ads in the top spot), Craig's other games (8 to 13, from ads in games). Judgment, except TikTok's published 0.1 to 15: browser versions, Discord, Reddit, TikTok, YouTube Shorts, Instagram, Facebook, Pinterest.
  - Update this list whenever a comparison changes it.
- **Free and automatic.** No paid traffic, and nothing that needs Craig's regular attention or their Mac switched on.
- **Four YouTube posts a day per channel, at most.** Craig cancelled the automatic increases on 2026-12-27: YouTube bans mass-produced similar clips across networks of channels, and one termination bars all channels. Raise it only with Craig's approval, for a game whose clips bring clicks.
- **Every link is counted.** A post, page or channel without a counted download link cannot be judged, so do not add one.
