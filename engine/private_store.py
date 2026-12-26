"""Private records in Firestore. This repository is public, so game profiles and spending are kept there.

Only the service account can read this collection; the access rules refuse everyone else.
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request

from engine.firestore_sync import (
    FIRESTORE_API_BASE,
    load_read_key,
    load_service_account,
    mint_service_account_token,
    write_firestore_document,
)

COLLECTION = "organic_engine_market"


class PrivateStore:
    def __init__(self, urlopen=urllib.request.urlopen):
        self.account = load_service_account()
        self.project = os.environ.get("FIREBASE_PROJECT_ID") or self.account["project_id"]
        self.urlopen = urlopen

    def _token(self):
        # Tokens last an hour and a report can wait longer than that, so each call gets its own.
        return mint_service_account_token(self.account, urlopen=self.urlopen)

    def read(self, name):
        """A saved record, or None when it does not exist."""
        url = f"{FIRESTORE_API_BASE}/projects/{self.project}/databases/(default)/documents/{COLLECTION}/{name}"
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._token()}"})
        try:
            with self.urlopen(request, timeout=30) as response:
                return json.loads(json.loads(response.read().decode("utf-8"))["fields"]["json"]["stringValue"])
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise

    def write(self, name, record):
        text = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        write_firestore_document(self.project, f"{COLLECTION}/{name}", {"json": text}, self._token(), urlopen=self.urlopen)

    def publish_card(self, card):
        """The card itself goes where the iPhone app can read it."""
        write_firestore_document(
            self.project, f"organic_engine_feeds/{load_read_key()}-market", card, self._token(), urlopen=self.urlopen)
