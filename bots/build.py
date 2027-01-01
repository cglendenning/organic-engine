"""Build a game's recording player and publish it for the Record Gameplay workflow.

Works on a disposable copy of the game, so the game's own checkout is never touched.
With --changed it finds every game whose stores sell a newer version than its bot plays, rebuilds and tries the bot,
publishes it and has the waiting clips replaced. bots/com.organicengine.bots.plist runs that every hour.
"""

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from engine import bot_status, gameplay, new_game, stores
from engine.config import load_json
from engine.gameplay import PLAYER_ASSET, PLAYER_RELEASE
from engine.recordings import ENGINE_REPO, recording_now
from engine.registry import list_registered_apps, load_registry

EDITORS = Path.home() / "Unity" / "Hub" / "Editor"
FAILED_BUILDS = Path.home() / ".cache" / "organic-engine" / "failed-bots.json"
# An evening of updates should lead to one new bot, not one for each update.
SETTLE_SECONDS = 3600
VERSION_NOTE = "version.txt"
FREE_BYTES_NEEDED = 15 * 10**9
MAX_TRIES = 3
# Where a game keeps its version number, unless it says otherwise.
VERSION = ("ProjectSettings/ProjectSettings.asset", r"bundleVersion: ([\d.]+)")
GAMES = {
    "tread-shred": {
        "project": ".",
        "editor": "6000.3.27f2",
        "bot": "TreadShredBot.cs",
        "scripts": "Assets/Script",
        "scenes": ["Assets/Scence/Start.unity"] + [f"Assets/Scence/Lv{n}.unity" for n in range(1, 41)],
        "defines": ["TREADSHRED_STORE_CAPTURE"],
        "version": ("Assets/Editor/TankBuildAutomation.cs", r'ReleaseVersion = "([\d.]+)"'),
    },
    "ceo-swing": {
        "project": "unity",
        "editor": "6000.3.24f1-arm64",
        "bot": "SkylineCeoBot.cs",
        "scripts": "Assets/Scripts/Runtime",
        "scenes": ["Assets/Scenes/SuperheroSwingBootstrap.unity"],
        "defines": [],
    },
    "sky-swirl": {
        "project": ".",
        "editor": "6000.3.27f2",
        "bot": "SkySwirlBot.cs",
        "scripts": "Assets/_Scripts",
        "scenes": None,
        "defines": [],
    },
    "neon-connect": {
        "project": ".",
        "editor": "6000.3.24f1-arm64",
        "bot": "NeonConnectBot.cs",
        "scripts": "Assets/NeonConnect/Modern",
        "scenes": None,
        "defines": [],
    },
    "squeaky-movers": {
        "project": ".",
        "editor": "6000.3.27f2",
        "bot": "SqueakyMoversBot.cs",
        "scripts": "Assets/Filming",
        "scenes": None,
        "defines": [],
    },
    "cliff-roller": {
        "project": ".",
        "editor": "6000.3.27f2",
        "bot": "CliffRollerBot.cs",
        "scripts": "Assets/Game",
        "scenes": None,
        "defines": [],
    },
    "ball-plunge": {
        "project": ".",
        "editor": "6000.3.27f2",
        "bot": "BallPlungeBot.cs",
        "scripts": "Assets/Game",
        "scenes": None,
        "defines": [],
    },
    "mandala-rings": {
        "project": ".",
        "editor": "6000.3.27f2",
        "bot": "MandalaRingsBot.cs",
        "scripts": "Assets/Game",
        "scenes": None,
        "defines": [],
    },
    "bike-jump": {
        "project": ".",
        "editor": "6000.3.27f2",
        "bot": "BikeJumpBot.cs",
        "scripts": "Assets/Game",
        "scenes": None,
        "defines": [],
    },
}


def run(*cmd, **kwargs):
    return subprocess.run([str(part) for part in cmd], check=True, **kwargs)


def copy_game(checkout, project, branch, work, commit=None):
    """Clone `commit`, or the end of the branch, and borrow the import cache through a copy-on-write copy."""
    run("git", "-C", checkout, "fetch", "--quiet", "origin", branch)
    run("git", "clone", "--quiet", "--shared", "--no-checkout", checkout, work)
    commit = commit or subprocess.check_output(["git", "-C", str(checkout), "rev-parse", f"origin/{branch}"], text=True).strip()
    run("git", "-C", work, "checkout", "--quiet", "--detach", commit)
    run("cp", "-Rc", checkout / project / "Library", work / project / "Library")
    (work / project / "Library" / "EditorInstance.json").unlink(missing_ok=True)
    (work / project / "Temp").mkdir(exist_ok=True)
    return commit


def use_game_time(folder):
    """Tie real-time clocks to filmed frames (30 a second), so slow rendering does not run them out."""
    for source in folder.rglob("*.cs"):
        code = source.read_text(encoding="utf-8-sig")
        changed = (
            code.replace("Time.unscaledDeltaTime", "(1f / 30f)")
            .replace("Time.unscaledTime", "(Time.frameCount / 30f)")
        )
        if changed != code:
            source.write_text(changed, encoding="utf-8")


def prepare_neon_connect(work):
    """Apply neon connect's own recording changes, kept in its marketing/render/render.py."""
    spec = importlib.util.spec_from_file_location("neon_render", work / "marketing" / "render" / "render.py")
    render = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(render)
    render.prepare(work)


def prepare_squeaky_movers(work):
    """Let the game's film recorder run in a player, with the font and shader it otherwise loads in the editor."""
    filming = work / "Assets" / "Filming"
    assembly = filming / "SqueakyMovers.Filming.asmdef"
    settings = json.loads(assembly.read_text(encoding="utf-8"))
    settings["defineConstraints"] = []
    assembly.write_text(json.dumps(settings, indent=4), encoding="utf-8")
    resources = filming / "Resources"
    resources.mkdir()
    font = work / json.loads((work / "marketing" / "clips.json").read_text(encoding="utf-8"))["font"]
    for source, name in ((filming / "FilmText.shader", "FilmText.shader"), (font, f"BotFont{font.suffix}")):
        source.rename(resources / name)
        source.with_name(f"{source.name}.meta").rename(resources / f"{name}.meta")


def enabled_scenes(project):
    scenes, enabled = [], False
    for line in (project / "ProjectSettings" / "EditorBuildSettings.asset").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("- enabled:"):
            enabled = line.endswith("1")
        elif line.startswith("path:") and enabled:
            scenes.append(line.split(":", 1)[1].strip())
    return scenes


def build(slug, checkout, work, commit=None):
    game = GAMES[slug]
    commit = copy_game(checkout, game["project"], game.get("branch", "main"), work, commit)
    project = work / game["project"]
    scripts = project / game["scripts"]
    if slug == "neon-connect":
        prepare_neon_connect(work)
    elif slug == "squeaky-movers":
        prepare_squeaky_movers(work)
    else:
        use_game_time(scripts)
    for name in ("GameplayBot.cs", game["bot"]):
        (scripts / name).write_text((HERE / "unity" / name).read_text(encoding="utf-8"), encoding="utf-8")
    editor_folder = project / "Assets" / "Editor"
    editor_folder.mkdir(exist_ok=True)
    (editor_folder / "GameplayBotBuild.cs").write_text(
        (HERE / "unity" / "GameplayBotBuild.cs").read_text(encoding="utf-8"), encoding="utf-8"
    )

    app = work / "Player" / "Game.app"
    log = work / "build.log"
    editor = EDITORS / game["editor"] / "Unity.app" / "Contents" / "MacOS" / "Unity"
    env = dict(
        os.environ,
        BOT_APP=str(app),
        BOT_SCENES=";".join(game["scenes"] or enabled_scenes(project)),
        BOT_DEFINES=";".join(game["defines"]),
    )
    result = subprocess.run(
        [str(editor), "-batchmode", "-quit", "-projectPath", str(project), "-buildTarget", "StandaloneOSX",
         "-executeMethod", "GameplayBotBuild.Run", "-logFile", str(log)],
        env=env,
    )
    if result.returncode or not app.is_dir():
        errors = [ln for ln in log.read_text(errors="replace").splitlines() if "error" in ln.lower()]
        raise SystemExit(f"{slug} build failed (exit {result.returncode}). See {log}\n" + "\n".join(errors[:15]))
    (app.parent / VERSION_NOTE).write_text(version_at(checkout, game, commit) or "", encoding="utf-8")
    return app, commit


def publish(repo, app, commit):
    archive = app.parent / PLAYER_ASSET
    run("ditto", "-c", "-k", "--keepParent", app, archive)
    exists = subprocess.run(["gh", "release", "view", PLAYER_RELEASE, "--repo", repo], capture_output=True)
    if exists.returncode:
        run("gh", "release", "create", PLAYER_RELEASE, "--repo", repo, "--latest=false", "--title", "Gameplay bot",
            "--notes", "Recording build used by the organic engine. Not for players.")
    run("gh", "release", "upload", PLAYER_RELEASE, archive, "--repo", repo, "--clobber")
    run("gh", "release", "edit", PLAYER_RELEASE, "--repo", repo, "--notes",
        f"Recording build used by the organic engine. Not for players. Built from {commit}.{version_note(app)}")


def version_note(app):
    """The recording workflow reads the version from here and marks every clip with it."""
    version = (app.parent / VERSION_NOTE).read_text(encoding="utf-8")
    return f" Version {version}" if version else ""


def git(checkout, *args):
    return subprocess.run(["git", "-C", str(checkout), *args], check=True, capture_output=True, text=True).stdout.strip()


def game_paths(game):
    """What changes the footage: the game itself, without its tests and editor tools."""
    folders = [f"{game['project']}/{name}" for name in ("Assets", "Packages", "ProjectSettings")]
    return [*folders, ":(exclude,glob)**/Tests/**", ":(exclude,glob)**/Editor/**"]


def version_at(checkout, game, commit):
    """The game's version number in one commit, or None when it does not say."""
    path, pattern = game.get("version", VERSION)
    shown = subprocess.run(["git", "-C", str(checkout), "show", f"{commit}:{Path(game['project']) / path}"], capture_output=True)
    found = re.search(pattern, shown.stdout.decode("utf-8", "replace"))
    return found.group(1) if found else None


def commit_on_sale(checkout, game, live):
    """The last commit of the version the stores sell. Later work, even under the same number, is not in the stores yet."""
    version = stores.version_on_sale(live)
    until = stores.released_by(live, version)
    limit = [f"--before={until}"] if until else []
    commits = git(checkout, "log", "--format=%H", *limit, f"origin/{game.get('branch', 'main')}").split()
    return next((commit for commit in commits if version_at(checkout, game, commit) == version), None)


def update_since(checkout, game, built, live=None):
    """(commit, seconds since the last change) when players have another game than `built`, else None.

    `live` is what the stores sell. While that is not known, the end of the branch counts as the game players have.
    """
    branch = game.get("branch", "main")
    git(checkout, "fetch", "--quiet", "origin", branch)
    commit = git(checkout, "rev-parse", f"origin/{branch}")
    if stores.version_on_sale(live):
        commit = commit_on_sale(checkout, game, live)
        if not commit:
            print(f"version {stores.version_on_sale(live)} is in the stores but not on {branch} yet: {checkout}")
            return None
    if built and not git(checkout, "diff", "--name-only", built, commit, "--", *game_paths(game)):
        return None
    changed_at = int(git(checkout, "log", "-1", "--format=%ct", commit, "--", *game_paths(game)))
    return commit, time.time() - changed_at


def built_from(repo):
    """The game commit the published bot plays, or None for a bot from before that was written down."""
    notes = subprocess.run(
        ["gh", "release", "view", PLAYER_RELEASE, "--repo", repo, "--json", "body", "--jq", ".body"],
        check=True, capture_output=True, text=True,
    ).stdout
    found = re.search(r"[0-9a-f]{40}", notes)
    return found.group() if found else None


def find_checkout(games, slug, repo):
    """The game's folder, whatever it is called. Its address on GitHub is what tells."""
    for folder in sorted(Path(games).glob("*/.git")):
        address = subprocess.run(["git", "-C", str(folder.parent), "remote", "get-url", "origin"], capture_output=True, text=True)
        if re.search(rf"[:/]{re.escape(repo)}(\.git)?$", address.stdout.strip()):
            return folder.parent
    return Path(games) / slug


def in_use(checkout):
    """True while Unity has this checkout open, when its import cache cannot be copied safely."""
    running = subprocess.run(["ps", "-axo", "args="], check=True, capture_output=True, text=True).stdout.lower()
    pattern = rf"-projectpath {re.escape(str(checkout).lower())}(/unity)?/?( |$)"
    return any(re.search(pattern, line) for line in running.splitlines())


def try_out(registry, slug, app, work):
    """Film and finish one clip, exactly as the Record Gameplay workflow does."""
    videos = work / "trial"
    gameplay.record(registry, slug, app, 1, int(time.time()) % 10**6, ENGINE_REPO, media_root=work, videos=videos)
    if not any(videos.glob("*.mp4")):
        raise RuntimeError("the new bot filmed nothing")


def queue_build(slug):
    """The game version of the clips waiting to be posted, as the publisher sees them now."""
    text = subprocess.run(
        ["gh", "api", f"repos/{ENGINE_REPO}/contents/queues/bot/{slug}.json", "-H", "Accept: application/vnd.github.raw"],
        check=True, capture_output=True, text=True,
    ).stdout
    return json.loads(text).get("build")


def refresh(registry, slug, repo, checkout, failed, settle=SETTLE_SECONDS, live=None):
    """Bring one bot up to date. Returns the version its clips should show, or None while that is not decided."""
    built = built_from(repo)
    update = update_since(checkout, GAMES[slug], built, live)
    if not update:
        return built
    commit, age = update
    tries = failed.get(slug, {}).get(commit, 0)
    if tries >= MAX_TRIES:
        raise RuntimeError(f"the bot cannot play version {commit[:7]} and needs a fix")
    if age < settle:
        print(f"{slug}: changed {int(age // 60)} minutes ago, waiting for it to settle")
        return None
    if in_use(checkout):
        print(f"{slug}: open in Unity, trying again later")
        return None
    if shutil.disk_usage(Path.home()).free < FREE_BYTES_NEEDED:
        raise RuntimeError("less than 15 GB of disk space is free")
    with tempfile.TemporaryDirectory(prefix=f"organic-engine-{slug}-") as folder:
        work = Path(folder).resolve() / "game"
        try:
            app, commit = build(slug, checkout, work, commit)
            try_out(registry, slug, app, work)
        except (Exception, SystemExit):
            failed[slug] = {commit: tries + 1}
            raise
        publish(repo, app, commit)
    failed.pop(slug, None)
    print(f"{slug}: new bot published from {commit[:7]}")
    return commit


def refresh_changed(registry, games, settle=SETTLE_SECONDS):
    """Update every bot whose game changed and have outdated clips replaced. Returns the games that need a fix."""
    failed = load_json(FAILED_BUILDS, {})
    outdated, broken = [], {}
    on_sale = stores.load(Path(registry).resolve().parent)
    for slug, cfg in list_registered_apps(registry):
        if slug not in GAMES:
            continue
        try:
            repo = cfg["bot"]["repo"]
            version = refresh(registry, slug, repo, find_checkout(games, slug, repo), failed, settle, on_sale.get(slug))
            if version and queue_build(slug) != version:
                outdated.append(slug)
        except (Exception, SystemExit) as error:
            traceback.print_exc()
            broken[slug] = bot_status.status(
                cfg["name"], "failed", "The game changed and its bot needs a fix. New clips still show the old version.",
                where=bot_status.this_machine(),
            )
            print(f"{slug}: {error}")
    FAILED_BUILDS.parent.mkdir(parents=True, exist_ok=True)
    FAILED_BUILDS.write_text(json.dumps(failed), encoding="utf-8")
    if outdated and recording_now():
        print(f"clips are being recorded; {', '.join(outdated)} will be checked again")
    elif outdated:
        run("gh", "workflow", "run", "record-gameplay.yml", "--repo", ENGINE_REPO, "--ref", "main",
            "-f", f"app={','.join(outdated)}", "-f", "restock=true")
        print(f"recording new clips for {', '.join(outdated)}")
    if broken:
        bot_status.report(broken)
    return sorted(broken)


def main():
    parser = argparse.ArgumentParser(description="Build a game's recording player")
    parser.add_argument("--changed", action="store_true", help="Update every bot whose game has changed")
    parser.add_argument("--games", type=Path, default=Path.home() / "apps" / "games", help="With --changed: folder of the games")
    parser.add_argument("--settle", type=int, default=SETTLE_SECONDS, help="With --changed: seconds a game must be unchanged")
    parser.add_argument("--registry", default=str(HERE.parent / "apps.json"))
    parser.add_argument("--app", choices=sorted(GAMES))
    parser.add_argument("--checkout", type=Path, help="Local clone of the game")
    parser.add_argument("--work", type=Path, help="New folder for the disposable copy")
    parser.add_argument("--publish", action="store_true", help="Upload the player to the game repo's release")
    args = parser.parse_args()
    if args.changed:
        print(f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC: checking the games for changes", flush=True)
        broken = refresh_changed(args.registry, args.games.expanduser().resolve(), args.settle)
        try:
            broken += new_game.advance(args.registry)
            new_game.report_questions(args.registry)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, AttributeError, RuntimeError) as error:
            traceback.print_exc()
            broken.append(f"new games ({error})")
        raise SystemExit(f"needs a fix: {', '.join(broken)}" if broken else 0)
    if not (args.app and args.checkout and args.work):
        parser.error("building one bot needs --app, --checkout and --work")
    app, commit = build(args.app, args.checkout.expanduser().resolve(), args.work.resolve())
    print(f"built {app}")
    if args.publish:
        repo = load_registry(args.registry)["apps"][args.app]["bot"]["repo"]
        publish(repo, app, commit)
        print(f"published to {repo} release {PLAYER_RELEASE}")


if __name__ == "__main__":
    main()
