"""Build a game's recording player and publish it for the Record Gameplay workflow.

Works on a disposable copy of the game, so the game's own checkout is never touched.
Run again after a game update that changes how it looks: python3 bots/build.py --app tread-shred --publish
"""

import argparse
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from engine.gameplay import PLAYER_ASSET, PLAYER_RELEASE
from engine.registry import load_registry

EDITORS = Path.home() / "Unity" / "Hub" / "Editor"
GAMES = {
    "tread-shred": {
        "project": ".",
        "editor": "6000.3.27f2",
        "bot": "TreadShredBot.cs",
        "scripts": "Assets/Script",
        "scenes": ["Assets/Scence/Start.unity"] + [f"Assets/Scence/Lv{n}.unity" for n in range(1, 41)],
        "defines": ["TREADSHRED_STORE_CAPTURE"],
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
}


def run(*cmd, **kwargs):
    return subprocess.run([str(part) for part in cmd], check=True, **kwargs)


def copy_game(checkout, project, branch, work):
    """Clone the released branch and borrow the import cache through a copy-on-write copy."""
    run("git", "-C", checkout, "fetch", "--quiet", "origin", branch)
    run("git", "clone", "--quiet", "--shared", "--no-checkout", checkout, work)
    commit = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", f"origin/{branch}"], text=True).strip()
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


def build(slug, checkout, work):
    game = GAMES[slug]
    commit = copy_game(checkout, game["project"], game.get("branch", "main"), work)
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
        f"Recording build used by the organic engine. Not for players. Built from {commit}.")


def main():
    parser = argparse.ArgumentParser(description="Build a game's recording player")
    parser.add_argument("--registry", default=str(HERE.parent / "apps.json"))
    parser.add_argument("--app", required=True, choices=sorted(GAMES))
    parser.add_argument("--checkout", type=Path, required=True, help="Local clone of the game")
    parser.add_argument("--work", type=Path, required=True, help="New folder for the disposable copy")
    parser.add_argument("--publish", action="store_true", help="Upload the player to the game repo's release")
    args = parser.parse_args()
    app, commit = build(args.app, args.checkout.expanduser().resolve(), args.work.resolve())
    print(f"built {app}")
    if args.publish:
        repo = load_registry(args.registry)["apps"][args.app]["bot"]["repo"]
        publish(repo, app, commit)
        print(f"published to {repo} release {PLAYER_RELEASE}")


if __name__ == "__main__":
    main()
