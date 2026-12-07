"""Reach a loopback-only HTTP service through an SSH port forward.

An HTTP connection profile may name an SSH host::

    {"url": "http://127.0.0.1:18791/mcp", "ssh": "hub-2", "credential_file": "..."}

``url`` is the service address *as seen on that host*. Each use opens
``ssh -N -L`` to a free local port, sends requests there and keeps the
original ``Host`` header, so the server's host checks and resource-bound
credentials see exactly the configured URL. Nothing is exposed on the network
beyond the user's existing SSH access.
"""
from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
import re
import shutil
import socket
import subprocess
import time
from urllib.parse import urlsplit, urlunsplit

HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@:-]{0,252}")


from contitext.resolution import ResolutionError


class TunnelError(ResolutionError):
    """The SSH forward could not be opened; no request was sent."""


def validate_host(value) -> str:
    if not isinstance(value, str) or not HOST.fullmatch(value) or value.startswith("-"):
        raise TunnelError("SSH host must be a plain host name or ~/.ssh/config alias")
    return value


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _open(host: str, remote_port: int, timeout: float):
    ssh = shutil.which("ssh")
    if ssh is None:
        raise TunnelError("ssh is not installed")
    local = _free_port()
    process = subprocess.Popen(
        [ssh, "-N", "-o", "BatchMode=yes", "-o", "LogLevel=ERROR", "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=10",
         "-o", "ServerAliveInterval=15", "-L", f"127.0.0.1:{local}:127.0.0.1:{remote_port}", "--", host],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            detail = (process.stderr.read() or b"").decode("utf-8", "replace").strip().splitlines()[-1:]
            raise TunnelError(f"SSH to {host} failed" + (": " + detail[0] if detail else ""))
        try:
            with socket.create_connection(("127.0.0.1", local), timeout=0.2):
                return process, local
        except OSError:
            time.sleep(0.05)
    _close(process)
    raise TunnelError(f"SSH to {host} did not open a forward within {timeout:.0f} seconds")


def _close(process) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    if process.stderr:
        process.stderr.close()


def _rewrite(url: str, local: int) -> tuple[str, dict]:
    parts = urlsplit(url)
    if parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "localhost"}:
        raise TunnelError("an SSH connection URL must be the server's loopback http://127.0.0.1:PORT/mcp")
    tunneled = urlunsplit(("http", f"127.0.0.1:{local}", parts.path, "", ""))
    return tunneled, {"Host": parts.netloc}


def validate_profile(profile: dict) -> None:
    """Check an SSH-tunneled profile without opening anything."""
    validate_host(profile["ssh"])
    _rewrite(profile["url"], 1)


def read_remote_file(host: str, path: str, *, limit: int = 65536, timeout: float = 20) -> bytes:
    """Read one small file from an SSH host; the path is passed shell-quoted."""
    import shlex
    validate_host(host)
    if not path.startswith("/") or "\0" in path or "\n" in path:
        raise TunnelError("the server path must be absolute")
    ssh = shutil.which("ssh")
    if ssh is None:
        raise TunnelError("ssh is not installed")
    try:
        result = subprocess.run(
            [ssh, "-o", "BatchMode=yes", "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10", "--", host,
             "cat " + shlex.quote(path)],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise TunnelError(f"SSH to {host} timed out") from None
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip().splitlines()[-1:]
        raise TunnelError(f"cannot read {path} on {host}" + (": " + detail[0] if detail else ""))
    if len(result.stdout) > limit:
        raise TunnelError(f"{path} on {host} is too large")
    return result.stdout


def base_url(url: str) -> str:
    """The scheme and authority of an endpoint URL, for non-MCP routes."""
    parts = urlsplit(url)
    return parts.scheme + "://" + parts.netloc


def remote_port(url: str) -> int:
    parts = urlsplit(url)
    return parts.port or 80


@contextmanager
def endpoint(profile: dict, *, timeout: float = 15):
    """Yield (url, extra_headers) to reach the profile's HTTP service."""
    if not profile.get("ssh"):
        yield profile["url"], {}
        return
    host = validate_host(profile["ssh"])
    process, local = _open(host, remote_port(profile["url"]), timeout)
    try:
        yield _rewrite(profile["url"], local)
    finally:
        _close(process)


@asynccontextmanager
async def aendpoint(profile: dict, *, timeout: float = 15):
    if not profile.get("ssh"):
        yield profile["url"], {}
        return
    import anyio
    host = validate_host(profile["ssh"])
    process, local = await anyio.to_thread.run_sync(_open, host, remote_port(profile["url"]), timeout)
    try:
        yield _rewrite(profile["url"], local)
    finally:
        await anyio.to_thread.run_sync(_close, process)
