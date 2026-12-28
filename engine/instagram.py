"""Posting to Instagram with its official API. Never scrapes pages."""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

HOST = "https://graph.instagram.com"
API = f"{HOST}/v27.0"
CAPTION_LIMIT = 2200
CHECK_SECONDS = 10
CHECKS = 30


class InstagramError(RuntimeError):
    pass


def ask(url, params, method="GET", urlopen=urllib.request.urlopen):
    query = urllib.parse.urlencode(params)
    request = (
        urllib.request.Request(url, data=query.encode("utf-8"), method="POST")
        if method == "POST" else urllib.request.Request(f"{url}?{query}")
    )
    try:
        with urlopen(request, timeout=60) as reply:
            return json.loads(reply.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # Only Instagram's own words: the address holds the token.
        raise InstagramError(f"Instagram answered {exc.code}: {exc.read().decode('utf-8', 'replace')[:300]}") from None


def publish_reel(user_id, token, video_url, caption, urlopen=urllib.request.urlopen, sleep=time.sleep):
    """Post a video Instagram can fetch at `video_url`. Returns the post's address and id."""
    made = ask(
        f"{API}/{user_id}/media",
        {"media_type": "REELS", "video_url": video_url, "caption": caption[:CAPTION_LIMIT], "access_token": token},
        method="POST", urlopen=urlopen,
    )["id"]
    for _ in range(CHECKS):
        status = ask(f"{API}/{made}", {"fields": "status_code,status", "access_token": token}, urlopen=urlopen)
        if status["status_code"] == "FINISHED":
            break
        if status["status_code"] != "IN_PROGRESS":
            raise InstagramError(f"Instagram could not use the video: {status}")
        print("Instagram is preparing the video", flush=True)
        sleep(CHECK_SECONDS)
    else:
        raise InstagramError(f"Instagram was still preparing the video after {CHECKS * CHECK_SECONDS} seconds")
    media = ask(f"{API}/{user_id}/media_publish", {"creation_id": made, "access_token": token}, method="POST", urlopen=urlopen)["id"]
    return ask(f"{API}/{media}", {"fields": "permalink", "access_token": token}, urlopen=urlopen)["permalink"], media
