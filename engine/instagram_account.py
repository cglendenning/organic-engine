"""The one Instagram account every game posts to. Its token is kept in Firestore, where only the engine can read it.

`python3 -m engine.instagram_account connect` saves the token given on standard input. `python3 -m
engine.instagram_account env` renews it when it is a week old and hands it to the later steps of a GitHub run. A token
dies after 60 days without renewal.
"""
import argparse
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

from engine.clicks import read_fields
from engine.firestore_sync import load_service_account, mint_service_account_token, write_firestore_document
from engine.instagram import API, HOST, ask

ACCOUNT_PATH = "organic_engine_private/instagram"
RENEW_AFTER = timedelta(days=7)


def connect(token, save, now, urlopen=urllib.request.urlopen):
    """Check whose token this is, then keep it."""
    me = ask(f"{API}/me", {"fields": "user_id,username", "access_token": token}, urlopen=urlopen)
    account = {"user_id": str(me["user_id"]), "username": me["username"], "token": token, "renewed_at": now.isoformat()}
    save(account)
    return account


def renewed(account, save, now, urlopen=urllib.request.urlopen):
    """The account with a token good for 60 more days, once the saved one is a week old."""
    if now - datetime.fromisoformat(account["renewed_at"]) < RENEW_AFTER:
        return account
    reply = ask(
        f"{HOST}/refresh_access_token", {"grant_type": "ig_refresh_token", "access_token": account["token"]}, urlopen=urlopen
    )
    account = {**account, "token": reply["access_token"], "renewed_at": now.isoformat()}
    save(account)
    return account


def main():
    parser = argparse.ArgumentParser(description="The Instagram account every game posts to")
    parser.add_argument("action", choices=["connect", "env"])
    action = parser.parse_args().action
    google = load_service_account()
    access, now = mint_service_account_token(google), datetime.now(timezone.utc)

    def save(account):
        write_firestore_document(google["project_id"], ACCOUNT_PATH, account, access)

    if action == "connect":
        print(f"Connected @{connect(sys.stdin.read().strip(), save, now)['username']}")
        return
    account = {name: value["stringValue"] for name, value in read_fields(google["project_id"], access, ACCOUNT_PATH).items()}
    if not account:
        print("No Instagram account is connected yet.")
        return
    print(f"::add-mask::{account['token']}")
    account = renewed(account, save, now)
    print(f"::add-mask::{account['token']}")
    with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as handle:
        handle.write(f"IG_USER_ID={account['user_id']}\nIG_ACCESS_TOKEN={account['token']}\nIG_HANDLE={account['username']}\n")


if __name__ == "__main__":
    main()
