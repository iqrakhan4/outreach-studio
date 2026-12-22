"""Passwords and API keys. Order: environment variable, then the PC's own credential store, then memory only.
Nothing is ever written to a plain file."""

from __future__ import annotations

import os

SERVICE = "OutreachStudio"
ENV = {"gmail": "GMAIL_APP_PASSWORD"}
_memory: dict[str, str] = {}


def _keyring():
    try:
        import keyring
        from keyring.backends import fail

        return None if isinstance(keyring.get_keyring(), fail.Keyring) else keyring
    except Exception:
        return None


def can_remember() -> bool:
    return _keyring() is not None


def get(name: str) -> str | None:
    v = os.environ.get(ENV[name], "").strip() or _memory.get(name, "")
    if not v and (k := _keyring()):
        try:
            v = k.get_password(SERVICE, name) or ""
        except Exception:
            v = ""
    return (v.replace(" ", "") if name == "gmail" else v) or None


def put(name: str, value: str, remember: bool) -> None:
    _memory[name] = value.strip()
    if remember and (k := _keyring()):
        k.set_password(SERVICE, name, value.strip())


def forget(name: str) -> None:
    _memory.pop(name, None)
    if k := _keyring():
        try:
            k.delete_password(SERVICE, name)
        except Exception:
            pass
