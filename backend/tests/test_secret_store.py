"""Tests of the keys kept in the credential store."""

from __future__ import annotations

import keyring.core
import pytest
from factories import MemoryKeyring
from keyring.backend import KeyringBackend
from keyring.errors import KeyringLocked

from alpheus import config, secret_store
from alpheus.exceptions import CredentialStoreError


class LockedKeyring(KeyringBackend):
    """Credential store that refuses every call, like a locked or missing one."""

    priority = 1

    def get_password(self, service: str, username: str) -> str | None:
        """Refuse to read.

        :param service: Entry name.
        :param username: Key name.
        :raises KeyringLocked: Always.
        """
        raise KeyringLocked("locked")

    def set_password(self, service: str, username: str, password: str) -> None:
        """Refuse to save.

        :param service: Entry name.
        :param username: Key name.
        :param password: The value.
        :raises KeyringLocked: Always.
        """
        raise KeyringLocked("locked")

    def delete_password(self, service: str, username: str) -> None:
        """Refuse to delete.

        :param service: Entry name.
        :param username: Key name.
        :raises KeyringLocked: Always.
        """
        raise KeyringLocked("locked")


@pytest.fixture()
def locked_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the credential store refuse every call.

    :param monkeypatch: Pytest helper that restores the store afterwards.
    """
    monkeypatch.setattr(keyring.core, "get_keyring", LockedKeyring)


def test_stored_key_is_read_back(memory_keyring: MemoryKeyring) -> None:
    """Save a key and read it back, each key in its own store entry.

    :param memory_keyring: The in-memory credential store of the test.
    """
    secret_store.store_secret(config.SECRET_VK_TOKEN, "token")
    entry = f"{config.CREDENTIAL_SERVICE}/{config.SECRET_VK_TOKEN}"

    assert secret_store.read_secret(config.SECRET_VK_TOKEN) == "token"
    assert memory_keyring.values == {(entry, config.SECRET_VK_TOKEN): "token"}


@pytest.mark.parametrize("stored", [None, "", "  "])
def test_missing_or_blank_key_reads_as_none(stored: str | None) -> None:
    """Treat a missing key and a blank one the same way.

    :param stored: Value in the store, or ``None`` for no entry.
    """
    if stored is not None:
        secret_store.store_secret(config.SECRET_VK_TOKEN, stored)

    assert secret_store.read_secret(config.SECRET_VK_TOKEN) is None


def test_unusable_store_reads_as_empty(locked_keyring: None) -> None:
    """Fall back quietly when the store cannot be used, as in a Docker container.

    :param locked_keyring: Fixture that makes the store refuse every call.
    """
    assert secret_store.read_secret(config.SECRET_VK_TOKEN) is None


def test_unusable_store_cannot_save_or_delete(locked_keyring: None) -> None:
    """Report a store that refuses to save or delete, without the value in the message.

    :param locked_keyring: Fixture that makes the store refuse every call.
    """
    with pytest.raises(CredentialStoreError, match=config.SECRET_VK_TOKEN) as saved:
        secret_store.store_secret(config.SECRET_VK_TOKEN, "secret-value")
    with pytest.raises(CredentialStoreError):
        secret_store.delete_secret(config.SECRET_VK_TOKEN)

    assert "secret-value" not in str(saved.value)


def test_delete_tells_whether_the_key_was_stored() -> None:
    """Delete a stored key, and report a key that was not stored."""
    secret_store.store_secret(config.SECRET_VK_TOKEN, "token")

    assert secret_store.delete_secret(config.SECRET_VK_TOKEN) is True
    assert secret_store.read_secret(config.SECRET_VK_TOKEN) is None
    assert secret_store.delete_secret(config.SECRET_VK_TOKEN) is False
