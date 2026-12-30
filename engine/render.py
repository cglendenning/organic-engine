import argparse
import hashlib
import math
import shutil
import subprocess
import tempfile
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

from engine.config import load_app_pack, parse_hex_rgb, resolve_source

DEFAULT_PALETTE = {
    "bg": (4, 9, 12),
    "primary": (255, 184, 71),
    "accent": (255, 92, 20),
    "text": (255, 255, 255),
    "muted": (199, 219, 224),
}

# English and Japanese letters only, so the band looks the same on every computer that posts.
ROUTE_FONT = Path(__file__).resolve().parent / "fonts" / "route.ttf"
ROUTE_BOX = (48, 1322, 900, 1450)
ROUTE_YELLOW = (255, 214, 10)

ENCODE_ARGS = [
    "-c:v", "libx264",
    "-profile:v", "high",
    "-pix_fmt", "yuv420p",
    "-r", "30",
    "-crf", "19",
    "-preset", "medium",
]
# Share of the letter height. Below this, words are hard to tell apart on a phone.
NARROWEST_SPACE = 0.15


def _resolve_brand_asset(root, rel_path):
    if not isinstance(rel_path, str) or not rel_path.strip():
        return None
    candidate = Path(rel_path.strip())
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    return resolved if resolved.is_file() else None


def _resolve_music(root, music):
    """The files that play together. A game that keeps its instruments apart names them all."""
    paths = [_resolve_brand_asset(root, part) for part in (music if isinstance(music, list) else [music])]
    return [path for path in paths if path]


def _extract_brand(pack):
    root = Path(pack["root"]).resolve()
    config = pack.get("config") if isinstance(pack.get("config"), dict) else {}
    raw_brand = config.get("brand") if isinstance(config.get("brand"), dict) else {}

    colors = {}
    for key, fallback in DEFAULT_PALETTE.items():
        if key in raw_brand and raw_brand[key] is not None:
            colors[key] = parse_hex_rgb(raw_brand[key])
        else:
            colors[key] = fallback

    font_path = _resolve_brand_asset(root, raw_brand.get("font"))
    raw_variants = raw_brand.get("end_variants")
    end_variants = [str(v).strip() for v in raw_variants if str(v).strip()] if isinstance(raw_variants, list) else []

    title_str = str(raw_brand.get("title") or config.get("name") or "APP")
    return {
        "title": title_str,
        "cta": str(raw_brand.get("cta") or "DOWNLOAD NOW"),
        "search_cta": str(raw_brand.get("search_cta") or "").strip(),
        "default_badge": str(raw_brand.get("default_badge") or "DOWNLOAD"),
        "bg": colors["bg"],
        "primary": colors["primary"],
        "accent": colors["accent"],
        "text": colors["text"],
        "muted": colors["muted"],
        "font": str(font_path) if font_path else None,
        "music": _resolve_music(root, raw_brand.get("music")),
        "end_variants": end_variants,
    }


def _load_font(font_path, size):
    if font_path:
        return ImageFont.truetype(font_path, size)
    for fallback in (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        if Path(fallback).is_file():
            return ImageFont.truetype(fallback, size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def fit_font(font_path, text, max_w, max_h, start_size):
    size = start_size
    while size > 20:
        font = _load_font(font_path, size)
        bb = font.getbbox(text)
        if (bb[2] - bb[0]) <= max_w and (bb[3] - bb[1]) <= max_h:
            return font, bb
        size -= 2
    font = _load_font(font_path, 20)
    return font, font.getbbox(text)


def space_words(font_path, text):
    """Widen the spaces of a font whose words would otherwise run together."""
    width = _load_font(font_path, 100).getlength(" ")
    return text.replace(" ", " " * max(1, math.ceil(NARROWEST_SPACE * 100 / width)))


def wrap_lines(text, max_chars=22):
    words = text.split()
    lines = []
    current = []
    for word in words:
        candidate = " ".join(current + [word])
        if current and len(candidate) > max_chars:
            lines.append(" ".join(current))
            current = [word]
        else:
            current.append(word)
    if current:
        lines.append(" ".join(current))
    return lines[:2]


def draw_centered_block(draw, font_path, lines, w, box_y, box_h, color, max_size, stroke_w=7):
    total_lines = len(lines)
    slot_h = box_h // max(1, total_lines)
    rendered = []
    for line in lines:
        line = space_words(font_path, line)
        font, bb = fit_font(font_path, line, int(w * 0.90), int(slot_h * 0.80), max_size)
        rendered.append((line, font, bb))
    total_h = sum(bb[3] - bb[1] for _, _, bb in rendered) + (total_lines - 1) * 14
    cursor_y = box_y + (box_h - total_h) // 2
    fill_rgba = color + (255,) if draw.mode == "RGBA" else color
    stroke_rgba = (0, 0, 0, 240) if draw.mode == "RGBA" else (0, 0, 0)
    for line, font, bb in rendered:
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        x = (w - tw) // 2 - bb[0]
        y = cursor_y - bb[1]
        draw.text((x, y), line, font=font, fill=fill_rgba, stroke_width=stroke_w, stroke_fill=stroke_rgba)
        cursor_y += th + 14


def build_overlay_png(out_path, w, h, top_text, bottom_text, badge_text, brand):
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    font_path = brand["font"]

    if top_text:
        draw.rectangle([0, 72, w, 392], fill=brand["bg"] + (185,))
        draw.rectangle([90, 386, w - 90, 392], fill=brand["accent"] + (235,))
        draw_centered_block(draw, font_path, wrap_lines(top_text.upper(), 18), w, 96, 276, brand["primary"], 86, stroke_w=7)

    if badge_text:
        pill_w, pill_h = 620, 72
        px = (w - pill_w) // 2
        py = 1455
        draw.rounded_rectangle([px, py, px + pill_w, py + pill_h], radius=14, fill=brand["accent"] + (235,))
        badge = space_words(font_path, badge_text.upper())
        font, bb = fit_font(font_path, badge, pill_w - 40, pill_h - 18, 42)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        draw.text(
            (px + (pill_w - tw) // 2 - bb[0], py + (pill_h - th) // 2 - bb[1]),
            badge,
            font=font,
            fill=brand["text"] + (255,),
        )

    if bottom_text:
        draw.rectangle([0, 1555, w, 1735], fill=brand["bg"] + (190,))
        draw_centered_block(draw, font_path, wrap_lines(bottom_text.upper(), 24), w, 1568, 152, brand["text"], 52, stroke_w=5)

    img.save(out_path, "PNG")


def build_endcard_mp4(work_dir, w, h, dur, subtitle, out_path, brand):
    png = work_dir / "endcard.png"
    img = Image.new("RGB", (w, h), brand["bg"])
    draw = ImageDraw.Draw(img)
    font_path = brand["font"]

    draw.rectangle([120, int(h * 0.30), w - 120, int(h * 0.30) + 8], fill=brand["accent"])
    draw_centered_block(draw, font_path, [brand["title"].upper()], w, int(h * 0.32), 185, brand["text"], 132, stroke_w=0)
    draw_centered_block(draw, font_path, wrap_lines(subtitle.upper(), 22), w, int(h * 0.44), 140, brand["primary"], 62, stroke_w=0)

    search_cta = brand.get("search_cta") or ""
    if search_cta:
        pill_x1, pill_x2 = 88, w - 88
        pill_y1, pill_y2 = int(h * 0.55), int(h * 0.55) + 104
        draw.rounded_rectangle([pill_x1, pill_y1, pill_x2, pill_y2], radius=20, fill=brand["accent"])
        draw_centered_block(
            draw, font_path, wrap_lines(search_cta.upper(), 28), w, pill_y1 + 8, pill_y2 - pill_y1 - 16, brand["text"], 42, stroke_w=0
        )
        draw_centered_block(draw, font_path, [brand["cta"].upper()], w, int(h * 0.63), 80, brand["muted"], 36, stroke_w=0)
        draw.rectangle([120, int(h * 0.70), w - 120, int(h * 0.70) + 8], fill=brand["accent"])
    else:
        draw_centered_block(draw, font_path, [brand["cta"].upper()], w, int(h * 0.58), 90, brand["muted"], 40, stroke_w=0)
        draw.rectangle([120, int(h * 0.66), w - 120, int(h * 0.66) + 8], fill=brand["accent"])
    img.save(png, "PNG")

    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-y",
            "-loop", "1", "-t", f"{dur:.2f}", "-i", str(png),
            "-vf", f"fps=30,scale={w}:{h},setsar=1",
            "-an", *ENCODE_ARGS, str(out_path),
        ],
        check=True,
    )


def build_route_png(out_path, lines):
    """Draw the way to the download on a dark band, above the channel name and left of the buttons of a Short."""
    img = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    left, top, right, bottom = ROUTE_BOX
    draw.rounded_rectangle(ROUTE_BOX, radius=24, fill=(0, 0, 0, 215))
    slot = (bottom - top - 12) // len(lines)
    for index, (line, color) in enumerate(zip(lines, (ROUTE_YELLOW, (255, 255, 255)))):
        font, box = fit_font(str(ROUTE_FONT), line, right - left - 48, slot - 6, 60)
        x = left + (right - left - (box[2] - box[0])) // 2 - box[0]
        y = top + 6 + slot * index + (slot - (box[3] - box[1])) // 2 - box[1]
        draw.text((x, y), line, font=font, fill=color + (255,))
    img.save(out_path, "PNG")


def stamp_route(video_path, lines, out_path):
    """Copy a finished Short with the way to the download on screen from its first frame to its last."""
    with tempfile.TemporaryDirectory(prefix="route-") as folder:
        band = Path(folder) / "route.png"
        build_route_png(band, lines)
        subprocess.run(
            [
                "ffmpeg", "-loglevel", "error", "-y", "-i", str(video_path), "-i", str(band),
                "-filter_complex", "[1:v][0:v]scale2ref[band][video];[video][band]overlay=0:0,setsar=1[v]",
                "-map", "[v]", "-map", "0:a?", *ENCODE_ARGS, "-c:a", "copy", "-movflags", "+faststart", str(out_path),
            ],
            check=True,
        )
    return Path(out_path)


def crop_filter_for_mode(mode, w, h):
    if mode == "zoom_left":
        fh = 900
        return (
            f"scale={w}:{fh}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={w}:{fh}:max(0\\,(iw-{w})/2-140):(ih-{fh})/2"
        )
    if mode == "zoom_right":
        fh = 900
        return (
            f"scale={w}:{fh}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={w}:{fh}:min(iw-{w}\\,(iw-{w})/2+140):(ih-{fh})/2"
        )
    if mode == "punch_in":
        fh = 1040
        return (
            f"scale={w}:{fh}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={w}:{fh}:(iw-{w})/2:(ih-{fh})/2"
        )
    if mode == "fit_wide":
        return f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos"
    if mode == "fill_vertical":
        return f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h}"
    fh = 880
    return (
        f"scale={w}:{fh}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={w}:{fh}:(iw-{w})/2:(ih-{fh})/2"
    )


def probe_duration(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        text=True,
    ).strip()
    return float(out)


def _resolve_segment_source(pack, recipe, seg):
    if isinstance(seg, dict) and isinstance(seg.get("source"), str) and seg["source"].strip():
        return resolve_source(pack, seg)
    return resolve_source(pack, recipe)


def _select_end_subtitle(brand, recipe, cycle):
    variants = []
    recipe_sub = recipe.get("end_subtitle")
    if isinstance(recipe_sub, str) and recipe_sub.strip():
        variants.append(recipe_sub.strip())
    for item in brand["end_variants"]:
        if item not in variants:
            variants.append(item)
    if not variants:
        variants.append(brand["cta"])
    return variants[cycle % len(variants)]


def render_short(pack, recipe, out_path, cycle=0):
    w, h = 1080, 1920
    brand = _extract_brand(pack)
    config = pack.get("config") if isinstance(pack.get("config"), dict) else {}
    slug = str(config.get("slug") or "app")
    post_id = str(recipe.get("id") or "post")

    segments = recipe.get("segments") or [
        {
            "start": 0.5,
            "dur": 4.5,
            "mode": "zoom_center",
            "top": recipe.get("hook_top", brand["title"]),
            "bottom": recipe.get("hook_bottom", brand["cta"]),
            "badge": recipe.get("badge", brand["title"]),
        },
        {
            "start": 10.5,
            "dur": 4.5,
            "mode": "zoom_right",
            "top": recipe.get("mid_top", brand["title"]),
            "bottom": recipe.get("hook_bottom", brand["cta"]),
            "badge": recipe.get("badge", brand["title"]),
        },
        {
            "start": 22.0,
            "dur": 3.0,
            "mode": "fit_wide",
            "top": brand["title"],
            "bottom": brand["cta"],
            "badge": brand["default_badge"],
        },
    ]

    duration_cache = {}
    work = Path(tempfile.mkdtemp(prefix=f"{slug}-short-"))
    try:
        parts = []
        shift = (cycle % 5) * 0.35
        sat = 1.0 + ((cycle % 3) * 0.03)

        for idx, seg in enumerate(segments):
            src_path = _resolve_segment_source(pack, recipe, seg)
            src_key = str(src_path)
            if src_key not in duration_cache:
                duration_cache[src_key] = probe_duration(src_path)
            src_dur = duration_cache[src_key]

            dur = float(seg["dur"])
            raw_start = float(seg["start"]) + (shift if dur <= 6.0 else shift * 0.5)
            start = max(0.0, min(raw_start, max(0.0, src_dur - dur - 0.2)))
            mode = seg.get("mode", "zoom_center")
            fg_filter = crop_filter_for_mode(mode, w, h)

            overlay_png = work / f"ov_{idx}.png"
            caption_text = str(seg.get("caption") or "").strip()
            top_text = str(seg.get("top") or "").strip()
            bottom_text = str(seg.get("bottom") or "").strip()
            badge_text = str(seg.get("badge") or "").strip()
            if caption_text:
                if not top_text:
                    top_text = caption_text
                elif not bottom_text:
                    bottom_text = caption_text
            build_overlay_png(
                overlay_png,
                w,
                h,
                top_text,
                bottom_text,
                badge_text,
                brand,
            )

            seg_out = work / f"seg_{idx}.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-loglevel", "error", "-y",
                    "-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-i", src_key,
                    "-i", str(overlay_png),
                    "-filter_complex",
                    f"[0:v]fps=30,eq=saturation={sat:.2f},split[a][b];"
                    f"[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=26:2,eq=brightness=-0.26[bg];"
                    f"[b]{fg_filter}[fg];"
                    f"[bg][fg]overlay=(W-w)/2:(H-h)/2[mid];"
                    f"[mid][1:v]overlay=0:0,setsar=1[v]",
                    "-map", "[v]", "-an", *ENCODE_ARGS, str(seg_out),
                ],
                check=True,
            )
            parts.append(seg_out)

        end_sub = _select_end_subtitle(brand, recipe, cycle)
        end_mp4 = work / "end.mp4"
        build_endcard_mp4(work, w, h, 2.2, end_sub, end_mp4, brand)
        parts.append(end_mp4)

        concat_file = work / "concat.txt"
        concat_file.write_text("\n".join(f"file '{p.as_posix()}'" for p in parts) + "\n", encoding="utf-8")
        total = sum(probe_duration(p) for p in parts)
        fade_st = max(0.0, total - 1.4)

        out_target = Path(out_path)
        out_target.parent.mkdir(parents=True, exist_ok=True)

        music = brand["music"]
        if music:
            music_dur = min(probe_duration(path) for path in music)
            max_offset = max(1, min(38, int(music_dur)))
            digest = hashlib.sha256(f"{slug}:{post_id}:{cycle}".encode("utf-8")).hexdigest()
            music_offset = int(digest[:6], 16) % max_offset
            inputs = [arg for path in music for arg in ("-stream_loop", "-1", "-ss", str(music_offset), "-i", str(path))]
            together = "".join(f"[{n}:a]" for n in range(1, len(music) + 1))
            if len(music) > 1:
                together += f"amix=inputs={len(music)}:normalize=0,"
            subprocess.run(
                [
                    "ffmpeg", "-loglevel", "error", "-y",
                    "-f", "concat", "-safe", "0", "-i", str(concat_file),
                    *inputs,
                    "-filter_complex", f"{together}atrim=0:{total:.3f},afade=t=out:st={fade_st:.3f}:d=1.4,volume=0.82[a]",
                    "-map", "0:v", "-map", "[a]",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
                    "-shortest", "-movflags", "+faststart", str(out_target),
                ],
                check=True,
            )
        else:
            subprocess.run(
                [
                    "ffmpeg", "-loglevel", "error", "-y",
                    "-f", "concat", "-safe", "0", "-i", str(concat_file),
                    "-f", "lavfi", "-t", f"{total:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                    "-map", "0:v", "-map", "1:a",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
                    "-shortest", "-movflags", "+faststart", str(out_target),
                ],
                check=True,
            )
    finally:
        shutil.rmtree(work, ignore_errors=True)

    return Path(out_path)


def main():
    parser = argparse.ArgumentParser(description="Render a 1080x1920 vertical video from an app marketing pack")
    parser.add_argument("--app-root", "--game-root", dest="app_root", default=".")
    parser.add_argument("--marketing-dir", default="marketing")
    parser.add_argument("--post-id", required=True)
    parser.add_argument("--cycle", type=int, default=0)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    pack = load_app_pack(args.app_root, marketing_dir=args.marketing_dir)
    posts = pack["queue"].get("posts", []) if isinstance(pack["queue"], dict) else []
    recipe = next((p for p in posts if p.get("id") == args.post_id), None)
    if recipe is None:
        raise SystemExit(f"Post id not found: {args.post_id}")
    out = render_short(pack, recipe, args.out, cycle=args.cycle)
    print(f"Rendered {out} ({round(out.stat().st_size / (1024 * 1024), 2)} MB, {probe_duration(out):.2f}s)")


if __name__ == "__main__":
    main()
