"""Actual first-time downloads from Apple App Store Connect and Google Play.

python3 -m engine.downloads --connect    verify local Apple and Google credentials and store them in GitHub

This repository and its workflow logs are public, so download counts are only ever written to the iPhone app's
private feed. They include all traffic (organic search, links, and any paid ads), so they live in their own tab.
"""

import argparse
import base64
import csv
import gzip
import io
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from engine.clicks import WINDOW_DAYS
from engine.config import load_json, save_json
from engine.onboard import HUB_REPO, SHARED_CLIENT, run

SECRET = "STORE_DOWNLOADS_CREDENTIALS_JSON"
CREDENTIALS = SHARED_CLIENT.with_name("store-downloads-credentials.json")

APPLE_API = "https://api.appstoreconnect.apple.com/v1/salesReports"
APPLE_DEFAULT_ISSUER = "78bfbe39-6c61-4296-b086-b36925bcc396"
APPLE_DEFAULT_VENDOR = "87974470"
APPLE_DEFAULT_KEY_ID = "69GXGANMTX"
APPLE_KEYS_DIR = Path.home() / ".appstoreconnect" / "private_keys"
# Apple product types for first-time downloads (iPhone, universal, iPad).
# 3/3F/3T are re-downloads and 7/7F/7T are updates, which do not count.
APPLE_FIRST_DOWNLOAD_TYPES = frozenset({"1", "1F", "1T"})
APPLE_PARALLEL = 5

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_STORAGE_API = "https://storage.googleapis.com/storage/v1/b"
GOOGLE_STORAGE_SCOPE = "https://www.googleapis.com/auth/devstorage.read_only"
GOOGLE_DEFAULT_BUCKET = "pubsite_prod_7246083078692151234"
GOOGLE_ADC_PATH = Path.home() / ".config" / "gcloud" / "application_default_credentials.json"

MONTH_WINDOW_DAYS = 30
APPLE_LOOKBACK_DAYS = 32
GOOGLE_LOOKBACK_DAYS = 37
# Store reports publish once per day; re-fetching every 4 hours stays current without hammering Apple/Google APIs.
REFRESH_INTERVAL = timedelta(hours=4)
RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})
RETRY_DELAYS = (1.0, 3.0)


def _b64url(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _der_to_p1363(der, size=32):
    """Convert an ASN.1 DER ECDSA signature into raw R||S bytes for JWT ES256."""
    if not der or der[0] != 0x30:
        raise ValueError("Invalid DER ECDSA signature")
    idx = 2 if der[1] < 0x80 else 2 + (der[1] & 0x7F)
    parts = []
    for _ in range(2):
        if idx >= len(der) or der[idx] != 0x02:
            raise ValueError("Invalid DER integer in ECDSA signature")
        length = der[idx + 1]
        val = der[idx + 2 : idx + 2 + length].lstrip(b"\x00")
        if len(val) > size:
            raise ValueError("ECDSA integer exceeds curve size")
        parts.append(val.rjust(size, b"\x00"))
        idx += 2 + length
    return b"".join(parts)


def _sign_with_openssl(private_key, signing_input, suffix=".pem"):
    key_fd, key_path = tempfile.mkstemp(prefix="oe-key-", suffix=suffix)
    try:
        os.chmod(key_path, 0o600)
        with os.fdopen(key_fd, "w", encoding="utf-8") as handle:
            handle.write(private_key)
        return subprocess.check_output(
            ["openssl", "dgst", "-sha256", "-sign", key_path],
            input=signing_input,
        )
    finally:
        try:
            os.unlink(key_path)
        except OSError:
            pass


def _urlopen_with_retry(request, timeout=20, urlopen=urllib.request.urlopen, sleep=time.sleep):
    """Retry transient 429/5xx HTTP errors and network timeouts with short backoff."""
    attempts = len(RETRY_DELAYS) + 1
    for attempt in range(attempts):
        try:
            return urlopen(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            if exc.code in RETRYABLE_HTTP_CODES and attempt < len(RETRY_DELAYS):
                sleep(RETRY_DELAYS[attempt])
                continue
            raise
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt < len(RETRY_DELAYS):
                sleep(RETRY_DELAYS[attempt])
                continue
            raise


def mint_apple_token(issuer_id, key_id, private_key, now_ts=None):
    """Build a short-lived ES256 JWT for the App Store Connect API using OpenSSL."""
    now = int(now_ts if now_ts is not None else time.time())
    header = _b64url(json.dumps({"alg": "ES256", "kid": key_id, "typ": "JWT"}, separators=(",", ":")))
    claims = _b64url(json.dumps({
        "iss": issuer_id,
        "iat": now,
        "exp": now + 600,
        "aud": "appstoreconnect-v1",
    }, separators=(",", ":")))
    signing_input = f"{header}.{claims}".encode("ascii")
    der_sig = _sign_with_openssl(private_key, signing_input, suffix=".p8")
    return f"{header}.{claims}.{_b64url(_der_to_p1363(der_sig))}"


def mint_google_service_account_token(sa_info, scope=GOOGLE_STORAGE_SCOPE, urlopen=urllib.request.urlopen, now_ts=None):
    """Mint a non-expiring-key RS256 OAuth token from a Google service account JSON."""
    now = int(now_ts if now_ts is not None else time.time())
    token_uri = sa_info.get("token_uri") or GOOGLE_TOKEN_URL
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")))
    claims = _b64url(json.dumps({
        "iss": sa_info["client_email"],
        "scope": scope,
        "aud": token_uri,
        "iat": now,
        "exp": now + 3600,
    }, separators=(",", ":")))
    signing_input = f"{header}.{claims}".encode("ascii")
    sig = _sign_with_openssl(sa_info["private_key"], signing_input, suffix=".pem")
    assertion = f"{header}.{claims}.{_b64url(sig)}"
    body = urllib.parse.urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": assertion,
    }).encode("utf-8")
    request = urllib.request.Request(
        token_uri,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with _urlopen_with_retry(request, timeout=30, urlopen=urlopen) as reply:
        data = json.loads(reply.read().decode("utf-8"))
    token = data.get("access_token")
    if not token:
        raise ValueError("Google service account auth returned no access token.")
    return token


def refresh_google_token(google_creds, urlopen=urllib.request.urlopen):
    """Exchange either a Google service account or OAuth refresh token for a Cloud Storage access token."""
    if google_creds.get("private_key") and google_creds.get("client_email"):
        return mint_google_service_account_token(google_creds, urlopen=urlopen)
    body = urllib.parse.urlencode({
        "client_id": google_creds["client_id"],
        "client_secret": google_creds["client_secret"],
        "refresh_token": google_creds["refresh_token"],
        "grant_type": "refresh_token",
    }).encode("utf-8")
    request = urllib.request.Request(
        GOOGLE_TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with _urlopen_with_retry(request, timeout=30, urlopen=urlopen) as reply:
        data = json.loads(reply.read().decode("utf-8"))
    token = data.get("access_token")
    if not token:
        raise ValueError("Google OAuth returned no access token.")
    return token


def _discover_local_apple():
    key_id = os.environ.get("ASC_SALES_KEY_ID", APPLE_DEFAULT_KEY_ID)
    key_file = APPLE_KEYS_DIR / f"AuthKey_{key_id}.p8"
    if not key_file.is_file():
        return None
    return {
        "issuer_id": os.environ.get("ASC_ISSUER_ID", APPLE_DEFAULT_ISSUER),
        "vendor_number": os.environ.get("ASC_VENDOR_NUMBER", APPLE_DEFAULT_VENDOR),
        "key_id": key_id,
        "private_key": key_file.read_text(encoding="utf-8"),
    }


def _discover_local_google():
    if not GOOGLE_ADC_PATH.is_file():
        return None
    adc = load_json(GOOGLE_ADC_PATH, None)
    if not isinstance(adc, dict):
        return None
    if not (adc.get("client_id") and adc.get("client_secret") and adc.get("refresh_token")):
        return None
    return {
        "bucket": os.environ.get("GOOGLE_PLAY_BUCKET", GOOGLE_DEFAULT_BUCKET),
        "client_id": adc["client_id"],
        "client_secret": adc["client_secret"],
        "refresh_token": adc["refresh_token"],
    }


def load_credentials():
    """Stored Apple & Google Play reporting credentials, or None where neither is configured."""
    raw = os.environ.get(SECRET)
    if raw and raw.strip():
        return json.loads(raw)
    saved = load_json(CREDENTIALS, None)
    if isinstance(saved, dict) and (saved.get("apple") or saved.get("google")):
        return saved
    apple = _discover_local_apple()
    google = _discover_local_google()
    if apple or google:
        found = {}
        if apple:
            found["apple"] = apple
        if google:
            found["google"] = google
        return found
    return None


def store_ids(games):
    """Map each registered app to its App Store numeric ID and Google Play package name."""
    ios_by_id, android_by_slug = {}, {}
    for slug, app in games:
        links = app.get("store_links") or {}
        ios_match = re.search(r"/id(\d+)", links.get("ios") or "")
        apple_id = ios_match.group(1) if ios_match else str(app.get("app_store_id") or "").strip()
        if apple_id:
            ios_by_id[apple_id] = slug
        android_match = re.search(r"[?&]id=([\w.]+)", links.get("android") or "")
        if android_match:
            android_by_slug[slug] = android_match.group(1)
    return ios_by_id, android_by_slug


def parse_apple_sales_tsv(tsv, ios_by_id):
    """Return {slug: first_time_downloads} for one day's App Store sales summary TSV."""
    lines = [line for line in tsv.splitlines() if line.strip()]
    if not lines:
        return {}
    header = [col.strip() for col in lines[0].split("\t")]
    needed = ("Product Type Identifier", "Units", "Apple Identifier")
    if any(col not in header for col in needed):
        raise ValueError("Unexpected App Store sales report columns.")
    type_idx = header.index("Product Type Identifier")
    units_idx = header.index("Units")
    apple_idx = header.index("Apple Identifier")
    widest = max(type_idx, units_idx, apple_idx)

    counts = Counter()
    for line in lines[1:]:
        cells = line.split("\t")
        if len(cells) <= widest:
            continue
        if cells[type_idx].strip() not in APPLE_FIRST_DOWNLOAD_TYPES:
            continue
        slug = ios_by_id.get(cells[apple_idx].strip())
        if not slug:
            continue
        counts[slug] += round(float(cells[units_idx].strip() or 0))
    return dict(counts)


def _apple_error_detail(body_bytes):
    try:
        errors = json.loads(body_bytes.decode("utf-8", "replace")).get("errors") or []
        if errors and isinstance(errors[0], dict):
            return f"{errors[0].get('title', '')}: {errors[0].get('detail', '')}"
    except ValueError:
        pass
    return body_bytes.decode("utf-8", "replace")[:200]


def fetch_apple_day(token, vendor_number, day, urlopen=urllib.request.urlopen, sleep=time.sleep):
    """Fetch one day's Apple sales summary TSV, '' if no sales that day, or None if not available yet."""
    query = urllib.parse.urlencode({
        "filter[frequency]": "DAILY",
        "filter[reportType]": "SALES",
        "filter[reportSubType]": "SUMMARY",
        "filter[vendorNumber]": str(vendor_number),
        "filter[reportDate]": day.isoformat(),
        "filter[version]": "1_0",
    })
    request = urllib.request.Request(
        f"{APPLE_API}?{query}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/a-gzip"},
    )
    try:
        with _urlopen_with_retry(request, timeout=20, urlopen=urlopen, sleep=sleep) as reply:
            return gzip.decompress(reply.read()).decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = _apple_error_detail(exc.read())
        if exc.code == 404 and "not available yet" in detail.lower():
            return None
        if exc.code == 404:
            return ""
        raise RuntimeError(f"App Store Connect HTTP {exc.code}: {detail}") from exc


def read_apple_daily(apple_creds, games, today, urlopen=urllib.request.urlopen, token=None):
    """Return ({slug: {date: downloads}}, latest_reported_date) across the lookback window."""
    ios_by_id, _ = store_ids(games)
    if not ios_by_id:
        return {}, None
    bearer = token or mint_apple_token(apple_creds["issuer_id"], apple_creds["key_id"], apple_creds["private_key"])
    vendor = apple_creds["vendor_number"]
    days = [today - timedelta(days=offset) for offset in range(APPLE_LOOKBACK_DAYS)]

    def load_one(day):
        return day, fetch_apple_day(bearer, vendor, day, urlopen=urlopen)

    by_slug = {slug: {} for slug in ios_by_id.values()}
    through = None
    with ThreadPoolExecutor(APPLE_PARALLEL) as pool:
        for day, tsv in pool.map(load_one, days):
            if tsv is None:
                continue
            if through is None or day > through:
                through = day
            parsed = parse_apple_sales_tsv(tsv, ios_by_id) if tsv else {}
            for slug in by_slug:
                by_slug[slug][day] = parsed.get(slug, 0)
    return by_slug, through


def _decode_play_csv(raw_bytes):
    if raw_bytes.startswith(b"\xff\xfe"):
        return raw_bytes[2:].decode("utf-16-le")
    if raw_bytes.startswith(b"\xfe\xff"):
        return raw_bytes[2:].decode("utf-16-be")
    return raw_bytes.decode("utf-8-sig")


def parse_play_installs_csv(raw_bytes):
    """Parse {date: daily_user_installs} from one Google Play monthly overview CSV."""
    if not raw_bytes:
        return {}
    text = _decode_play_csv(raw_bytes)
    reader = csv.reader(io.StringIO(text))
    header = None
    for row in reader:
        if any(cell.strip() for cell in row):
            header = [cell.strip() for cell in row]
            break
    if not header:
        return {}
    if "Date" not in header or "Daily User Installs" not in header:
        raise ValueError("Unexpected Google Play installs report columns.")
    date_idx = header.index("Date")
    installs_idx = header.index("Daily User Installs")
    widest = max(date_idx, installs_idx)

    per_day = {}
    for row in reader:
        if len(row) <= widest or not row[date_idx].strip():
            continue
        day = date.fromisoformat(row[date_idx].strip()[:10])
        per_day[day] = int(row[installs_idx].strip() or 0)
    return per_day


def _months_between(start, end):
    months = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        months.append(f"{year}{month:02d}")
        month += 1
        if month > 12:
            year += 1
            month = 1
    return months


def fetch_play_month(token, bucket, package, year_month, urlopen=urllib.request.urlopen, sleep=time.sleep):
    """Fetch raw bytes for one package's monthly Google Play installs CSV, or b'' on 404."""
    obj = urllib.parse.quote(f"stats/installs/installs_{package}_{year_month}_overview.csv", safe="")
    url = f"{GOOGLE_STORAGE_API}/{urllib.parse.quote(bucket, safe='')}/o/{obj}?alt=media"
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with _urlopen_with_retry(request, timeout=20, urlopen=urlopen, sleep=sleep) as reply:
            return reply.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return b""
        detail = exc.read().decode("utf-8", "replace")[:200]
        raise RuntimeError(f"Google Play reports HTTP {exc.code}: {detail}") from exc


def read_google_daily(google_creds, games, today, urlopen=urllib.request.urlopen, token=None):
    """Return ({slug: {date: downloads}}, latest_reported_date) across the lookback window."""
    _, android_by_slug = store_ids(games)
    if not android_by_slug:
        return {}, None
    bearer = token or refresh_google_token(google_creds, urlopen=urlopen)
    bucket = google_creds.get("bucket") or GOOGLE_DEFAULT_BUCKET
    months = _months_between(today - timedelta(days=GOOGLE_LOOKBACK_DAYS), today)
    tasks = [(slug, pkg, ym) for slug, pkg in android_by_slug.items() for ym in months]

    def load_one(item):
        slug, pkg, ym = item
        return slug, parse_play_installs_csv(fetch_play_month(bearer, bucket, pkg, ym, urlopen=urlopen))

    by_slug = {slug: {} for slug in android_by_slug}
    through = None
    with ThreadPoolExecutor(8) as pool:
        for slug, per_day in pool.map(load_one, tasks):
            for day, count in per_day.items():
                if day <= today:
                    by_slug[slug][day] = count
                    if through is None or day > through:
                        through = day
    return by_slug, through


def _window_sum(per_day, end_day, span, offset=0):
    """Sum counts in [end_day - offset - span + 1, end_day - offset] inclusive."""
    hi = end_day - timedelta(days=offset)
    lo = hi - timedelta(days=span - 1)
    return sum(count for day, count in per_day.items() if lo <= day <= hi)


def summarize_downloads(games, ios_daily, ios_through, android_daily, android_through, ios_error=None, android_error=None):
    """Summarize last 7 reported days (beside the 7 before) and last 30 reported days by store and by game."""
    ios_by_id, android_by_slug = store_ids(games)
    ios_slugs = set(ios_by_id.values())
    android_slugs = set(android_by_slug.keys())

    ios_ok = ios_daily is not None and ios_through is not None
    android_ok = android_daily is not None and android_through is not None

    rows = []
    ios_7d_total = 0 if ios_ok else None
    ios_prev_total = 0 if ios_ok else None
    ios_30d_total = 0 if ios_ok else None
    android_7d_total = 0 if android_ok else None
    android_prev_total = 0 if android_ok else None
    android_30d_total = 0 if android_ok else None

    for slug, app in games:
        has_ios = slug in ios_slugs
        has_android = slug in android_slugs

        ios_7d = _window_sum(ios_daily.get(slug, {}), ios_through, WINDOW_DAYS) if (ios_ok and has_ios) else None
        ios_prev = _window_sum(ios_daily.get(slug, {}), ios_through, WINDOW_DAYS, offset=WINDOW_DAYS) if (ios_ok and has_ios) else None
        ios_30d = _window_sum(ios_daily.get(slug, {}), ios_through, MONTH_WINDOW_DAYS) if (ios_ok and has_ios) else None

        android_7d = _window_sum(android_daily.get(slug, {}), android_through, WINDOW_DAYS) if (android_ok and has_android) else None
        android_prev = _window_sum(android_daily.get(slug, {}), android_through, WINDOW_DAYS, offset=WINDOW_DAYS) if (android_ok and has_android) else None
        android_30d = _window_sum(android_daily.get(slug, {}), android_through, MONTH_WINDOW_DAYS) if (android_ok and has_android) else None

        if ios_7d is not None:
            ios_7d_total += ios_7d
            ios_prev_total += ios_prev
            ios_30d_total += ios_30d
        if android_7d is not None:
            android_7d_total += android_7d
            android_prev_total += android_prev
            android_30d_total += android_30d

        total_7d = (ios_7d or 0) + (android_7d or 0)
        total_prev = (ios_prev or 0) + (android_prev or 0)
        total_30d = (ios_30d or 0) + (android_30d or 0)

        rows.append({
            "slug": slug,
            "name": app["name"],
            "total": total_7d,
            "week_before": total_prev,
            "total_30d": total_30d,
            "ios": ios_7d,
            "ios_week_before": ios_prev,
            "ios_30d": ios_30d,
            "android": android_7d,
            "android_week_before": android_prev,
            "android_30d": android_30d,
        })

    rows.sort(key=lambda row: (-row["total"], -row["total_30d"], row["name"]))
    return {
        "this_week": (ios_7d_total or 0) + (android_7d_total or 0),
        "week_before": (ios_prev_total or 0) + (android_prev_total or 0),
        "total_30d": (ios_30d_total or 0) + (android_30d_total or 0),
        "ios_this_week": ios_7d_total,
        "ios_week_before": ios_prev_total,
        "ios_30d": ios_30d_total,
        "android_this_week": android_7d_total,
        "android_week_before": android_prev_total,
        "android_30d": android_30d_total,
        "ios_through": ios_through.isoformat() if ios_through else None,
        "android_through": android_through.isoformat() if android_through else None,
        "ios_error": ios_error,
        "android_error": android_error,
        "apps": rows,
    }


def _unwrap_firestore_value(raw):
    if not isinstance(raw, dict):
        return raw
    if "nullValue" in raw:
        return None
    if "stringValue" in raw:
        return raw["stringValue"]
    if "booleanValue" in raw:
        return raw["booleanValue"]
    if "integerValue" in raw:
        return int(raw["integerValue"])
    if "doubleValue" in raw:
        return float(raw["doubleValue"])
    if "arrayValue" in raw:
        return [_unwrap_firestore_value(v) for v in raw["arrayValue"].get("values", [])]
    if "mapValue" in raw:
        return {k: _unwrap_firestore_value(v) for k, v in raw["mapValue"].get("fields", {}).items()}
    return None


def decode_saved_downloads(fields):
    """Turn raw Firestore fields for `<key>-downloads` back into a plain Python dict, or None if empty."""
    if not fields:
        return None
    decoded = {k: _unwrap_firestore_value(v) for k, v in fields.items()}
    return decoded if isinstance(decoded.get("apps"), list) else None


def is_fresh(existing, games, now, max_age=REFRESH_INTERVAL):
    """True when `existing` was synced recently with both stores healthy and covers every current app."""
    if not existing or existing.get("ios_error") or existing.get("android_error"):
        return False
    measured_raw = existing.get("measured_at")
    if not measured_raw:
        return False
    try:
        measured_at = datetime.fromisoformat(str(measured_raw).replace("Z", "+00:00"))
    except ValueError:
        return False
    if measured_at.tzinfo is None:
        measured_at = measured_at.replace(tzinfo=timezone.utc)
    if now - measured_at >= max_age:
        return False
    existing_slugs = {row.get("slug") for row in existing.get("apps") or [] if isinstance(row, dict)}
    current_slugs = {slug for slug, _ in games}
    return existing_slugs == current_slugs


def merge_with_previous(fresh, previous):
    """When one store fails on a sync tick, keep that store's last-known-good counts while recording the warning."""
    if not previous:
        return fresh
    keep_ios = fresh.get("ios_through") is None and previous.get("ios_through") is not None
    keep_android = fresh.get("android_through") is None and previous.get("android_through") is not None
    if not (keep_ios or keep_android):
        return fresh

    prev_by_slug = {
        row["slug"]: row
        for row in (previous.get("apps") or [])
        if isinstance(row, dict) and row.get("slug")
    }
    merged_apps = []
    ios_7d_total = 0 if (keep_ios or fresh.get("ios_this_week") is not None) else None
    ios_prev_total = 0 if ios_7d_total is not None else None
    ios_30d_total = 0 if ios_7d_total is not None else None
    android_7d_total = 0 if (keep_android or fresh.get("android_this_week") is not None) else None
    android_prev_total = 0 if android_7d_total is not None else None
    android_30d_total = 0 if android_7d_total is not None else None

    for row in fresh.get("apps") or []:
        prev = prev_by_slug.get(row["slug"], {})
        ios_7d = prev.get("ios") if keep_ios else row.get("ios")
        ios_prev = prev.get("ios_week_before") if keep_ios else row.get("ios_week_before")
        ios_30d = prev.get("ios_30d") if keep_ios else row.get("ios_30d")
        android_7d = prev.get("android") if keep_android else row.get("android")
        android_prev = prev.get("android_week_before") if keep_android else row.get("android_week_before")
        android_30d = prev.get("android_30d") if keep_android else row.get("android_30d")

        if ios_7d is not None and ios_7d_total is not None:
            ios_7d_total += ios_7d
            ios_prev_total += ios_prev or 0
            ios_30d_total += ios_30d or 0
        if android_7d is not None and android_7d_total is not None:
            android_7d_total += android_7d
            android_prev_total += android_prev or 0
            android_30d_total += android_30d or 0

        merged_apps.append({
            "slug": row["slug"],
            "name": row["name"],
            "total": (ios_7d or 0) + (android_7d or 0),
            "week_before": (ios_prev or 0) + (android_prev or 0),
            "total_30d": (ios_30d or 0) + (android_30d or 0),
            "ios": ios_7d,
            "ios_week_before": ios_prev,
            "ios_30d": ios_30d,
            "android": android_7d,
            "android_week_before": android_prev,
            "android_30d": android_30d,
        })

    merged_apps.sort(key=lambda r: (-r["total"], -r["total_30d"], r["name"]))
    return {
        "this_week": (ios_7d_total or 0) + (android_7d_total or 0),
        "week_before": (ios_prev_total or 0) + (android_prev_total or 0),
        "total_30d": (ios_30d_total or 0) + (android_30d_total or 0),
        "ios_this_week": ios_7d_total,
        "ios_week_before": ios_prev_total,
        "ios_30d": ios_30d_total,
        "android_this_week": android_7d_total,
        "android_week_before": android_prev_total,
        "android_30d": android_30d_total,
        "ios_through": previous.get("ios_through") if keep_ios else fresh.get("ios_through"),
        "android_through": previous.get("android_through") if keep_android else fresh.get("android_through"),
        "ios_error": fresh.get("ios_error"),
        "android_error": fresh.get("android_error"),
        "apps": merged_apps,
    }


def read_downloads(credentials, games, today, urlopen=urllib.request.urlopen, fallback_google_sa=None):
    """Fetch Apple & Google Play actual downloads; one store failing still returns the other."""
    ios_daily, ios_through, ios_error = None, None, None
    android_daily, android_through, android_error = None, None, None

    if credentials.get("apple"):
        try:
            ios_daily, ios_through = read_apple_daily(credentials["apple"], games, today, urlopen=urlopen)
        except Exception as error:
            ios_error = str(error)
            print(f"::warning::Could not read Apple App Store downloads: {error}", flush=True)
    else:
        ios_error = "App Store Connect credentials not configured."

    if credentials.get("google"):
        try:
            android_daily, android_through = read_google_daily(credentials["google"], games, today, urlopen=urlopen)
        except Exception as error:
            if fallback_google_sa and fallback_google_sa.get("private_key") and fallback_google_sa.get("client_email"):
                try:
                    sa_creds = {
                        **fallback_google_sa,
                        "bucket": credentials["google"].get("bucket") or GOOGLE_DEFAULT_BUCKET,
                    }
                    android_daily, android_through = read_google_daily(sa_creds, games, today, urlopen=urlopen)
                except Exception:
                    android_error = str(error)
                    print(f"::warning::Could not read Google Play downloads: {error}", flush=True)
            else:
                android_error = str(error)
                print(f"::warning::Could not read Google Play downloads: {error}", flush=True)
    elif fallback_google_sa and fallback_google_sa.get("private_key") and fallback_google_sa.get("client_email"):
        try:
            sa_creds = {**fallback_google_sa, "bucket": GOOGLE_DEFAULT_BUCKET}
            android_daily, android_through = read_google_daily(sa_creds, games, today, urlopen=urlopen)
        except Exception as error:
            android_error = str(error)
            print(f"::warning::Could not read Google Play downloads: {error}", flush=True)
    else:
        android_error = "Google Play credentials not configured."

    if ios_daily is None and android_daily is None:
        raise RuntimeError(f"Both stores failed: Apple ({ios_error}); Google Play ({android_error})")

    return summarize_downloads(
        games,
        ios_daily,
        ios_through,
        android_daily,
        android_through,
        ios_error=ios_error,
        android_error=android_error,
    )


def connect():
    from engine.days import pacific_day

    credentials = load_credentials()
    if not credentials or not credentials.get("apple") or not credentials.get("google"):
        raise SystemExit(
            "Apple App Store Connect and Google Play credentials are both required. "
            f"Expected {APPLE_KEYS_DIR / f'AuthKey_{APPLE_DEFAULT_KEY_ID}.p8'} and {GOOGLE_ADC_PATH}."
        )
    today = pacific_day(datetime.now(timezone.utc))
    apple = credentials["apple"]
    apple_token = mint_apple_token(apple["issuer_id"], apple["key_id"], apple["private_key"])
    fetch_apple_day(apple_token, apple["vendor_number"], today - timedelta(days=2))

    google = credentials["google"]
    google_token = refresh_google_token(google)
    fetch_play_month(google_token, google["bucket"], "com.tgts.tankkvstank", (today - timedelta(days=7)).strftime("%Y%m"))

    save_json(CREDENTIALS, credentials)
    os.chmod(CREDENTIALS, 0o600)
    run("gh", "secret", "set", SECRET, "--repo", HUB_REPO, stdin=json.dumps(credentials))
    print("Apple App Store Connect and Google Play reports are connected and stored in GitHub.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--connect", action="store_true", required=True, help="Verify store report credentials and store them in GitHub")
    parser.parse_args()
    connect()


if __name__ == "__main__":
    main()
