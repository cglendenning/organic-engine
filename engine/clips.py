"""Cut new gameplay recordings into unposted Shorts recipes. Every clip uses seconds no other clip uses."""

import argparse
import json
import re
from pathlib import Path

from engine.registry import DEFAULT_REGISTRY_FILE, load_registered_pack
from engine.render import probe_duration

SEGMENT_SECONDS = 4.0
SEGMENTS_PER_CLIP = 3
CLIP_SECONDS = SEGMENT_SECONDS * SEGMENTS_PER_CLIP
MAX_TITLE = 100
SHORTS_TAG = "#Shorts"


def _slugify(value):
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def find_new_footage(root, patterns, posts):
    used = {p.get("source") for p in posts if isinstance(p, dict) and p.get("source")}
    found = []
    for pattern in patterns:
        for path in sorted(Path(root).glob(pattern)):
            rel = path.relative_to(root).as_posix()
            if rel not in used and rel not in found:
                found.append(rel)
    return found


def titled(title, note):
    """Append a short note to a Shorts title, trimming the title to stay within YouTube's limit."""
    base = title.replace(SHORTS_TAG, "").strip()
    suffix = f" - {note} {SHORTS_TAG}"
    return base[: MAX_TITLE - len(suffix)].rstrip() + suffix


def build_posts(rel_path, duration, posts, brand, hook_ids):
    """Return new posts covering one recording in back-to-back windows.

    `hook_ids` names the posts whose opening line is true of any gameplay, so copy never claims
    something the new recording does not show.
    """
    templates = [p for p in posts if p.get("id") in hook_ids and p.get("segments")]
    if not templates:
        raise ValueError("'footage_hooks' must name at least one existing post with segments")
    uses = {t["id"]: 1 for t in templates}
    for post in posts:
        if post.get("template_id") in uses:
            uses[post["template_id"]] += 1

    title = str(brand.get("title") or "")
    cta = str(brand.get("cta") or "")
    claims = brand.get("end_variants") or [cta]
    created = []
    for index in range(int(duration // CLIP_SECONDS)):
        template = min(templates, key=lambda t: uses[t["id"]])
        uses[template["id"]] += 1
        hook = template["segments"][0]
        # Only the opening line comes from the template; later lines stay true of any gameplay.
        overlays = [
            (hook.get("top"), hook.get("bottom"), hook.get("badge")),
            (claims[index % len(claims)], title, hook.get("badge")),
            (title, cta, hook.get("badge")),
        ]
        start = index * CLIP_SECONDS
        post = {
            key: template[key]
            for key in ("language", "persona", "hook_angle", "description", "tags", "end_subtitle")
            if key in template
        }
        post.update({
            "id": f"{_slugify(str(Path(rel_path).with_suffix('')))}-{index + 1:03d}",
            "template_id": template["id"],
            "title": titled(template["title"], f"Run {uses[template['id']]}"),
            "source": rel_path,
            "segments": [
                {
                    "start": start + n * SEGMENT_SECONDS,
                    "dur": SEGMENT_SECONDS,
                    "mode": hook.get("mode", "zoom_center"),
                    "top": top,
                    "bottom": bottom,
                    "badge": badge,
                }
                for n, (top, bottom, badge) in enumerate(overlays)
            ],
        })
        created.append(post)
    return created


def add_new_clips(pack, duration_of=probe_duration):
    """Append clips for every recording not yet in the queue. Returns {recording: clips added}."""
    patterns = pack["config"].get("footage") or []
    if not patterns:
        return {}
    if not isinstance(pack["config"].get("queue"), str):
        raise ValueError("'footage' needs an engine-owned queue file (a string 'queue' path in apps.json)")
    posts = pack["queue"]["posts"]
    brand = pack["config"].get("brand") or {}
    hook_ids = set(pack["config"].get("footage_hooks") or [])
    added = {}
    for rel in find_new_footage(pack["root"], patterns, posts):
        new_posts = build_posts(rel, duration_of(Path(pack["root"]) / rel), posts, brand, hook_ids)
        posts.extend(new_posts)
        added[rel] = len(new_posts)
    if any(added.values()):
        Path(pack["paths"]["queue"]).write_text(
            json.dumps(pack["queue"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    return added


def main():
    parser = argparse.ArgumentParser(description="Cut new gameplay recordings into unposted Shorts")
    parser.add_argument("--registry", default=DEFAULT_REGISTRY_FILE)
    parser.add_argument("--app", required=True)
    parser.add_argument("--media-root")
    args = parser.parse_args()
    pack = load_registered_pack(
        args.registry, args.app, media_root_override=args.media_root, fetch_remote_queue=False
    )
    print(json.dumps({"app": args.app, "clips_added": add_new_clips(pack)}, indent=2))


if __name__ == "__main__":
    main()
