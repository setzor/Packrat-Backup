import base64
import stat
import sys
import types

import pytest

from packrat.passwords import (
    _fallback_path,
    forget_password,
    load_password,
    store_password,
    validate_password,
)


def test_empty_password_rejected():
    assert validate_password("") == "Please enter a password."


def test_short_password_rejected():
    assert "at least 8" in validate_password("short")


def test_good_password_accepted():
    assert validate_password("correct horse battery") == ""


class _FakeKeyring:
    priority = 5

    def __init__(self):
        self.store = {}

    def set_password(self, service, user, password):
        self.store[(service, user)] = password

    def get_password(self, service, user):
        return self.store.get((service, user))

    def delete_password(self, service, user):
        self.store.pop((service, user), None)


@pytest.fixture()
def fake_keyring(monkeypatch):
    fake = _FakeKeyring()
    module = types.ModuleType("keyring")
    module.get_keyring = lambda: fake
    module.set_password = fake.set_password
    module.get_password = fake.get_password
    module.delete_password = fake.delete_password
    monkeypatch.setitem(sys.modules, "keyring", module)
    return fake


@pytest.fixture()
def config_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path / "config"


def test_store_writes_own_file_even_with_keyring(fake_keyring, config_home):
    assert store_password("correct horse battery") is True
    path = _fallback_path()
    assert path.exists()
    token = path.read_text().strip()
    assert base64.b64decode(token).decode() == "correct horse battery"
    mode = stat.S_IMODE(path.stat().st_mode)
    assert mode == 0o600
    assert fake_keyring.store[("Packrat Backup", "restic-password")] == "correct horse battery"


def test_load_prefers_own_file_over_keyring(fake_keyring, config_home):
    fake_keyring.store[("Packrat Backup", "restic-password")] = "keyring-only-old"
    store_password("file-password-1")
    assert load_password() == "file-password-1"


def test_load_falls_back_to_keyring_only_entry(fake_keyring, config_home):
    fake_keyring.store[("Packrat Backup", "restic-password")] = "legacy-kwallet-pw"
    assert not _fallback_path().exists()
    assert load_password() == "legacy-kwallet-pw"


def test_load_works_without_any_keyring(config_home, monkeypatch):
    monkeypatch.setitem(sys.modules, "keyring", None)
    assert store_password("own-file-password") is True
    assert load_password() == "own-file-password"


def test_forget_password_removes_both(fake_keyring, config_home):
    store_password("correct horse battery")
    forget_password()
    assert not _fallback_path().exists()
    assert fake_keyring.store == {}
    assert load_password() is None


def test_store_empty_password_fails(fake_keyring, config_home):
    assert store_password("") is False
    assert not _fallback_path().exists()
