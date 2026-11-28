"""Keys kept in the operating system's credential store.

On Windows the store is Credential Manager: a key is encrypted for the signed-in user and
never lies in a file of the project. Any program that runs under the same user account can
read it, so the store protects against leaks into files, logs and chat, not against other
programs of the same user.

Environment variables still win over the store, so Docker and the tests work without it.
"""

from __future__ import annotations

import logging

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

from alpheus import config
from alpheus.exceptions import CredentialStoreError

logger = logging.getLogger(__name__)


def _entry_name(name: str) -> str:
    """Return the name of the store entry that holds one key.

    :param name: Key name, one of ``config.SECRET_LABELS``.
    :return: The entry name, for example ``alpheus/vk-token``.
    """
    return f"{config.CREDENTIAL_SERVICE}/{name}"


def read_secret(name: str) -> str | None:
    """Read one key from the credential store.

    A store that cannot be used (none on the machine, locked) counts as an empty one, so
    the caller falls back to hidden input.

    :param name: Key name, one of ``config.SECRET_LABELS``.
    :return: The stripped value, or ``None`` when the key is not stored.
    """
    try:
        value = keyring.get_password(_entry_name(name), name)
    except KeyringError as err:
        # Docker images and headless Linux have no usable store. That is normal there:
        # the keys come from environment variables instead.
        logger.debug("The credential store is not available for %s: %s", name, type(err).__name__)
        return None
    value = (value or "").strip()
    if not value:
        return None
    logger.info("Read %s from the credential store", name)
    return value


def store_secret(name: str, value: str) -> None:
    """Save one key in the credential store, replacing the value saved before.

    :param name: Key name, one of ``config.SECRET_LABELS``.
    :param value: The key itself.
    :raises CredentialStoreError: If the store cannot save it.
    """
    try:
        keyring.set_password(_entry_name(name), name, value)
    except KeyringError as err:
        raise CredentialStoreError(
            f"The credential store cannot save {name} ({type(err).__name__})"
        ) from err


def delete_secret(name: str) -> bool:
    """Delete one key from the credential store.

    :param name: Key name, one of ``config.SECRET_LABELS``.
    :return: ``True`` when the key was stored and is now deleted, ``False`` when it was not
        stored.
    :raises CredentialStoreError: If the store cannot delete it.
    """
    try:
        keyring.delete_password(_entry_name(name), name)
    except PasswordDeleteError:
        # keyring reports a missing entry with this error; there is nothing to delete.
        return False
    except KeyringError as err:
        raise CredentialStoreError(
            f"The credential store cannot delete {name} ({type(err).__name__})"
        ) from err
    return True
