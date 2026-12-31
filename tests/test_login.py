"""`contitext login` with a device code, against a stand-in sign-in service."""
import httpx2
import pytest

from contitext import login
from contitext.errors import ContitextError

METADATA = {"registration_endpoint": "https://panel/oauth/register", "token_endpoint": "https://panel/oauth/token",
            "device_authorization_endpoint": "https://panel/oauth/device_authorization"}


def service(monkeypatch, answers):
    seen = []

    def post(address, **kwargs):
        seen.append((address, kwargs))
        request = httpx2.Request("POST", address)
        if address.endswith("/register"):
            return httpx2.Response(201, json={"client_id": "cid"}, request=request)
        if address.endswith("/device_authorization"):
            return httpx2.Response(200, json={"device_code": "dc", "user_code": "WDJB-MJHT", "interval": 1,
                                             "verification_uri": "https://panel/device", "expires_in": 600},
                                  request=request)
        status, body = answers.pop(0)
        return httpx2.Response(status, json=body, request=request)
    monkeypatch.setattr(login.httpx2, "post", post)
    return seen


def test_waits_until_allowed_and_names_the_computer(monkeypatch, capsys):
    seen = service(monkeypatch, [(400, {"error": "authorization_pending"}), (400, {"error": "slow_down"}),
                                 (200, {"access_token": "secret"})])
    monkeypatch.setattr(login, "computer_name", lambda: "hub-1")
    assert login.device_sign_in("https://api", METADATA, sleep=lambda _: None) == "secret"
    assert seen[0][1]["json"]["client_name"] == "Contitext terminal on hub-1"
    assert "enter the code: WDJB-MJHT" in capsys.readouterr().err


def test_cancelled_in_the_browser(monkeypatch):
    service(monkeypatch, [(400, {"error": "access_denied"})])
    with pytest.raises(ContitextError, match="cancelled"):
        login.device_sign_in("https://api", METADATA, sleep=lambda _: None)


def test_server_without_device_sign_in():
    with pytest.raises(ContitextError, match="--token-file"):
        login.device_sign_in("https://api", {"registration_endpoint": "x", "token_endpoint": "y"})
