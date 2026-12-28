"""Every post ever published, most viewed first, in pages the iPhone app loads as it scrolls."""
from engine.analytics import extract_youtube_video_id

PAGE_SIZE = 200


def published_posts(pack):
    """One game's posts. A post YouTube has not counted yet has no views."""
    titles = {post["id"]: post.get("title") for post in pack["queue"].get("posts") or []}
    videos = pack["metrics"].get("videos") or {}
    posts = []
    for entry in pack["history"]:
        on_youtube = entry["target"] == "youtube"
        video = (entry.get("video_id") or extract_youtube_video_id(entry.get("url"))) if on_youtube else None
        posts.append({
            "slug": pack["config"]["slug"],
            "app_name": pack["config"]["name"],
            "post_id": entry["post_id"],
            "title": titles.get(entry["post_id"]) or entry["post_id"],
            "target": entry["target"],
            "url": entry.get("url"),
            "video_id": video,
            "studio_url": f"https://studio.youtube.com/video/{video}/edit" if video else None,
            "published_at": entry["published_at"],
            "views": videos.get(video, {}).get("views"),
        })
    return posts


def post_pages(posts):
    """At least one page, each saying how many posts there are in all."""
    ranked = sorted(posts, key=lambda post: (-(post["views"] if post["views"] is not None else -1), post["published_at"]))
    starts = range(0, max(len(ranked), 1), PAGE_SIZE)
    return [{"total": len(ranked), "posts": ranked[start:start + PAGE_SIZE]} for start in starts]
