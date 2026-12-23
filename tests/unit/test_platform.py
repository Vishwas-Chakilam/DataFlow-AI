"""Settings refusal, signed capabilities, scanner verdicts and safe errors."""

import socket
import struct
import threading

import pytest

from luna_domain.errors import ErrorCode, LunaError
from luna_platform import scanner, settings, signing

BASE = {
    "LUNA_ENV": "local", "LUNA_AUTH_MODE": "local", "LUNA_DATABASE_URL": "x", "LUNA_S3_ENDPOINT": "x", "LUNA_S3_BUCKET": "x", "LUNA_S3_ACCESS_KEY": "x",
    "LUNA_S3_SECRET_KEY": "hidden-value", "LUNA_TEMPORAL_ADDRESS": "x", "LUNA_SIGNING_KEY": "k" * 32,
}


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    for name, value in BASE.items():
        monkeypatch.setenv(name, value)
    settings.settings.cache_clear()
    yield
    settings.settings.cache_clear()


@pytest.mark.parametrize("change", [
    {"LUNA_ENV": "customer"}, {"LUNA_ENV": "customer", "LUNA_AUTH_MODE": "oidc"}, {"LUNA_ENV": ""}, {"LUNA_SIGNING_KEY": "short"},
    {"LUNA_TEMPORAL_ADDRESS": ""}, {"LUNA_AUTH_MODE": "none"}, {"LUNA_ENV": "dev"}, {"LUNA_AUTH_MODE": "dev"},
])
def test_unsafe_settings_are_refused(monkeypatch, change):
    for name, value in change.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError):
        settings.load_settings()


def test_fault_injection_is_local_only(monkeypatch):
    monkeypatch.setenv("LUNA_FAULT_INJECTION", "1")
    assert settings.load_settings().fault_injection
    for name, value in {"LUNA_ENV": "customer", "LUNA_AUTH_MODE": "oidc", "LUNA_SCANNER_ADDRESS": "s:1"}.items():
        monkeypatch.setenv(name, value)
    loaded = settings.load_settings()
    assert not loaded.fault_injection and loaded.cookie_secure
    assert "hidden-value" not in repr(loaded)


def test_capabilities_are_bound_to_purpose_user_and_time():
    token, _ = signing.issue("download", "a1", "t1", "u1", 60)
    assert signing.verify(token, "download", "t1", "u1") == "a1"
    for args in [("upload", "t1", "u1"), ("download", "t2", "u1"), ("download", "t1", "u2")]:
        with pytest.raises(LunaError):
            signing.verify(token, *args)
    for bad in ["", "a.b", token[:-2] + "AA", "x" * 40, token + ".x"]:
        with pytest.raises(LunaError):
            signing.verify(bad, "download", "t1", "u1")
    expired, _ = signing.issue("download", "a1", "t1", "u1", -1)
    with pytest.raises(LunaError) as caught:
        signing.verify(expired, "download", "t1", "u1")
    assert caught.value.code == ErrorCode.CAPABILITY_EXPIRED


def fake_clamd(reply: bytes) -> str:
    server = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        conn, _ = server.accept()
        with conn, conn.makefile("rb") as stream:
            stream.read(len(b"zINSTREAM\0"))
            while size := struct.unpack("!L", stream.read(4))[0]:
                stream.read(size)
            conn.sendall(reply)
        server.close()

    threading.Thread(target=serve, daemon=True).start()
    return f"127.0.0.1:{server.getsockname()[1]}"


@pytest.mark.parametrize(("reply", "code"), [
    (b"stream: OK\0", None), (b"stream: Eicar-Test-Signature FOUND\0", ErrorCode.MALWARE_DETECTED),
    (b"INSTREAM size limit exceeded. ERROR\0", ErrorCode.SCANNER_UNAVAILABLE), (b"", ErrorCode.SCANNER_UNAVAILABLE),
])
def test_scanner_fails_closed(tmp_path, reply, code):
    path = tmp_path / "f"
    path.write_bytes(b"data" * 100)
    if code is None:
        scanner.scan(path, fake_clamd(reply))
        return
    with pytest.raises(LunaError) as caught:
        scanner.scan(path, fake_clamd(reply))
    assert caught.value.code == code


def test_scanner_outage(tmp_path):
    path = tmp_path / "f"
    path.write_bytes(b"x")
    with pytest.raises(LunaError) as caught:
        scanner.scan(path, "127.0.0.1:1")
    assert caught.value.code == ErrorCode.SCANNER_UNAVAILABLE and caught.value.retryable
