import json
from pathlib import Path

REQUIRED_CONFIG_KEYS = ("slug", "brand", "sources", "cadence")
VALID_SEGMENT_MODES = frozenset({"zoom_center", "zoom_left", "zoom_right", "punch_in", "fit_wide", "fill_vertical"})
BRAND_COLOR_KEYS = ("bg", "primary", "accent", "text", "muted")


def load_json(path, default):
    target = Path(path)
    if not target.is_file():
        return default
    raw = target.read_text(encoding="utf-8").strip()
    if not raw:
        return default
    return json.loads(raw)


def save_json(path, payload):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return target


def parse_hex_rgb(value):
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        channels = (int(value[0]), int(value[1]), int(value[2]))
        if all(0 <= c <= 255 for c in channels):
            return channels
        raise ValueError(f"RGB channels out of range: {value!r}")
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned.startswith("#"):
            cleaned = cleaned[1:]
        if len(cleaned) == 3:
            cleaned = "".join(ch * 2 for ch in cleaned)
        if len(cleaned) == 6:
            return (
                int(cleaned[0:2], 16),
                int(cleaned[2:4], 16),
                int(cleaned[4:6], 16),
            )
    raise ValueError(f"Invalid RGB color: {value!r}")


def _resolve_under_root(root, rel_or_abs):
    candidate = Path(rel_or_abs)
    if not candidate.is_absolute():
        candidate = root / candidate
    return candidate.resolve()


def load_app_pack(app_root, marketing_dir="marketing"):
    root = Path(app_root).resolve()
    m_path = Path(marketing_dir)
    resolved_marketing = m_path.resolve() if m_path.is_absolute() else (root / m_path).resolve()
    paths = {
        "config": resolved_marketing / "config.json",
        "queue": resolved_marketing / "queue.json",
        "history": resolved_marketing / "history.json",
        "metrics": resolved_marketing / "metrics.json",
    }
    return {
        "root": root,
        "marketing_dir": resolved_marketing,
        "config": load_json(paths["config"], {}),
        "queue": load_json(paths["queue"], {}),
        "history": load_json(paths["history"], []),
        "metrics": load_json(paths["metrics"], {}),
        "paths": paths,
    }


def load_game_pack(game_root, marketing_dir="marketing"):
    return load_app_pack(game_root, marketing_dir=marketing_dir)


def resolve_source(pack, recipe):
    root = Path(pack["root"]).resolve()
    config = pack.get("config")
    sources = config.get("sources") if isinstance(config, dict) else {}
    if not isinstance(sources, dict):
        sources = {}
    ref = recipe.get("source") if isinstance(recipe, dict) else None
    if isinstance(ref, str) and ref.strip():
        key = ref.strip()
        if key in sources and isinstance(sources[key], str) and sources[key].strip():
            return _resolve_under_root(root, sources[key].strip())
        return _resolve_under_root(root, key)
    default_source = sources.get("default")
    if isinstance(default_source, str) and default_source.strip():
        return _resolve_under_root(root, default_source.strip())
    raise ValueError("No source specified in recipe and no default source configured")


def lint_app_pack(app_root, check_media=True, marketing_dir="marketing"):
    pack = load_app_pack(app_root, marketing_dir=marketing_dir)
    root = pack["root"]
    paths = pack["paths"]
    errors = []

    if not paths["config"].is_file():
        errors.append(f"Missing config file: {paths['config']}")
    if not paths["queue"].is_file():
        errors.append(f"Missing queue file: {paths['queue']}")

    config = pack["config"]
    if not isinstance(config, dict):
        errors.append("config.json must contain a JSON object")
        config = {}

    for key in REQUIRED_CONFIG_KEYS:
        if key not in config or not config[key]:
            errors.append(f"Missing required config key: {key}")

    slug = config.get("slug")
    if slug is not None and (not isinstance(slug, str) or not slug.strip()):
        errors.append("config.slug must be a non-empty string")

    brand = config.get("brand")
    if isinstance(brand, dict):
        for color_key in BRAND_COLOR_KEYS:
            if color_key in brand and brand[color_key] is not None:
                try:
                    parse_hex_rgb(brand[color_key])
                except (TypeError, ValueError):
                    errors.append(f"Invalid color for brand.{color_key}: {brand[color_key]!r}")
        if check_media:
            font_rel = brand.get("font")
            if isinstance(font_rel, str) and font_rel.strip():
                if not _resolve_under_root(root, font_rel.strip()).is_file():
                    errors.append(f"Missing brand font file: {font_rel}")
            music_rel = brand.get("music")
            if isinstance(music_rel, str) and music_rel.strip():
                if not _resolve_under_root(root, music_rel.strip()).is_file():
                    errors.append(f"Missing brand music file: {music_rel}")
    elif "brand" in config:
        errors.append("config.brand must be a JSON object")

    sources = config.get("sources")
    if isinstance(sources, dict):
        if "default" not in sources:
            errors.append("config.sources must include a 'default' entry")
        if check_media:
            for name, src_rel in sources.items():
                if not isinstance(src_rel, str) or not src_rel.strip():
                    errors.append(f"Invalid source path for config.sources.{name}")
                elif not _resolve_under_root(root, src_rel.strip()).is_file():
                    errors.append(f"Missing source file for '{name}': {src_rel}")
    elif "sources" in config:
        errors.append("config.sources must be a JSON object")

    raw_banned = config.get("banned_title_terms")
    banned_terms = []
    if raw_banned is not None:
        if isinstance(raw_banned, list):
            banned_terms = [str(term).strip().lower() for term in raw_banned if str(term).strip()]
        else:
            errors.append("config.banned_title_terms must be a list of strings")

    queue = pack["queue"]
    if not isinstance(queue, dict):
        errors.append("queue.json must contain a JSON object")
        posts = []
    else:
        posts = queue.get("posts")
        if not isinstance(posts, list) or not posts:
            errors.append("queue.json must contain a non-empty 'posts' list")
            posts = []

    seen_ids = set()
    for idx, post in enumerate(posts):
        if not isinstance(post, dict):
            errors.append(f"Post at index {idx} must be a JSON object")
            continue

        post_id = post.get("id")
        if not isinstance(post_id, str) or not post_id.strip():
            errors.append(f"Post at index {idx} is missing a non-empty string 'id'")
            label = f"index-{idx}"
        else:
            label = post_id.strip()
            if label in seen_ids:
                errors.append(f"Duplicate post id: {label}")
            seen_ids.add(label)

        title = post.get("title")
        if not isinstance(title, str) or not title.strip():
            errors.append(f"Post '{label}' is missing a non-empty title")
        else:
            if len(title) > 100:
                errors.append(f"Post '{label}' title exceeds 100 characters ({len(title)})")
            lowered_title = title.lower()
            for term in banned_terms:
                if term in lowered_title:
                    errors.append(f"Post '{label}' title contains banned term '{term}'")

        description = post.get("description")
        if not isinstance(description, str) or not description.strip():
            errors.append(f"Post '{label}' is missing a non-empty description")

        if check_media and post.get("source"):
            try:
                post_source = resolve_source(pack, post)
                if not post_source.is_file():
                    errors.append(f"Post '{label}' references missing source file: {post['source']}")
            except ValueError as exc:
                errors.append(f"Post '{label}' source error: {exc}")

        segments = post.get("segments")
        if not isinstance(segments, list) or not segments:
            errors.append(f"Post '{label}' must define a non-empty 'segments' list")
            continue

        for seg_idx, seg in enumerate(segments):
            if not isinstance(seg, dict):
                errors.append(f"Post '{label}' segment {seg_idx} must be a JSON object")
                continue

            dur = seg.get("dur")
            try:
                dur_val = float(dur)
            except (TypeError, ValueError):
                dur_val = None
            if dur_val is None or dur_val <= 0:
                errors.append(f"Post '{label}' segment {seg_idx} must have positive dur (got {dur!r})")

            start = seg.get("start")
            try:
                start_val = float(start)
            except (TypeError, ValueError):
                start_val = None
            if start_val is None or start_val < 0:
                errors.append(f"Post '{label}' segment {seg_idx} must have start >= 0 (got {start!r})")

            mode = seg.get("mode", "zoom_center")
            if mode not in VALID_SEGMENT_MODES:
                errors.append(f"Post '{label}' segment {seg_idx} has invalid mode: {mode!r}")

            if check_media and seg.get("source"):
                try:
                    seg_source = resolve_source(pack, seg)
                    if not seg_source.is_file():
                        errors.append(
                            f"Post '{label}' segment {seg_idx} references missing source file: {seg['source']}"
                        )
                except ValueError as exc:
                    errors.append(f"Post '{label}' segment {seg_idx} source error: {exc}")

    return errors


def lint_game_pack(game_root, check_media=True, marketing_dir="marketing"):
    return lint_app_pack(game_root, check_media=check_media, marketing_dir=marketing_dir)
