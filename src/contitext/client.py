"""Connections on this computer, and the HTTP client that talks to a server.

~/.config/contitext/config.json lists connections; each token lives in its own
mode-600 file next to it. A connection has a context token (for agents) and
optionally a manage token (for sharing, deleting and token management).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
from urllib.parse import quote

import httpx

from contitext.errors import ContitextError, Forbidden, Invalid, NotFound

CLOUD_URL = "https://api.contitext.com"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


def home() -> Path:
    base = os.environ.get("CONTITEXT_HOME")
    if base:
        return Path(base)
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return (Path(xdg) if xdg else Path.home() / ".config") / "contitext"


def _config_path() -> Path:
    return home() / "config.json"


def load() -> dict:
    try:
        data = json.loads(_config_path().read_text())
    except FileNotFoundError:
        return {"default": None, "connections": {}}
    data.setdefault("connections", {})
    data.setdefault("default", None)
    return data


def save(data: dict) -> None:
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def write_token(connection: str, scope: str, secret: str) -> Path:
    secret = secret.strip()
    if not secret.startswith("ctx_") or any(c.isspace() for c in secret):
        raise Invalid(f"the {scope} token file does not hold a Contitext token (ctx_...)")
    directory = home() / "tokens"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / f"{connection}.{scope}.token"
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(secret.strip() + "\n")
    tmp.replace(path)
    return path


def connection(name: str | None = None) -> tuple[str, dict]:
    data = load()
    name = name or data.get("default")
    if not data["connections"]:
        raise ContitextError("no connections yet. Add one: contitext connection add NAME --url URL --token-file FILE")
    if not name:
        raise ContitextError("several connections and no default; pass --connection NAME "
                             "or set one: contitext connection default NAME")
    if name not in data["connections"]:
        raise NotFound(f"no connection {name!r}; see contitext connection list")
    return name, data["connections"][name]


def _token(entry: dict, scope: str) -> str:
    path = entry.get(f"{scope}_token")
    if not path:
        if scope == "manage":
            raise Forbidden("this needs a manage token. Create one in the Cloud panel (or with "
                            "`contitext server token issue USER --scope manage`) and add it: "
                            "contitext connection add NAME --manage-token-file FILE")
        raise ContitextError("this connection has no context token")
    return Path(path).read_text().strip()


class Client:
    def __init__(self, name: str | None = None, *, scope: str = "context", timeout: float = 30):
        self.name, self.entry = connection(name)
        self.scope = scope
        self.url = self.entry["url"].rstrip("/")
        self.http = httpx.Client(base_url=self.url, timeout=timeout,
                                 headers={"Authorization": f"Bearer {_token(self.entry, scope)}"})

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.http.close()

    def request(self, method: str, path: str, **kwargs):
        try:
            response = self.http.request(method, path, **kwargs)
        except httpx.HTTPError as error:
            raise ContitextError(f"{self.name} ({self.url}) did not answer: {error}") from None
        if response.status_code >= 400:
            try:
                body = response.json()
            except ValueError:
                body = {"message": response.text[:300] or response.reason_phrase}
            message = body.get("message") or body.get("detail") or str(body)
            error = {401: ContitextError, 403: Forbidden, 404: NotFound, 422: Invalid}.get(
                response.status_code, ContitextError)(str(message))
            error.status = response.status_code
            raise error
        if response.headers.get("content-type", "").startswith("application/json"):
            return response.json()
        return response.text

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, **kw):
        return self.request("POST", path, **kw)

    def project_path(self, project: str) -> str:
        """REST path of a project the user named, short or full."""
        if "/" not in project:
            project = self.get("/v1/resolve", params={"project": project})["full_name"]
        owner, _, name = project.partition("/")
        return f"/v1/projects/{quote(owner)}/{quote(name)}"
