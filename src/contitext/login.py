"""`contitext login`: sign in with a code shown in the terminal.

The server names its sign-in service (RFC 9728). This registers the terminal as
a client there (RFC 7591) and asks for a device code (RFC 8628): the person opens
the sign-in address in any browser, on this computer or another one, enters the
code and allows the terminal, which meanwhile waits for its token. It works the
same over SSH, with nothing to forward or paste. A server without a sign-in
service takes a token file instead.
"""
from __future__ import annotations

import socket
import sys
import threading
import time
import webbrowser

import httpx2

from contitext.errors import ContitextError

DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"


def computer_name() -> str:
    return socket.gethostname().split(".")[0] or "this computer"


def sign_in_service(url: str) -> dict | None:
    """The server's sign-in service metadata, or None if it has none."""
    try:
        resource = httpx2.get(f"{url}/.well-known/oauth-protected-resource/mcp", timeout=15)
        if resource.status_code == 404:
            return None
        resource.raise_for_status()
        issuer = resource.json()["authorization_servers"][0].rstrip("/")
        found = httpx2.get(f"{issuer}/.well-known/oauth-authorization-server", timeout=15)
        found.raise_for_status()
        return found.json()
    except (httpx2.HTTPError, ValueError, KeyError, IndexError) as error:
        raise ContitextError(f"{url} did not answer as a Contitext server: {error}") from None


def _offer_browser(address: str, open_browser) -> None:
    """Enter opens the browser here; over SSH the person just uses their own."""
    if not sys.stdin.isatty():
        return

    def wait():
        try:
            sys.stdin.readline()
        except (OSError, ValueError):
            return
        open_browser(address)
    threading.Thread(target=wait, daemon=True).start()


def _error(answer: httpx2.Response) -> str | None:
    try:
        return answer.json().get("error")
    except ValueError:
        return None


def device_sign_in(url: str, metadata: dict, *, open_browser=webbrowser.open, sleep=time.sleep) -> str:
    """Sign in with a device code and return the new token."""
    if "device_authorization_endpoint" not in metadata:
        raise ContitextError(f"{url} cannot sign in a terminal. Ask its operator for a token and run: "
                             f"contitext login {url} --token-file FILE")
    try:
        registered = httpx2.post(metadata["registration_endpoint"], timeout=15, json={
            "client_name": f"Contitext terminal on {computer_name()}", "grant_types": [DEVICE_GRANT],
            "token_endpoint_auth_method": "none"})
        registered.raise_for_status()
        client_id = registered.json()["client_id"]
        asked = httpx2.post(metadata["device_authorization_endpoint"], timeout=15,
                           data={"client_id": client_id, "scope": "manage", "resource": f"{url}/mcp"})
        asked.raise_for_status()
        device = asked.json()
        print(f"To sign in, open {device['verification_uri']}\nand enter the code: {device['user_code']}\n"
              "Waiting... (press Enter to open the browser on this computer)", file=sys.stderr)
        _offer_browser(device.get("verification_uri_complete") or device["verification_uri"], open_browser)
        interval = int(device.get("interval") or 5)
        deadline = time.monotonic() + int(device.get("expires_in") or 600)
        while time.monotonic() < deadline:
            sleep(interval)
            answer = httpx2.post(metadata["token_endpoint"], timeout=15, data={
                "grant_type": DEVICE_GRANT, "device_code": device["device_code"], "client_id": client_id})
            if answer.status_code == 200:
                return answer.json()["access_token"]
            problem = _error(answer)
            if problem == "authorization_pending":
                continue
            if problem == "slow_down":
                interval += 5
                continue
            if problem == "access_denied":
                raise ContitextError("sign-in was cancelled in the browser")
            if problem == "expired_token":
                break
            raise ContitextError(f"sign-in failed: {answer.text[:300]}")
        raise ContitextError("the code expired before it was used; run contitext login again")
    except httpx2.HTTPError as error:
        raise ContitextError(f"sign-in failed: {error}") from None
