import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

YOUTUBE_SCOPE = (
    "https://www.googleapis.com/auth/youtube.upload "
    "https://www.googleapis.com/auth/youtube.readonly "
    "https://www.googleapis.com/auth/youtube.force-ssl "
    "https://www.googleapis.com/auth/yt-analytics.readonly"
)
YOUTUBE_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"
YOUTUBE_ANALYTICS_API_URL = "https://youtubeanalytics.googleapis.com/v2/reports"
YOUTUBE_UPLOAD_URL = (
    "https://www.googleapis.com/upload/youtube/v3/videos"
    "?uploadType=resumable&part=snippet,status"
)
DEFAULT_ID_TAG_PREFIX = "organic-id:"


class YouTubeError(RuntimeError):
    def __init__(self, message, reason=None, status_code=None):
        super().__init__(message)
        self.reason = reason
        self.status_code = status_code


class ChannelMismatchError(YouTubeError):
    pass


def parse_api_error_reason(error):
    status_code = getattr(error, "code", None)
    body = b""
    try:
        if hasattr(error, "read"):
            body = error.read() or b""
    except Exception:
        body = b""

    if body:
        try:
            payload = json.loads(body.decode("utf-8", errors="ignore"))
            detail = payload.get("error", {})
            if isinstance(detail, str) and detail.strip():
                return detail.strip()
            if isinstance(detail, dict):
                errors = detail.get("errors")
                if isinstance(errors, list):
                    for item in errors:
                        if isinstance(item, dict) and item.get("reason"):
                            return str(item["reason"])
                if detail.get("message"):
                    return str(detail["message"])
        except Exception:
            pass

    if status_code is not None:
        return f"HTTP {status_code}"
    return str(error) or "unknown_error"


def request_access_token(client_id, client_secret, refresh_token, urlopen=urllib.request.urlopen):
    body = urllib.parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }).encode("utf-8")
    req = urllib.request.Request(
        YOUTUBE_TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        reason = parse_api_error_reason(exc)
        raise YouTubeError(f"YouTube OAuth token refresh failed: {reason}", reason=reason, status_code=exc.code) from exc
    token = data.get("access_token")
    if not token:
        raise YouTubeError("YouTube OAuth token response did not include access_token")
    return token


class YouTubeClient:
    """Official YouTube Data API v3 client. Never scrapes public HTML pages."""

    def __init__(
        self,
        access_token=None,
        api_key=None,
        client_id=None,
        client_secret=None,
        refresh_token=None,
        urlopen=urllib.request.urlopen,
    ):
        self.urlopen = urlopen
        self.api_key = api_key
        if access_token:
            self.access_token = access_token
        elif client_id and client_secret and refresh_token:
            self.access_token = request_access_token(
                client_id, client_secret, refresh_token, urlopen=urlopen
            )
        else:
            self.access_token = None

    def _auth_headers(self):
        if self.access_token:
            return {"Authorization": f"Bearer {self.access_token}"}
        return {}

    def get(self, resource, **params):
        query_params = {k: v for k, v in params.items() if v is not None and v != ""}
        headers = self._auth_headers()
        if not self.access_token:
            if self.api_key:
                query_params["key"] = self.api_key
            else:
                raise YouTubeError("YouTube API requires an OAuth access token or YOUTUBE_API_KEY")
        url = f"{YOUTUBE_API_BASE}/{resource}?{urllib.parse.urlencode(query_params)}"
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with self.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            reason = parse_api_error_reason(exc)
            raise YouTubeError(f"YouTube API GET {resource} failed: {reason}", reason=reason, status_code=exc.code) from exc

    def get_channel(self):
        if not self.access_token:
            raise YouTubeError("OAuth access token is required to inspect authenticated channel")
        payload = self.get("channels", part="id,contentDetails,status", mine="true")
        items = payload.get("items") or []
        if len(items) != 1:
            raise ChannelMismatchError(
                f"Expected exactly 1 YouTube channel for this login, found {len(items)}",
                reason="unexpectedChannelCount",
            )
        ch = items[0]
        uploads_playlist = (
            ch.get("contentDetails", {})
            .get("relatedPlaylists", {})
            .get("uploads")
        )
        long_uploads = ch.get("status", {}).get("longUploadsStatus")
        return {
            "id": ch["id"],
            "uploads_playlist_id": uploads_playlist,
            "long_uploads_status": long_uploads,
        }

    def verify_channel(self, expected_channel_id):
        expected = str(expected_channel_id or "").strip()
        if not expected:
            raise ChannelMismatchError(
                "Missing expected YouTube channel ID. Set YOUTUBE_CHANNEL_ID secret or "
                "config.youtube.channel_id to prevent uploading to the wrong channel.",
                reason="missingExpectedChannelId",
            )
        info = self.get_channel()
        if info["id"] != expected:
            raise ChannelMismatchError(
                f"YouTube login belongs to channel '{info['id']}', expected '{expected}'. "
                "Refusing to proceed to prevent cross-channel posting.",
                reason="channelMismatch",
            )
        return info

    def fetch_videos_by_id(self, video_ids, part="snippet,statistics,status"):
        unique_ids = []
        seen = set()
        for vid in video_ids:
            cleaned = str(vid or "").strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                unique_ids.append(cleaned)
        videos = []
        for offset in range(0, len(unique_ids), 50):
            batch = unique_ids[offset:offset + 50]
            payload = self.get("videos", part=part, id=",".join(batch))
            videos.extend(payload.get("items") or [])
        return videos

    def list_uploads(self, uploads_playlist_id, known_video_ids=()):
        identifiers = []
        seen = set()
        if uploads_playlist_id:
            page_token = ""
            while True:
                payload = self.get(
                    "playlistItems",
                    part="contentDetails",
                    playlistId=uploads_playlist_id,
                    maxResults=50,
                    pageToken=page_token,
                )
                for item in payload.get("items") or []:
                    vid = item.get("contentDetails", {}).get("videoId")
                    if vid and vid not in seen:
                        seen.add(vid)
                        identifiers.append(vid)
                page_token = payload.get("nextPageToken") or ""
                if not page_token:
                    break
        for vid in known_video_ids:
            cleaned = str(vid or "").strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                identifiers.append(cleaned)
        if not identifiers:
            return []
        return self.fetch_videos_by_id(identifiers, part="snippet,statistics,status")

    def fetch_video_retention(self, video_ids, start_date=None, end_date=None):
        """Fetch official YouTube Analytics API v2 retention & subscriber metrics per video.

        Returns {video_id: {avg_view_duration_s, avg_view_pct, estimated_minutes_watched, subscribers_gained}}.
        Requires OAuth token with yt-analytics.readonly scope. Never scrapes HTML.
        """
        if not self.access_token:
            return {}
        unique_ids = []
        seen = set()
        for vid in video_ids or []:
            cleaned = str(vid or "").strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                unique_ids.append(cleaned)
        if not unique_ids:
            return {}

        now_date = datetime.now(timezone.utc).date()
        end_str = end_date or now_date.isoformat()
        start_str = start_date or f"{now_date.year - 1}-{now_date.month:02d}-{now_date.day:02d}"

        results = {}
        headers = self._auth_headers()
        for offset in range(0, len(unique_ids), 50):
            batch = unique_ids[offset:offset + 50]
            params = {
                "ids": "channel==MINE",
                "startDate": start_str,
                "endDate": end_str,
                "metrics": "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,subscribersGained",
                "dimensions": "video",
                "filters": f"video=={','.join(batch)}",
            }
            url = f"{YOUTUBE_ANALYTICS_API_URL}?{urllib.parse.urlencode(params)}"
            req = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with self.urlopen(req, timeout=30) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                reason = parse_api_error_reason(exc)
                raise YouTubeError(
                    f"YouTube Analytics API failed: {reason}",
                    reason=reason,
                    status_code=exc.code,
                ) from exc

            col_headers = [h.get("name") for h in (payload.get("columnHeaders") or [])]
            idx_map = {name: idx for idx, name in enumerate(col_headers) if name}
            if "video" not in idx_map:
                continue
            for row in payload.get("rows") or []:
                if not isinstance(row, list) or idx_map["video"] >= len(row):
                    continue
                vid = str(row[idx_map["video"]])
                def _num(col_name, cast=float, default=0):
                    i = idx_map.get(col_name)
                    if i is None or i >= len(row) or row[i] is None:
                        return default
                    try:
                        return cast(row[i])
                    except (TypeError, ValueError):
                        return default
                results[vid] = {
                    "avg_view_duration_s": round(_num("averageViewDuration", float, 0.0), 2),
                    "avg_view_pct": round(_num("averageViewPercentage", float, 0.0), 2),
                    "estimated_minutes_watched": round(_num("estimatedMinutesWatched", float, 0.0), 2),
                    "subscribers_gained": _num("subscribersGained", int, 0),
                }
        return results

    def upload_video(
        self,
        video_path,
        title,
        description,
        tags=(),
        category_id="20",
        privacy="public",
        made_for_kids=False,
        language=None,
    ):
        if not self.access_token:
            raise YouTubeError("OAuth access token is required to upload videos")
        snippet = {
            "title": str(title)[:100],
            "description": str(description),
            "tags": list(tags),
            "categoryId": str(category_id),
        }
        if isinstance(language, str) and language.strip():
            lang = language.strip()
            snippet["defaultLanguage"] = lang
            snippet["defaultAudioLanguage"] = lang

        metadata = json.dumps({
            "snippet": snippet,
            "status": {
                "privacyStatus": str(privacy),
                "selfDeclaredMadeForKids": bool(made_for_kids),
            },
        }).encode("utf-8")

        video_bytes = video_path.read_bytes()
        init_req = urllib.request.Request(
            YOUTUBE_UPLOAD_URL,
            data=metadata,
            headers={
                "Authorization": f"Bearer {self.access_token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(len(video_bytes)),
                "X-Upload-Content-Type": "video/mp4",
            },
            method="POST",
        )
        try:
            with self.urlopen(init_req, timeout=60) as init_resp:
                upload_url = init_resp.headers.get("Location")
        except urllib.error.HTTPError as exc:
            reason = parse_api_error_reason(exc)
            raise YouTubeError(f"YouTube upload init failed: {reason}", reason=reason, status_code=exc.code) from exc

        if not upload_url:
            raise YouTubeError("YouTube API did not return a resumable upload Location header")

        put_req = urllib.request.Request(
            upload_url,
            data=video_bytes,
            headers={
                "Authorization": f"Bearer {self.access_token}",
                "Content-Type": "video/mp4",
                "Content-Length": str(len(video_bytes)),
            },
            method="PUT",
        )
        try:
            with self.urlopen(put_req, timeout=600) as put_resp:
                return json.loads(put_resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            reason = parse_api_error_reason(exc)
            raise YouTubeError(f"YouTube upload transfer failed: {reason}", reason=reason, status_code=exc.code) from exc

    def update_video_snippet(self, video_id, title, description, tags=(), category_id="20", language=None):
        """Update an existing YouTube video's snippet via official videos.update API."""
        if not self.access_token:
            raise YouTubeError("OAuth access token is required to update video snippets")
        snippet = {
            "title": str(title)[:100],
            "description": str(description),
            "tags": list(tags),
            "categoryId": str(category_id),
        }
        if isinstance(language, str) and language.strip():
            lang = language.strip()
            snippet["defaultLanguage"] = lang
            snippet["defaultAudioLanguage"] = lang
        payload = json.dumps({"id": str(video_id), "snippet": snippet}).encode("utf-8")
        req = urllib.request.Request(
            f"{YOUTUBE_API_BASE}/videos?part=snippet",
            data=payload,
            headers={
                "Authorization": f"Bearer {self.access_token}",
                "Content-Type": "application/json; charset=UTF-8",
            },
            method="PUT",
        )
        try:
            with self.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            reason = parse_api_error_reason(exc)
            raise YouTubeError(f"YouTube videos.update failed: {reason}", reason=reason, status_code=exc.code) from exc


def parse_iso_timestamp(value):
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def extract_tagged_posts(videos, id_tag_prefix=DEFAULT_ID_TAG_PREFIX):
    prefix = str(id_tag_prefix or DEFAULT_ID_TAG_PREFIX)
    posts = []
    for video in videos or []:
        if not isinstance(video, dict):
            continue
        snippet = video.get("snippet") or {}
        tags = snippet.get("tags") or []
        matching_tag = next(
            (t for t in tags if isinstance(t, str) and t.startswith(prefix) and len(t) > len(prefix)),
            None,
        )
        if not matching_tag:
            continue
        stats = video.get("statistics") or {}
        status = video.get("status") or {}
        published_at = snippet.get("publishedAt")
        posts.append({
            "post_id": matching_tag[len(prefix):],
            "video_id": video.get("id"),
            "published_at": published_at,
            "published_dt": parse_iso_timestamp(published_at),
            "views": int(stats.get("viewCount", 0) or 0),
            "likes": int(stats.get("likeCount", 0) or 0),
            "comments": int(stats.get("commentCount", 0) or 0),
            "privacy_status": status.get("privacyStatus"),
            "upload_status": status.get("uploadStatus"),
            "rejection_reason": status.get("rejectionReason"),
        })
    posts.sort(key=lambda item: item["published_dt"] or datetime.min.replace(tzinfo=timezone.utc))
    return posts
