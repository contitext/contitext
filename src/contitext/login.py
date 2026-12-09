"""`contitext login`: sign in through the browser, the same way agents do.

The server names its sign-in service (RFC 9728). This registers the terminal as
a client there (RFC 7591), opens the browser at its sign-in page, receives the
answer on a one-time local address and exchanges it for a token (OAuth 2.1 with
PKCE). A server without a sign-in service takes a token file instead.
"""
from __future__ import annotations

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import secrets
import sys
import threading
from urllib.parse import parse_qs, urlencode, urlparse
import webbrowser

import httpx

from contitext.errors import ContitextError

WAIT_SECONDS = 300
CLIENT_NAME = "Contitext terminal"
DONE_PAGE = (b"<!doctype html><meta charset=utf-8><title>Contitext</title>"
             b"<body style='font-family:system-ui;margin:4em'><h1>Signed in</h1>"
             b"<p>You can close this tab and go back to the terminal.</p>")


def sign_in_service(url: str) -> dict | None:
    """The server's sign-in service metadata, or None if it has none."""
    try:
        resource = httpx.get(f"{url}/.well-known/oauth-protected-resource/mcp", timeout=15)
        if resource.status_code == 404:
            return None
        resource.raise_for_status()
        issuer = resource.json()["authorization_servers"][0].rstrip("/")
        found = httpx.get(f"{issuer}/.well-known/oauth-authorization-server", timeout=15)
        found.raise_for_status()
        return found.json()
    except (httpx.HTTPError, ValueError, KeyError, IndexError) as error:
        raise ContitextError(f"{url} did not answer as a Contitext server: {error}") from None


def _receiver() -> tuple[HTTPServer, dict]:
    answer: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            query = parse_qs(urlparse(self.path).query)
            if urlparse(self.path).path != "/callback":
                self.send_error(404)
                return
            answer.update({k: v[0] for k, v in query.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(DONE_PAGE)

        def log_message(self, *_):
            pass

    return HTTPServer(("127.0.0.1", 0), Handler), answer


def browser_sign_in(url: str, metadata: dict, *, open_browser=webbrowser.open) -> str:
    """Sign in through the browser and return the new token."""
    server, answer = _receiver()
    redirect = f"http://127.0.0.1:{server.server_address[1]}/callback"
    try:
        registered = httpx.post(metadata["registration_endpoint"], timeout=15, json={
            "client_name": CLIENT_NAME, "redirect_uris": [redirect], "grant_types": ["authorization_code"],
            "response_types": ["code"], "token_endpoint_auth_method": "none"})
        registered.raise_for_status()
        client_id = registered.json()["client_id"]
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(16)
        address = metadata["authorization_endpoint"] + "?" + urlencode({
            "response_type": "code", "client_id": client_id, "redirect_uri": redirect, "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256", "scope": "manage",
            "resource": f"{url}/mcp"})
        print(f"Sign in in your browser. If it does not open, open this address:\n{address}\n", file=sys.stderr)
        server.timeout = WAIT_SECONDS
        waiter = threading.Thread(target=server.handle_request, daemon=True)
        waiter.start()
        open_browser(address)
        waiter.join(WAIT_SECONDS + 5)
        if not answer:
            raise ContitextError("no answer from the browser; run contitext login again")
        if answer.get("error"):
            raise ContitextError(f"sign-in did not finish: {answer.get('error_description') or answer['error']}")
        if answer.get("state") != state or not answer.get("code"):
            raise ContitextError("the browser's answer does not match this sign-in; run contitext login again")
        exchanged = httpx.post(metadata["token_endpoint"], timeout=15, data={
            "grant_type": "authorization_code", "code": answer["code"], "redirect_uri": redirect,
            "client_id": client_id, "code_verifier": verifier})
        if exchanged.status_code != 200:
            raise ContitextError(f"sign-in failed: {exchanged.text[:300]}")
        return exchanged.json()["access_token"]
    except httpx.HTTPError as error:
        raise ContitextError(f"sign-in failed: {error}") from None
    finally:
        server.server_close()
