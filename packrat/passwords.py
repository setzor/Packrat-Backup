"""Packrat-managed password storage.

The backup password is sensitive. Packrat keeps it in its own file under the
user's config directory (base64-obfuscated, chmod 0600) so backups never
depend on an external keyring being available or unlocked. When a usable
system keyring exists the password is additionally mirrored there, and a
keyring-only entry (stored by older versions) is still read as a fallback —
but the keyring is never the sole copy.

The obfuscation hides the password from casual viewing; it is NOT encryption.
"""

from __future__ import annotations

import base64
import logging
import os
from typing import Optional

from .paths import config_dir

log = logging.getLogger(__name__)

_SERVICE = "Packrat Backup"
_USER = "restic-password"


def _keyring_usable() -> bool:
    """True when a real keyring backend (not the fail backend) is present."""
    try:
        import keyring  # type: ignore

        backend = keyring.get_keyring()
        return getattr(backend, "priority", 0) > 0
    except Exception:
        return False


def _fallback_path():
    return config_dir() / "password.b64"


def _obfuscate(password: str) -> str:
    return base64.b64encode(password.encode("utf-8")).decode("ascii")


def _deobfuscate(token: str) -> str:
    return base64.b64decode(token.encode("ascii")).decode("utf-8")


def _write_keyring(password: str) -> None:
    """Best-effort mirror into the system keyring; never fatal."""
    if not _keyring_usable():
        return
    try:
        import keyring  # type: ignore

        keyring.set_password(_SERVICE, _USER, password)
    except Exception as exc:
        log.warning("Keyring mirror write failed (%s); Packrat's own file is authoritative", exc)


def _read_keyring() -> Optional[str]:
    """Legacy fallback: read a keyring-only entry left by older versions."""
    if not _keyring_usable():
        return None
    try:
        import keyring  # type: ignore

        value = keyring.get_password(_SERVICE, _USER)
        if value:
            return value
    except Exception as exc:
        log.warning("Keyring read failed (%s)", exc)
    return None


def store_password(password: str) -> bool:
    """Persist the repository password. Returns True on success.

    Packrat's own file is always written and is the authoritative copy.
    """
    if not password:
        return False
    try:
        path = _fallback_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_obfuscate(password) + "\n")
        os.chmod(path, 0o600)
    except OSError as exc:
        log.error("Failed to store password: %s", exc)
        return False
    _write_keyring(password)
    return True


def load_password() -> Optional[str]:
    """Retrieve the stored repository password, if any.

    Packrat's own file wins; a keyring-only entry is used only when the file
    does not exist (e.g. stored by an older version).
    """
    try:
        path = _fallback_path()
        if path.exists():
            token = path.read_text().strip()
            if token:
                return _deobfuscate(token)
    except (OSError, ValueError) as exc:
        log.error("Failed to read password file: %s", exc)
    return _read_keyring()


def forget_password() -> None:
    try:
        path = _fallback_path()
        if path.exists():
            path.unlink()
    except OSError:
        pass
    if _keyring_usable():
        try:
            import keyring  # type: ignore

            keyring.delete_password(_SERVICE, _USER)
        except Exception:
            pass


def has_stored_password() -> bool:
    return load_password() is not None


def validate_password(password: str) -> str:
    """Return an error message, or an empty string when acceptable."""
    if not password:
        return "Please enter a password."
    if len(password) < 8:
        return "Password must be at least 8 characters."
    return ""
