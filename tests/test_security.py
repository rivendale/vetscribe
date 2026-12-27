"""Security and privacy boundary tests for VetScribe."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import vetscribe.security as security
from vetscribe.security import (
    LocalOnlyViolationError,
    ensure_vault,
    is_loopback_endpoint,
    resolve_vault_dir,
    safe_vault_path,
    validate_bind_host,
    validate_local_endpoint,
)


@pytest.mark.parametrize(
    "url,expected_loopback",
    [
        ("http://127.0.0.1:11434/v1", True),
        ("http://localhost:11434/v1/", True),
        ("http://localhost.:11434/v1/", True),
        ("http://[::1]:1234/v1", True),
        ("http://192.168.1.50:11434/v1", False),
        ("http://172.24.16.1:11434/v1", False),
        ("http://10.0.0.5:8080/v1", False),
        ("https://127.0.0.1:8443/v1", True),
    ],
)
def test_allows_loopback_and_rfc1918_endpoints(url: str, expected_loopback: bool) -> None:
    cleaned = validate_local_endpoint(url)
    assert not cleaned.endswith("/")
    assert not cleaned.startswith("http://localhost.")
    assert is_loopback_endpoint(cleaned) is expected_loopback


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "ftp://127.0.0.1:21/v1",
        "file:///etc/passwd",
        "http://user:pass@127.0.0.1:11434/v1",
        "http://127.0.0.1:11434/v1?key=abc",
        "http://127.0.0.1:11434/v1#frag",
        "https://api.openai.com/v1",
        "http://ollama.internal:11434/v1",  # Arbitrary DNS hostname rejected (prevents DNS rebinding)
        "http://localhost.evil.com:11434/v1",
        "http://8.8.8.8:11434/v1",
        "http://172.32.0.1:11434/v1",  # Just outside RFC-1918 172.16.0.0/12
        "http://100.64.0.1:11434/v1",  # CGNAT range
        "http://2130706433:11434/v1",  # Integer IP form
        "http://0x7f000001:11434/v1",  # Hex IP form
        "http://169.254.169.254/latest/meta-data",
        "http://[fd00:ec2::254]/latest/meta-data",
        "http://[fd00:ec2::254%1]/latest/meta-data",  # Scoped IPv6 bypass guard
        "http://[fd00:ec2::254%25eth0]/latest/meta-data",
        "http://[fe80::1]:11434/v1",
        "http://0.0.0.0:11434/v1",
        "http://[::ffff:8.8.8.8]:11434/v1",
        "http://127.0.0.1:99999/v1",  # Out-of-range port
        "http://[::1/v1",  # Malformed IPv6 bracket
    ],
)
def test_blocks_non_local_and_unsafe_endpoints(bad_url: str) -> None:
    with pytest.raises(LocalOnlyViolationError):
        validate_local_endpoint(bad_url)


def test_bind_host_loopback_only() -> None:
    assert validate_bind_host("127.0.0.1") == "127.0.0.1"
    assert validate_bind_host("::1") == "::1"
    assert validate_bind_host("localhost") == "localhost"
    with pytest.raises(LocalOnlyViolationError):
        validate_bind_host("0.0.0.0")
    with pytest.raises(LocalOnlyViolationError):
        validate_bind_host("192.168.1.10")


def test_safe_vault_path_blocks_traversal_cross_subdir_and_nul(tmp_path: Path) -> None:
    vault = ensure_vault(tmp_path / "vault")
    assert (vault / "uploads").is_dir()
    assert (vault / "exports").is_dir()
    assert (vault / "db").is_dir()
    if os.name == "posix":
        assert (vault.stat().st_mode & 0o777) == 0o700
        assert ((vault / "db").stat().st_mode & 0o777) == 0o700

    good = safe_vault_path(vault, "abc123", "page_001.png", subdir="uploads")
    assert (vault / "uploads").resolve() in good.parents
    with pytest.raises(LocalOnlyViolationError):
        safe_vault_path(vault, "..", "etc", "passwd")
    with pytest.raises(LocalOnlyViolationError):
        safe_vault_path(vault, "../db/vetscribe.sqlite3", subdir="uploads")
    with pytest.raises(LocalOnlyViolationError):
        safe_vault_path(vault, "/etc/passwd")
    with pytest.raises(LocalOnlyViolationError):
        safe_vault_path(vault, ".")
    with pytest.raises(LocalOnlyViolationError):
        safe_vault_path(vault, "abc\x00.png", subdir="uploads")
    with pytest.raises(LocalOnlyViolationError):
        safe_vault_path(vault, "file.png", subdir="up\x00loads")


def test_empty_vault_env_falls_back_to_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake_default = tmp_path / "default-vault"
    monkeypatch.setattr(security, "DEFAULT_VAULT_DIR", fake_default)
    monkeypatch.setenv("VETSCRIBE_VAULT_DIR", "   ")
    resolved = resolve_vault_dir()
    assert resolved == fake_default.resolve()
    ensured = ensure_vault()
    assert ensured == fake_default.resolve()
    if os.name == "posix":
        assert (ensured.stat().st_mode & 0o777) == 0o700


def test_symlinked_vault_root_and_subdir_refused(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link_root = tmp_path / "link-root"
    link_root.symlink_to(real_dir)
    with pytest.raises(LocalOnlyViolationError):
        ensure_vault(link_root)

    vault = ensure_vault(tmp_path / "vault2")
    (vault / "uploads").rmdir()
    (vault / "uploads").symlink_to(real_dir)
    with pytest.raises(LocalOnlyViolationError):
        ensure_vault(vault)
