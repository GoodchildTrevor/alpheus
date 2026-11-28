"""Exception classes of the Alpheus backend."""


class AlpheusError(Exception):
    """Base class for errors that the command line reports without a traceback."""


class ConfigError(AlpheusError):
    """A required setting is missing or has an invalid value."""


class CredentialStoreError(AlpheusError):
    """The operating system's credential store cannot save or delete a key."""


class TelegramNotAuthorizedError(AlpheusError):
    """The Telegram session file is missing or no longer signed in."""


class EmbeddingsError(AlpheusError):
    """The embeddings API cannot be reached or gave an answer that cannot be used."""


class TelegramLoginError(AlpheusError):
    """Telegram refused the sign-in, for example because of a wrong two-step password."""


class VkApiError(AlpheusError):
    """The VK API answered a call with an error.

    :ivar code: Numeric error code from VK; ``config.VK_ERROR_*`` name the handled ones.
    """

    def __init__(self, code: int, message: str) -> None:
        """Store the error code and build the message.

        :param code: Numeric error code from VK.
        :param message: Error text from VK. VK does not put the token into it.
        """
        super().__init__(f"VK API error {code}: {message}")
        self.code = code


class SettingsTransferError(AlpheusError):
    """A settings file cannot be read or is not an Alpheus settings file."""
