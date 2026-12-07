"""SSH tunnel transport for loopback-only HTTP services.

A fake ``ssh`` on PATH performs the real ``-L`` port forward, so these tests
exercise process management, forwarding and Host preservation without sshd.
"""
from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import stat
import sys
import threading

import httpx
import pytest

from contitext import tunnel
from contitext.resolution import ResolutionError, validate_transport

FAKE_SSH = r'''#!PYTHON
"""Minimal stand-in for `ssh -N -L 127.0.0.1:L:127.0.0.1:R -- host`."""
import os, socket, sys, threading
args = sys.argv[1:]
log = os.environ.get("FAKE_SSH_LOG")
if log:
    with open(log, "a") as stream:
        stream.write(" ".join(args) + "\n")
host = args[args.index("--") + 1]
if host == "unreachable":
    sys.stderr.write("ssh: connect to host unreachable port 22: Connection refused\n")
    sys.exit(255)
if "-L" not in args:
    # A remote command, such as `cat '/path'`, runs locally.
    import subprocess
    sys.exit(subprocess.run(["/bin/sh", "-c", " ".join(args[args.index("--") + 2:])]).returncode)
_, lport, _, rport = args[args.index("-L") + 1].split(":")
server = socket.socket(); server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(("127.0.0.1", int(lport))); server.listen(16)
def pipe(a, b):
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try: s.shutdown(socket.SHUT_RDWR)
            except OSError: pass
while True:
    client, _ = server.accept()
    upstream = socket.create_connection(("127.0.0.1", int(rport)))
    threading.Thread(target=pipe, args=(client, upstream), daemon=True).start()
    threading.Thread(target=pipe, args=(upstream, client), daemon=True).start()
'''


@pytest.fixture
def fake_ssh(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "ssh"
    script.write_text(FAKE_SSH.replace("PYTHON", sys.executable, 1))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    log = tmp_path / "ssh.log"
    monkeypatch.setenv("FAKE_SSH_LOG", str(log))
    return log


@pytest.fixture
def service():
    """A loopback HTTP service that reports the Host header it received."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"host": self.headers.get("Host"), "path": self.path}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def test_profile_without_ssh_uses_the_url_directly():
    with tunnel.endpoint({"url": "https://hub.example/mcp"}) as (url, headers):
        assert url == "https://hub.example/mcp" and headers == {}


def test_tunnel_forwards_and_preserves_the_configured_host(fake_ssh, service):
    profile = {"url": f"http://127.0.0.1:{service}/mcp", "ssh": "hub-2"}
    with tunnel.endpoint(profile) as (url, headers):
        assert url != profile["url"] and url.endswith("/mcp")
        response = httpx.get(url.removesuffix("/mcp") + "/health", headers=headers, trust_env=False)
        assert response.json() == {"host": f"127.0.0.1:{service}", "path": "/health"}
    arguments = fake_ssh.read_text()
    assert "BatchMode=yes" in arguments and "ExitOnForwardFailure=yes" in arguments
    assert arguments.rstrip().endswith("-- hub-2")
    # The forward is closed with the context.
    with pytest.raises(httpx.ConnectError):
        httpx.get(url, trust_env=False, timeout=1)


def test_async_tunnel(fake_ssh, service):
    async def exercise():
        async with tunnel.aendpoint({"url": f"http://localhost:{service}/mcp", "ssh": "user@hub-2"}) as (url, headers):
            async with httpx.AsyncClient(trust_env=False) as client:
                return await client.get(url.removesuffix("/mcp") + "/x", headers=headers)
    assert asyncio.run(exercise()).json()["host"] == f"localhost:{service}"


def test_ssh_failure_is_reported_without_hanging(fake_ssh):
    with pytest.raises(tunnel.TunnelError, match="SSH to unreachable failed: .*Connection refused"):
        with tunnel.endpoint({"url": "http://127.0.0.1:18791/mcp", "ssh": "unreachable"}, timeout=5):
            pass


@pytest.mark.parametrize("host", ["-oProxyCommand=evil", "hub 2", "", "hub;rm", None])
def test_unsafe_ssh_hosts_are_refused(host):
    with pytest.raises(tunnel.TunnelError):
        tunnel.validate_host(host)


def test_transport_validation_accepts_ssh_only_for_loopback_http(tmp_path):
    credential = str(tmp_path / "credential.json")
    accepted = validate_transport({"url": "http://127.0.0.1:18791/mcp", "ssh": "hub-2", "credential_file": credential})
    assert accepted == {"url": "http://127.0.0.1:18791/mcp", "ssh": "hub-2", "credential_file": credential}
    assert "ssh" not in validate_transport({"url": "https://hub.example/mcp", "credential_file": credential})
    for bad in ({"url": "https://hub.example/mcp", "ssh": "hub-2"}, {"url": "http://127.0.0.1:18791/mcp", "ssh": "-x"}):
        with pytest.raises(ResolutionError):
            validate_transport({**bad, "credential_file": credential})


def test_read_remote_file_quotes_the_path(fake_ssh, tmp_path):
    target = tmp_path / "it's here.json"
    target.write_text('{"ok": true}')
    assert json.loads(tunnel.read_remote_file("hub-2", str(target))) == {"ok": True}
    with pytest.raises(tunnel.TunnelError, match="cannot read"):
        tunnel.read_remote_file("hub-2", str(tmp_path / "missing.json"))
    with pytest.raises(tunnel.TunnelError, match="absolute"):
        tunnel.read_remote_file("hub-2", "relative.json")


def test_ssh_enrollment_copies_the_credential_and_pins_the_reported_identity(fake_ssh, tmp_path, monkeypatch):
    from contitext import connections
    server = tmp_path / "server"
    server.mkdir()
    (server / "agent-credential.json").write_text('{"token": "ctx_ssh_enrollment_test_only_000000"}')
    (server / "agent-connection.json").write_text(json.dumps(
        {"url": "http://127.0.0.1:18791/mcp", "credential_file": str(server / "agent-credential.json")}))
    seen = {}

    async def inspect(transport, timeout, *, management=False):
        seen["transport"], seen["management"] = transport, management
        return {"instance_id": "11111111-1111-4111-8111-111111111111",
                "principal_id": "22222222-2222-4222-8222-222222222222", "verified": True}

    async def enroll_transport(path, name, transport, instance, principal, *, timeout, management=False, server_dir=None):
        seen["pins"] = (instance, principal)
        return {"name": name, "state": "enrolled"}

    monkeypatch.setattr(connections, "inspect_profile", inspect)
    monkeypatch.setattr(connections, "enroll_transport", enroll_transport)
    registry = tmp_path / "config" / "connections.json"
    registry.parent.mkdir()
    result = asyncio.run(connections.enroll_ssh(registry, "hub", "hub-2", str(server)))
    local = Path(result["credential_file"])
    assert local.parent == registry.parent / "credentials" and local.stat().st_mode & 0o777 == 0o600
    assert json.loads(local.read_text()) == {"token": "ctx_ssh_enrollment_test_only_000000"}
    assert seen["transport"] == {"url": "http://127.0.0.1:18791/mcp", "ssh": "hub-2", "credential_file": str(local)}
    assert seen["pins"] == ("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222")

    # A credential issued later with `server credential issue … --management`.
    (server / "admin.json").write_text('{"token": "ctx_ssh_management_test_only_00000"}')
    admin = asyncio.run(connections.enroll_ssh(registry, "hub-admin", "hub-2", str(server),
                                               credential_file=str(server / "admin.json"), management=True))
    assert seen["management"] is True
    assert json.loads(Path(admin["credential_file"]).read_text()) == {"token": "ctx_ssh_management_test_only_00000"}
    with pytest.raises(ResolutionError, match="absolute path of the file on the server"):
        asyncio.run(connections.enroll_ssh(registry, "x", "hub-2", str(server), credential_file="admin.json"))

    async def unverified(transport, timeout, *, management=False):
        return {"verified": False}
    monkeypatch.setattr(connections, "inspect_profile", unverified)
    with pytest.raises(ResolutionError, match="not verified"):
        asyncio.run(connections.enroll_ssh(registry, "hub2", "hub-2", str(server)))
    # A failed enrollment leaves no copied credential behind.
    assert sorted(p.name for p in local.parent.iterdir()) == sorted([local.name, Path(admin["credential_file"]).name])
