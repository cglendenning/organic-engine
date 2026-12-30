import json
from pathlib import Path

REQUIRED_CONFIG_KEYS = ("slug", "cadence")
VALID_SEGMENT_MODES = frozenset({"zoom_center", "zoom_left", "zoom_right", "punch_in", "fit_wide", "fill_vertical"})
VALID_REPEAT_POLICIES = frozenset({"never", "recycle"})
VALID_PEER_POLICIES = frozenset({"pause", "warn", "ignore"})
VALID_LEARNING_POLICIES = frozenset({"legacy", "thompson", "random"})
VALID_ARM_GRANULARITIES = frozenset({"auto", "archetype", "asset"})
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
        "pace": resolved_marketing / "pace.json",
        "installs": resolved_marketing / "installs.json",
        "observations": resolved_marketing / "observations.json",
        "learning": resolved_marketing / "learning.json",
        "decisions": resolved_marketing / "decisions.json",
    }
    return {
        "root": root,
        "marketing_dir": resolved_marketing,
        "config": load_json(paths["config"], {}),
        "queue": load_json(paths["queue"], {}),
        "history": load_json(paths["history"], []),
        "metrics": load_json(paths["metrics"], {}),
        "pace": load_json(paths["pace"], {}),
        "installs": load_json(paths["installs"], {}),
        "observations": load_json(paths["observations"], {}),
        "learning": load_json(paths["learning"], {}),
        "decisions": load_json(paths["decisions"], []),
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


def resolve_release_asset(pack, post):
    """Resolve (release_tag, asset_name, github_repo) if a post uses a GitHub Release clip."""
    config = pack.get("config") if isinstance(pack.get("config"), dict) else {}
    media_cfg = config.get("media") if isinstance(config.get("media"), dict) else {}

    release_tag = None
    if isinstance(post, dict) and isinstance(post.get("release_tag"), str) and post["release_tag"].strip():
        release_tag = post["release_tag"].strip()
    elif isinstance(media_cfg.get("github_release"), str) and media_cfg["github_release"].strip():
        release_tag = media_cfg["github_release"].strip()

    github_repo = None
    if isinstance(post, dict) and isinstance(post.get("github_repo"), str) and post["github_repo"].strip():
        github_repo = post["github_repo"].strip()
    elif isinstance(media_cfg.get("github_repo"), str) and media_cfg["github_repo"].strip():
        github_repo = media_cfg["github_repo"].strip()

    raw_asset = post.get("release_asset") if isinstance(post, dict) else None
    if isinstance(raw_asset, str) and raw_asset.strip():
        return release_tag, raw_asset.strip(), github_repo

    if raw_asset is True or (
        release_tag
        and isinstance(post, dict)
        and not post.get("segments")
        and not post.get("video")
        and isinstance(post.get("id"), str)
        and post["id"].strip()
    ):
        pattern = str(media_cfg.get("asset_pattern") or "{id}.mp4")
        asset_name = pattern.format(id=post["id"].strip())
        return release_tag, asset_name, github_repo

    return None, None, None


def _post_media_kind(pack, post):
    if isinstance(post.get("segments"), list) and len(post["segments"]) > 0:
        return "segments"
    if isinstance(post.get("video"), str) and post["video"].strip():
        return "video"
    release_tag, asset_name, _ = resolve_release_asset(pack, post)
    if asset_name:
        return "release_asset"
    return None


def _lint_slots(raw_slots, prefix, errors):
    if raw_slots is None:
        return
    if isinstance(raw_slots, list):
        for idx, slot in enumerate(raw_slots):
            if not isinstance(slot, dict):
                errors.append(f"{prefix}[{idx}] must be a JSON object")
                continue
            key = slot.get("cron") or slot.get("name")
            if not isinstance(key, str) or not key.strip():
                errors.append(f"{prefix}[{idx}] must have a non-empty 'cron' or 'name'")
            if "order" in slot:
                try:
                    if int(slot["order"]) < 1:
                        errors.append(f"{prefix}[{idx}].order must be >= 1")
                except (TypeError, ValueError):
                    errors.append(f"{prefix}[{idx}].order must be an integer")
            if "language" in slot and slot["language"] is not None:
                if not isinstance(slot["language"], str) or not slot["language"].strip():
                    errors.append(f"{prefix}[{idx}].language must be a non-empty string")
    elif isinstance(raw_slots, dict):
        for key, val in raw_slots.items():
            if not isinstance(key, str) or not key.strip():
                errors.append(f"{prefix} keys must be non-empty strings")
            if isinstance(val, dict):
                if "order" in val:
                    try:
                        if int(val["order"]) < 1:
                            errors.append(f"{prefix}.{key}.order must be >= 1")
                    except (TypeError, ValueError):
                        errors.append(f"{prefix}.{key}.order must be an integer")
                if "language" in val and val["language"] is not None:
                    if not isinstance(val["language"], str) or not val["language"].strip():
                        errors.append(f"{prefix}.{key}.language must be a non-empty string")
            elif isinstance(val, list) and len(val) >= 1:
                try:
                    if int(val[0]) < 1:
                        errors.append(f"{prefix}.{key}[0] order must be >= 1")
                except (TypeError, ValueError):
                    errors.append(f"{prefix}.{key}[0] order must be an integer")
            else:
                errors.append(f"{prefix}.{key} must be an object or [order, language] list")
    else:
        errors.append(f"{prefix} must be a list or JSON object")


def lint_pack(pack, check_media=True):
    root = Path(pack["root"]).resolve()
    paths = pack["paths"]
    errors = []

    config = pack["config"]
    if not isinstance(config, dict):
        errors.append("config must be a JSON object")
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
            music = brand.get("music")
            for music_rel in music if isinstance(music, list) else [music]:
                if isinstance(music_rel, str) and music_rel.strip():
                    if not _resolve_under_root(root, music_rel.strip()).is_file():
                        errors.append(f"Missing brand music file: {music_rel}")
    elif "brand" in config and brand is not None:
        errors.append("config.brand must be a JSON object")

    yt_cfg = config.get("youtube")
    if isinstance(yt_cfg, dict):
        if "made_for_kids" in yt_cfg and not isinstance(yt_cfg["made_for_kids"], bool):
            errors.append("config.youtube.made_for_kids must be a boolean")
        if "channel_id" in yt_cfg and yt_cfg["channel_id"] is not None:
            if not isinstance(yt_cfg["channel_id"], str) or not yt_cfg["channel_id"].strip():
                errors.append("config.youtube.channel_id must be a non-empty string")
        if "default_language" in yt_cfg and yt_cfg["default_language"] is not None:
            if not isinstance(yt_cfg["default_language"], str) or not yt_cfg["default_language"].strip():
                errors.append("config.youtube.default_language must be a non-empty string")
        if "id_tag_prefix" in yt_cfg and yt_cfg["id_tag_prefix"] is not None:
            if not isinstance(yt_cfg["id_tag_prefix"], str) or not yt_cfg["id_tag_prefix"].strip():
                errors.append("config.youtube.id_tag_prefix must be a non-empty string")
    elif "youtube" in config and yt_cfg is not None:
        errors.append("config.youtube must be a JSON object")

    media_cfg = config.get("media")
    if isinstance(media_cfg, dict):
        if "github_release" in media_cfg and media_cfg["github_release"] is not None:
            if not isinstance(media_cfg["github_release"], str) or not media_cfg["github_release"].strip():
                errors.append("config.media.github_release must be a non-empty string")
        if "asset_pattern" in media_cfg and media_cfg["asset_pattern"] is not None:
            if not isinstance(media_cfg["asset_pattern"], str) or not media_cfg["asset_pattern"].strip():
                errors.append("config.media.asset_pattern must be a non-empty string")
            else:
                try:
                    media_cfg["asset_pattern"].format(id="sample")
                except Exception as exc:
                    errors.append(f"Invalid config.media.asset_pattern: {exc}")
    elif "media" in config and media_cfg is not None:
        errors.append("config.media must be a JSON object")

    fleet_cfg = config.get("fleet")
    if isinstance(fleet_cfg, dict):
        policy = fleet_cfg.get("on_peer_incident")
        if policy is not None and str(policy).strip().lower() not in VALID_PEER_POLICIES:
            errors.append(f"config.fleet.on_peer_incident must be one of {sorted(VALID_PEER_POLICIES)}")
    elif "fleet" in config and fleet_cfg is not None:
        errors.append("config.fleet must be a JSON object")

    learning_cfg = config.get("learning")
    if isinstance(learning_cfg, dict):
        lp = learning_cfg.get("policy")
        if lp is not None and str(lp).strip().lower() not in VALID_LEARNING_POLICIES:
            errors.append(f"config.learning.policy must be one of {sorted(VALID_LEARNING_POLICIES)}")
        ag = learning_cfg.get("arm_granularity")
        if ag is not None and str(ag).strip().lower() not in VALID_ARM_GRANULARITIES:
            errors.append(f"config.learning.arm_granularity must be one of {sorted(VALID_ARM_GRANULARITIES)}")
        if "checkpoints_hours" in learning_cfg and learning_cfg["checkpoints_hours"] is not None:
            cps = learning_cfg["checkpoints_hours"]
            if not isinstance(cps, list) or not cps or any(not isinstance(h, int) or h < 1 for h in cps):
                errors.append("config.learning.checkpoints_hours must be a non-empty list of positive integers")
        if "exploration_floor" in learning_cfg and learning_cfg["exploration_floor"] is not None:
            try:
                ef = float(learning_cfg["exploration_floor"])
                if not (0.0 <= ef <= 1.0):
                    errors.append("config.learning.exploration_floor must be between 0.0 and 1.0")
            except (TypeError, ValueError):
                errors.append("config.learning.exploration_floor must be a number")
        if "discount" in learning_cfg and learning_cfg["discount"] is not None:
            try:
                dc = float(learning_cfg["discount"])
                if not (0.0 < dc <= 1.0):
                    errors.append("config.learning.discount must be in (0.0, 1.0]")
            except (TypeError, ValueError):
                errors.append("config.learning.discount must be a number")
    elif "learning" in config and learning_cfg is not None:
        errors.append("config.learning must be a JSON object")

    cadence = config.get("cadence")
    if isinstance(cadence, dict):
        rp = cadence.get("repeat_policy")
        if rp is not None and str(rp).strip().lower() not in VALID_REPEAT_POLICIES:
            errors.append(f"config.cadence.repeat_policy must be one of {sorted(VALID_REPEAT_POLICIES)}")
        if "max_cycles" in cadence and cadence["max_cycles"] is not None:
            try:
                if int(cadence["max_cycles"]) < 1:
                    errors.append("config.cadence.max_cycles must be >= 1")
            except (TypeError, ValueError):
                errors.append("config.cadence.max_cycles must be an integer")
        _lint_slots(cadence.get("slots"), "config.cadence.slots", errors)
        adaptive = cadence.get("adaptive")
        if isinstance(adaptive, dict):
            if "rates" in adaptive and adaptive["rates"] is not None:
                if not isinstance(adaptive["rates"], list) or not adaptive["rates"]:
                    errors.append("config.cadence.adaptive.rates must be a non-empty list of positive integers")
                else:
                    for r in adaptive["rates"]:
                        try:
                            if int(r) < 1:
                                errors.append(f"Invalid rate in config.cadence.adaptive.rates: {r!r}")
                        except (TypeError, ValueError):
                            errors.append(f"Invalid rate in config.cadence.adaptive.rates: {r!r}")
            _lint_slots(adaptive.get("slots"), "config.cadence.adaptive.slots", errors)
        elif "adaptive" in cadence and adaptive is not None:
            errors.append("config.cadence.adaptive must be a JSON object")
    elif "cadence" in config and cadence is not None:
        errors.append("config.cadence must be a JSON object")

    sources = config.get("sources")
    if isinstance(sources, dict):
        if check_media:
            for name, src_rel in sources.items():
                if not isinstance(src_rel, str) or not src_rel.strip():
                    errors.append(f"Invalid source path for config.sources.{name}")
                elif not _resolve_under_root(root, src_rel.strip()).is_file():
                    errors.append(f"Missing source file for '{name}': {src_rel}")
    elif "sources" in config and sources is not None:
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

    needs_default_source = False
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

        if "language" in post and post["language"] is not None:
            if not isinstance(post["language"], str) or not post["language"].strip():
                errors.append(f"Post '{label}' language must be a non-empty string")

        if "made_for_kids" in post and not isinstance(post["made_for_kids"], bool):
            errors.append(f"Post '{label}' made_for_kids must be a boolean")

        kind = _post_media_kind(pack, post)
        if kind is None:
            errors.append(
                f"Post '{label}' must define 'segments', a local 'video' path, "
                "or a GitHub Release clip ('release_asset' / config.media.github_release)"
            )
            continue

        if kind == "video":
            video_rel = post["video"].strip()
            if check_media and not _resolve_under_root(root, video_rel).is_file():
                errors.append(f"Post '{label}' references missing video file: {video_rel}")
            continue

        if kind == "release_asset":
            release_tag, asset_name, _ = resolve_release_asset(pack, post)
            if not release_tag:
                errors.append(
                    f"Post '{label}' uses release_asset '{asset_name}' without config.media.github_release or post.release_tag"
                )
            continue

        # kind == "segments"
        if check_media and post.get("source"):
            try:
                post_source = resolve_source(pack, post)
                if not post_source.is_file():
                    errors.append(f"Post '{label}' references missing source file: {post['source']}")
            except ValueError as exc:
                errors.append(f"Post '{label}' source error: {exc}")

        segments = post.get("segments") or []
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

            if seg.get("source"):
                if check_media:
                    try:
                        seg_source = resolve_source(pack, seg)
                        if not seg_source.is_file():
                            errors.append(
                                f"Post '{label}' segment {seg_idx} references missing source file: {seg['source']}"
                            )
                    except ValueError as exc:
                        errors.append(f"Post '{label}' segment {seg_idx} source error: {exc}")
            elif not post.get("source"):
                needs_default_source = True

    if needs_default_source:
        if not isinstance(sources, dict) or "default" not in sources:
            errors.append("config.sources must include a 'default' entry when segments omit explicit sources")

    return errors


def lint_app_pack(app_root, check_media=True, marketing_dir="marketing"):
    pack = load_app_pack(app_root, marketing_dir=marketing_dir)
    paths = pack["paths"]
    errors = []
    if not paths["config"].is_file():
        errors.append(f"Missing config file: {paths['config']}")
    if not paths["queue"].is_file():
        errors.append(f"Missing queue file: {paths['queue']}")
    errors.extend(lint_pack(pack, check_media=check_media))
    return errors


def lint_game_pack(game_root, check_media=True, marketing_dir="marketing"):
    return lint_app_pack(game_root, check_media=check_media, marketing_dir=marketing_dir)
