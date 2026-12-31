"""Set up a new game for posting, leaving only the two steps YouTube reserves for the channel's owner.

python3 -m engine.onboard --checkout ~/apps/games/<game> --check    show what is done and what is left
python3 -m engine.onboard --checkout ~/apps/games/<game>            do everything that can be done now
python3 -m engine.onboard --checkout ~/apps/games/<game> --enable   start posting, once everything is ready

Safe to run again at any time: finished steps are left alone.
"""

import argparse
import html
import http.server
import json
import re
import secrets
import subprocess
import urllib.error
import urllib.parse
import webbrowser
from pathlib import Path

from engine.config import lint_pack, load_json, save_json
from engine.market import fetch
from engine.publish import request_youtube_grant, save_youtube_creds, youtube_consent_url, youtube_cred_path
from engine.registry import DEFAULT_REGISTRY_FILE, load_registered_pack, load_registry
from engine.youtube import ChannelMismatchError

HUB_REPO = "cglendenning/organic-engine"
# Google allows one project per tool, so every new game signs in through the engine's own.
SHARED_CLIENT = Path.home() / ".config" / "organic-engine" / "youtube-client.json"
CLIPS_RELEASE = "shorts-library"
SECRETS = {"YOUTUBE_CLIENT_ID": "client_id", "YOUTUBE_CLIENT_SECRET": "client_secret",
           "YOUTUBE_REFRESH_TOKEN": "refresh_token", "YOUTUBE_CHANNEL_ID": "channel_id"}
PORT = 8765


def run(*cmd, stdin=None):
    return subprocess.run(cmd, input=stdin, capture_output=True, text=True, check=True, timeout=60).stdout.strip()


def read_game(checkout, name=None):
    """What the game's own project already says about itself."""
    checkout = Path(checkout).expanduser().resolve()
    settings = checkout / "ProjectSettings" / "ProjectSettings.asset"
    text = settings.read_text(encoding="utf-8", errors="replace") if settings.is_file() else ""
    product = re.search(r"^  productName: (.+)$", text, re.M)
    block = re.search(r"^  applicationIdentifier:\n((?:    .+\n)+)", text, re.M)
    ids = dict(re.findall(r"^    (\w+): (\S+)$", block.group(1), re.M)) if block else {}
    remote = run("git", "-C", str(checkout), "remote", "get-url", "origin")
    return {
        "slug": checkout.name,
        "name": name or (product.group(1).strip() if product else checkout.name.replace("-", " ").title()),
        "repo": re.search(r"github\.com[:/](.+?)(?:\.git)?$", remote).group(1),
        "ios": ids.get("iPhone"),
        "android": ids.get("Android"),
    }


def find_store_links(game, get=fetch):
    """Public store pages for the game's own app identifiers. A game that is not out yet has none."""
    links = {}
    if game["ios"]:
        found = json.loads(get(f"https://itunes.apple.com/lookup?bundleId={game['ios']}"))["results"]
        if found:
            links["ios"] = f"https://apps.apple.com/app/id{found[0]['trackId']}"
    if game["android"]:
        page = f"https://play.google.com/store/apps/details?id={game['android']}"
        if _exists(page, get):
            links["android"] = page
    return links


def _exists(url, get):
    try:
        get(url)
        return True
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise


def new_entry(game, pattern):
    """A switched-off app that posts the finished clips from its own repo, paced and learning like the others."""
    adaptive = {k: v for k, v in pattern["cadence"]["adaptive"].items() if k != "slots"}
    source = {"github_repo": game["repo"], "github_release": CLIPS_RELEASE}
    return {
        "slug": game["slug"],
        "name": game["name"],
        "enabled": False,
        "environment": game["slug"],
        "queue": dict(source, asset="queue.json"),
        "state_dir": f"state/{game['slug']}",
        "youtube": {"category_id": "20", "made_for_kids": False, "default_language": "en", "id_tag_prefix": "organic-id:"},
        "media": dict(source, asset_pattern="{id}.mp4"),
        "learning": pattern["learning"],
        "cadence": dict(pattern["cadence"], adaptive=adaptive),
    }


def update_entry(registry_path, slug, change):
    raw = load_json(registry_path, None)
    entry = raw["apps"].get(slug)
    updated = change(entry, raw["apps"])
    if updated != entry:
        raw["apps"][slug] = updated
        save_json(registry_path, raw)
    return updated


def register(registry_path, game, links):
    def change(entry, apps):
        entry = dict(entry) if entry else new_entry(game, next(iter(apps.values())))
        if links:
            entry["store_links"] = {**(entry.get("store_links") or {}), **links}
        return entry
    return update_entry(registry_path, game["slug"], change)


def suggest_handle(name, get=fetch):
    base = re.sub(r"[^a-z0-9]", "", name.lower())
    for handle in (base, f"{base}game", f"play{base}"):
        if not _exists(f"https://www.youtube.com/@{handle}", get):
            return handle
    return None


def same_name(a, b):
    return re.sub(r"[^a-z0-9]", "", a.lower()) == re.sub(r"[^a-z0-9]", "", b.lower())


def check_channel(slug, name, channel_id, title, apps):
    """Refuse any channel but the game's own, so its Shorts can never land somewhere else."""
    for other, cfg in apps.items():
        if other != slug and (cfg.get("youtube") or {}).get("channel_id") == channel_id:
            raise ChannelMismatchError(f"That is {cfg.get('name') or other}'s channel.")
    if not same_name(title, name):
        raise ChannelMismatchError(f"That channel is called {title}, not {name}.")


# Only for the page with the steps: once connected, this server has stopped and a refresh would show an error.
REFRESH_ON_RETURN = ("<script>document.addEventListener('visibilitychange',"
                     "()=>{if(!document.hidden)location.replace('/')})</script>")


class ConnectPage:
    """The one page the owner sees: create the channel, then allow posting to it."""

    def __init__(self, slug, name, handle, client, apps, redirect_uri, get=None):
        self.slug, self.name, self.handle, self.client, self.apps = slug, name, handle, client, apps
        self.redirect_uri, self.get = redirect_uri, get
        self.state = secrets.token_urlsafe(24)
        self.channel_id = None

    def answer(self, query):
        """Return the page for one visit, saving the sign-in when Google sends a valid one back."""
        values = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
        if "error" in values:
            return self.steps(f"Google did not connect it ({values['error']}). Press button 2 to try again.")
        if "code" not in values:
            return self.steps()
        if not secrets.compare_digest(values.get("state", ""), self.state):
            return self.steps("That sign-in did not start here. Press button 2 to try again.")
        try:
            token, youtube = request_youtube_grant(
                self.client["client_id"], self.client["client_secret"], values["code"], self.redirect_uri)
            channel = youtube.get_channel()
            title = youtube.get("channels", part="snippet", mine="true")["items"][0]["snippet"]["title"]
            check_channel(self.slug, self.name, channel["id"], title, self.apps)
        except ChannelMismatchError as error:
            print(f"Sign-in refused: {error}", flush=True)
            return self.steps(f"{error} Press button 2 and choose {self.name}.")
        except urllib.error.HTTPError as error:
            print(f"Sign-in failed: {error}", flush=True)
            return self.steps("Google refused that sign-in. Press button 2 to try again.")
        save_youtube_creds(self.slug, self.client["client_id"], self.client["client_secret"], token, channel["id"])
        self.channel_id = channel["id"]
        return self.wrap(f"<h1>{html.escape(self.name)} is connected</h1><p>You can close this tab. Nothing is posted yet.</p>")

    def channel_exists(self):
        """The suggested handle was free, so once it is taken the channel has been created."""
        if not (self.get and self.handle):
            return False
        try:
            return _exists(f"https://www.youtube.com/@{self.handle}", self.get)
        except urllib.error.URLError as error:
            print(f"::warning::Could not check for the new channel: {error}", flush=True)
            return False

    def steps(self, problem=None):
        name = html.escape(self.name)
        handle = f" and the handle <code>{self.handle}</code>, or a similar one if it is taken" if self.handle else ""
        sign_in = html.escape(youtube_consent_url(self.client["client_id"], self.redirect_uri, state=self.state))
        warning = f"<p class='problem'>{html.escape(problem)}</p>" if problem else ""
        create = f"<h2>1. Create its YouTube channel</h2><p>Done. The {name} channel exists.</p>"
        if not self.channel_exists():
            create = f"""<h2>1. Create the channel</h2>
<p>The button opens the list of your channels. YouTube has no link that goes straight to a new one. On that list:</p>
<ol><li>Press <b>Create a channel</b>, just above your first channel.</li>
<li>Enter the name <code>{name}</code>{handle}.</li>
<li>Press the button that creates it, then come back to this tab.</li></ol>
<p><a class="button" target="_blank" href="https://www.youtube.com/channel_switcher">1. Open my list of channels</a></p>
<p>If YouTube's page stays blank or keeps spinning, do not create it again: it often worked anyway.
Come back here and look at this step, or reload YouTube's page to see your channels.</p>"""
        return self.wrap(f"""{REFRESH_ON_RETURN}<h1>Connect {name}</h1>{warning}{create}
<h2>2. Allow posting to it</h2>
<p>Only once the channel exists: it cannot be chosen before that. Choose the same Google account, then <b>{name}</b> in the list of channels, and allow everything it asks for.
If Google says the app is not verified, press <b>Advanced</b>, then the link that goes on. It is your own tool,
and Google may call it Sky Swirl Organic.</p>
<p><a class="button" href="{sign_in}">2. Allow posting</a></p>""")

    def wrap(self, body):
        return ("<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
                f"<title>Connect {html.escape(self.name)}</title><style>body{{font:17px/1.5 system-ui;max-width:620px;"
                "margin:48px auto;padding:0 20px;color:#16202c}h2{margin-top:36px;font-size:20px}code{font-size:17px;"
                "background:#eef2f6;padding:2px 8px;border-radius:5px;user-select:all}.button{display:inline-block;"
                "background:#0b6b5f;color:#fff;padding:12px 20px;border-radius:9px;text-decoration:none}"
                f".problem{{background:#fdecea;color:#8c1d18;padding:12px 16px;border-radius:9px}}</style>{body}")


def connect(slug, name, handle, client, apps, port=PORT, open_page=webbrowser.open, get=None):
    """Show the page until the right channel is connected, and return its ID."""
    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = 5  # A browser may open a spare connection and never use it, which must not block the next one.

        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            if url.path != "/":
                self.send_error(404)
                return
            body = page.answer(url.query).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            # Keeps the sign-in code out of links. With no-referrer, YouTube's channel list never finishes loading.
            self.send_header("Referrer-Policy", "strict-origin")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            """Requests carry Google's sign-in code, which must not be printed."""

    with http.server.HTTPServer(("127.0.0.1", port), Handler) as server:
        address = f"http://127.0.0.1:{server.server_address[1]}"
        page = ConnectPage(slug, name, handle, client, apps, address, get)
        print(f"Waiting for the two YouTube steps at {address}", flush=True)
        open_page(address)
        while page.channel_id is None:
            server.handle_request()
    return page.channel_id


def missing_secrets(environment):
    try:
        found = run("gh", "api", f"repos/{HUB_REPO}/environments/{environment}/secrets", "-q", ".secrets[].name")
    except subprocess.CalledProcessError as error:
        if "404" not in error.stderr:
            raise
        return list(SECRETS)
    return [name for name in SECRETS if name not in found.split()]


def store_secrets(environment, creds):
    run("gh", "api", "--method", "PUT", f"repos/{HUB_REPO}/environments/{environment}")
    for name, key in SECRETS.items():
        run("gh", "secret", "set", name, "--repo", HUB_REPO, "--env", environment, stdin=creds[key])


def progress(registry_path, slug):
    """Every step with whether it is done, in the order they happen."""
    cfg = load_registry(registry_path)["apps"].get(slug)
    if not cfg:
        return [("Registered with the engine", False)]
    pack = load_registered_pack(registry_path, slug, include_bot_posts=True)
    return [
        ("Registered with the engine", True),
        ("YouTube channel connected", bool((cfg.get("youtube") or {}).get("channel_id"))),
        ("Permission stored in GitHub", not missing_secrets(cfg.get("environment") or slug)),
        ("Clips ready to post", bool(pack["queue"].get("posts")) and not lint_pack(pack, check_media=False)),
        ("Switched on", bool(cfg.get("enabled", True))),
    ]


def sign_in(slug, name, apps):
    client = load_json(SHARED_CLIENT, None)
    if not client:
        raise SystemExit(f"The engine's YouTube sign-in is missing: {SHARED_CLIENT}")
    connect(slug, name, suggest_handle(name), client, apps, get=fetch)


def set_up(registry_path, game):
    slug, name = game["slug"], game["name"]
    entry = register(registry_path, game, find_store_links(game))
    environment = entry.get("environment") or slug
    apps = load_registry(registry_path)["apps"]
    channel_id = entry["youtube"].get("channel_id")
    if not missing_secrets(environment):
        return
    creds = load_json(youtube_cred_path(slug), None)
    if not creds:
        sign_in(slug, name, apps)
        creds = load_json(youtube_cred_path(slug), None)
    if channel_id and channel_id != creds["channel_id"]:
        raise SystemExit(f"{name} is registered to another channel than the one signed in. Nothing was stored.")
    store_secrets(environment, creds)
    update_entry(registry_path, slug, lambda e, _: dict(e, youtube=dict(e["youtube"], channel_id=creds["channel_id"])))


def enable(registry_path, slug):
    left = [step for step, done in progress(registry_path, slug)[:-1] if not done]
    if left:
        raise SystemExit("Not switched on. Still to do: " + ", ".join(left).lower() + ".")
    keep_clip_list(registry_path, slug)
    update_entry(registry_path, slug, lambda e, _: dict(e, enabled=True))


def keep_clip_list(registry_path, slug):
    """Save a copy of the clip list a game publishes, for when GitHub cannot be reached."""
    if not isinstance(load_registry(registry_path)["apps"][slug].get("queue"), dict):
        return
    copy = f"queues/{slug}.json"
    save_json(Path(registry_path).resolve().parent / copy, load_registered_pack(registry_path, slug)["queue"])
    update_entry(registry_path, slug, lambda e, _: dict(e, queue=dict(e["queue"], fallback_path=copy)))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--checkout", help="The game's folder")
    which.add_argument("--connect", metavar="SLUG", help="Only open the page with the two YouTube steps of a registered game")
    parser.add_argument("--name", help="The game's name, if its project does not say it yet")
    parser.add_argument("--registry", default=DEFAULT_REGISTRY_FILE)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="Only show progress")
    action.add_argument("--enable", action="store_true", help="Start posting")
    args = parser.parse_args()
    if args.connect:
        apps = load_registry(args.registry)["apps"]
        sign_in(args.connect, apps[args.connect]["name"], apps)
        return
    game = read_game(args.checkout, args.name)
    if args.enable:
        enable(args.registry, game["slug"])
    elif not args.check:
        set_up(args.registry, game)
    print(game["name"])
    for step, done in progress(args.registry, game["slug"]):
        print(f"  {'done' if done else 'to do'}: {step}")


if __name__ == "__main__":
    main()
