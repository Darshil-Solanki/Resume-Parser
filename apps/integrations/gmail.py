"""Gmail integration: OAuth 2 authorization code + PKCE, read-only scope,
processing ONLY messages carrying the label the user picked. Refresh tokens are encrypted;
access tokens live in memory only. Works in Google's "Testing" mode (<= 100 test users);
public launch would require Google verification of the restricted gmail.readonly scope."""

import base64
import hashlib
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
from django.conf import settings

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105  # nosec B105 - URL
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


class GmailError(Exception):
    pass


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    return verifier, challenge


def authorization_url(state: str, code_challenge: str) -> str:
    return (
        AUTH_URL
        + "?"
        + urlencode(
            {
                "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
                "redirect_uri": settings.GOOGLE_OAUTH_REDIRECT_URI,
                "response_type": "code",
                "scope": " ".join(SCOPES),
                "access_type": "offline",
                "prompt": "consent",
                "include_granted_scopes": "false",
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
    )


@dataclass
class Tokens:
    access_token: str
    refresh_token: str | None
    scope: str


class GmailClient:
    def __init__(self, access_token: str | None = None, http: httpx.Client | None = None):
        self.access_token = access_token
        self.http = http or httpx.Client(timeout=20)

    def _post_token(self, data: dict[str, str]) -> dict[str, Any]:
        resp = self.http.post(
            TOKEN_URL,
            data={
                "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
                "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
                **data,
            },
        )
        if resp.status_code != 200:
            raise GmailError(f"token endpoint {resp.status_code}")
        return resp.json()

    def exchange_code(self, code: str, verifier: str) -> Tokens:
        d = self._post_token(
            {
                "code": code,
                "code_verifier": verifier,
                "grant_type": "authorization_code",
                "redirect_uri": settings.GOOGLE_OAUTH_REDIRECT_URI,
            }
        )
        self.access_token = d["access_token"]
        return Tokens(d["access_token"], d.get("refresh_token"), d.get("scope", ""))

    def refresh(self, refresh_token: str) -> str:
        d = self._post_token({"refresh_token": refresh_token, "grant_type": "refresh_token"})
        self.access_token = d["access_token"]
        return self.access_token

    def revoke(self, token: str) -> None:
        self.http.post(REVOKE_URL, data={"token": token})

    def _get(self, path: str, **params: Any) -> dict[str, Any]:
        resp = self.http.get(
            f"{API}{path}", params=params, headers={"Authorization": f"Bearer {self.access_token}"}
        )
        if resp.status_code == 404:
            raise GmailError("not_found")
        if resp.status_code != 200:
            raise GmailError(f"gmail api {resp.status_code}")
        return resp.json()

    def profile(self) -> dict[str, Any]:
        return self._get("/profile")

    def labels(self) -> list[dict[str, Any]]:
        return self._get("/labels").get("labels", [])

    def message_ids(self, label_id: str, max_results: int = 50) -> list[str]:
        d = self._get("/messages", labelIds=label_id, q="has:attachment", maxResults=max_results)
        return [m["id"] for m in d.get("messages", [])]

    def added_since(self, history_id: str, label_id: str) -> tuple[list[str], str]:
        d = self._get(
            "/history", startHistoryId=history_id, labelId=label_id, historyTypes="messageAdded"
        )
        ids = [
            m["message"]["id"]
            for h in d.get("history", [])
            for m in h.get("messagesAdded", [])
            if label_id in m["message"].get("labelIds", [])
        ]
        return list(dict.fromkeys(ids)), str(d.get("historyId", history_id))

    def raw_message(self, message_id: str) -> tuple[bytes, list[str]]:
        d = self._get(f"/messages/{message_id}", format="raw")
        raw = base64.urlsafe_b64decode(d["raw"] + "=" * (-len(d["raw"]) % 4))
        return raw, d.get("labelIds", [])
