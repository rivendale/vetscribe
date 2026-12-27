"""Privacy & local-only security guards for VetScribe (delegating core guards to localscribe)."""

from __future__ import annotations

from pathlib import Path

from localscribe.security import (
    ALLOWED_LOOPBACK_HOSTS,
    DEFAULT_LLM_URL,
    LocalOnlyViolationError,
    ensure_vault as _ensure_vault,
    is_loopback_endpoint,
    resolve_vault_dir as _resolve_vault_dir,
    safe_vault_path,
    validate_bind_host as _validate_bind_host,
    validate_local_endpoint,
)

DEFAULT_VAULT_DIR = Path.home() / "vetscribe-vault"
VAULT_ENV_VAR = "VETSCRIBE_VAULT_DIR"


def validate_bind_host(host: str) -> str:
    """Allow binding the VetScribe web UI strictly to loopback interfaces."""
    return _validate_bind_host(host)


def resolve_vault_dir(vault_root: Path | None = None) -> Path:
    """Resolve the active vault directory from explicit arg, VETSCRIBE_VAULT_DIR, or DEFAULT_VAULT_DIR."""
    return _resolve_vault_dir(vault_root, env_var=VAULT_ENV_VAR, default_dir=DEFAULT_VAULT_DIR)


def ensure_vault(vault_root: Path | None = None) -> Path:
    """Create the local vault directory tree with restrictive owner-only permissions (0700)."""
    return _ensure_vault(
        vault_root,
        subdirs=("uploads", "exports", "db"),
        env_var=VAULT_ENV_VAR,
        default_dir=DEFAULT_VAULT_DIR,
    )


__all__ = [
    "ALLOWED_LOOPBACK_HOSTS",
    "DEFAULT_LLM_URL",
    "DEFAULT_VAULT_DIR",
    "VAULT_ENV_VAR",
    "LocalOnlyViolationError",
    "ensure_vault",
    "is_loopback_endpoint",
    "resolve_vault_dir",
    "safe_vault_path",
    "validate_bind_host",
    "validate_local_endpoint",
]
