# Setting Up a New Game

For the Claude session the Mac starts after Craig taps "Add it" in the iPhone app. Craig approved this on 2026-12-29: set the game up alone, merge your own organic-engine pull requests once their checks pass, publish the bot to the game's repo, and let posting start by itself.

Craig is not watching. Do not ask questions you can answer from this repository. Never change the game's own code, its specification or `CONTRACT.md`, and never weaken a test.

Look at what is already done first (`python3 -m engine.onboard --checkout <folder> --check`) and continue from there. This may be the second or third session for the game.

## Before the channel is connected

1. Find the game's folder in `~/apps/games` by the app identifiers in its project. If there is none, look for its repo with `gh repo list` and clone it there.
2. Work in a worktree. Commit 4434a58 added Cliff Roller and is the pattern for all of this.
3. Register the game with `engine.onboard.register`: switched off, with its store links, and with the slug the iPhone app uses. Leave `youtube.channel_id` out, and set `youtube.linked_handle` to the handle planned for its channel, from `engine.onboard.suggest_handle`: the tests expect one for every game.
4. Write its bot in `bots/unity/`, add it to `GAMES` in `bots/build.py`, and write its opening lines in `queues/<slug>-hooks.json`. Read how the bots before it film their games. Captions name stores with `{free_on}` only, and descriptions name none. The game must be clearly recognizable, its characters must share the clips evenly, and no footage may be older than the version in the stores.
5. Build and try the bot with `bots/build.py`, from the version in the stores. Look at frames of the clips it films. Publish it only when they show real, lively play.
6. Add tests, open a pull request, merge it when its checks pass, then run `record-gameplay.yml` with the slug.

Stop there. The hourly job opens the page with the two YouTube buttons once clips are waiting.

## After the channel is connected

1. Run `python3 -m engine.onboard --checkout <folder>` in a worktree. It stores the sign-in in GitHub and records the channel.
2. Give the channel the game's icon and its one counted link, then set `youtube.linked_handle` to the handle the channel really has, which can differ from the planned one. Open youtube.com/@<handle> to be sure it is this channel. The memory note on new game onboarding says how.
3. Run it again with `--enable`, merge the pull request, and check that the first post goes out.

Finish with every worktree and branch removed, and tell Craig in two lines what is live.
