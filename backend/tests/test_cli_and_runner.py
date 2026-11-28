"""Tests of the platform selection on the command line and of the collector runner."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Any

import pytest

from alpheus import cli, config, secret_store
from alpheus.collection import runner
from alpheus.exceptions import ConfigError
from alpheus.settings import Settings, load_settings


class FakeTerminal(io.StringIO):
    """Standard input that claims to be a terminal, so the command line asks for keys."""

    def isatty(self) -> bool:
        """Claim to be a terminal.

        :return: Always ``True``.
        """
        return True


def type_hidden(monkeypatch: pytest.MonkeyPatch, *answers: str) -> list[str]:
    """Answer the hidden prompts of the command line with the given texts, in order.

    :param monkeypatch: Pytest helper that restores the real input afterwards.
    :param answers: Texts "typed" at the prompts.
    :return: List that receives every prompt shown.
    """
    prompts: list[str] = []
    replies = iter(answers)

    def fake_getpass(prompt: str = "") -> str:
        """Record the prompt and return the next answer.

        :param prompt: Prompt text.
        :return: The typed text.
        """
        prompts.append(prompt)
        return next(replies)

    monkeypatch.setattr(cli.sys, "stdin", FakeTerminal())
    monkeypatch.setattr(cli.getpass, "getpass", fake_getpass)
    return prompts


def make_settings(tmp_path: Path, *, telegram_session: bool = False, **env: str) -> Settings:
    """Build settings for a test, optionally with an existing Telegram session file.

    :param tmp_path: Temporary folder of the test.
    :param telegram_session: Create the session file, as ``telegram-login`` would.
    :param env: Extra environment variables.
    :return: The settings.
    """
    session_path = tmp_path / "me.session"
    if telegram_session:
        session_path.write_bytes(b"")
    return load_settings(
        {
            config.ENV_DATABASE_URL: "sqlite://",
            config.ENV_TELEGRAM_SESSION: str(session_path),
            **env,
        }
    )


@pytest.fixture(autouse=True)
def no_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the command line see no terminal, so it never waits for typed input.

    :param monkeypatch: Pytest helper that restores the real stream afterwards.
    """
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO())


def test_parser_reads_collect_options() -> None:
    """Parse the options of the ``collect`` command."""
    args = cli.build_parser().parse_args(["collect", "--once", "--only", "vk"])

    assert (args.command, args.once, args.only) == ("collect", True, "vk")


def test_parser_reads_several_vk_communities() -> None:
    """Accept several communities after ``vk-add``."""
    args = cli.build_parser().parse_args(["vk-add", "apiclub", "-1", "vk.com/club2"])

    assert (args.command, args.communities) == ("vk-add", ["apiclub", "-1", "vk.com/club2"])


def test_vk_add_without_token_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Report a missing VK token as one line, without calling VK.

    :param monkeypatch: Pytest helper used to set the environment.
    :param capsys: Pytest helper that captures the output.
    """
    monkeypatch.setenv(config.ENV_DATABASE_URL, "sqlite://")
    monkeypatch.delenv(config.ENV_VK_TOKEN, raising=False)

    exit_code = cli.main(["vk-add", "apiclub"])

    assert exit_code == 1
    assert config.SECRET_VK_TOKEN in capsys.readouterr().err


def test_every_set_up_platform_is_selected(tmp_path: Path) -> None:
    """Use Telegram and VK when both are set up.

    :param tmp_path: Temporary folder of the test.
    """
    settings = make_settings(
        tmp_path,
        telegram_session=True,
        **{
            config.ENV_TELEGRAM_API_ID: "1",
            config.ENV_TELEGRAM_API_HASH: "hash",
            config.ENV_VK_TOKEN: "token",
        },
    )

    _, platforms = cli.select_platforms(settings, None)

    assert platforms == [config.PLATFORM_TELEGRAM, config.PLATFORM_VK, config.PLATFORM_RSS]


def test_platform_that_is_not_set_up_is_skipped(tmp_path: Path) -> None:
    """Use VK and the feeds when Telegram was never signed in.

    :param tmp_path: Temporary folder of the test.
    """
    settings = make_settings(tmp_path, **{config.ENV_VK_TOKEN: "token"})

    _, platforms = cli.select_platforms(settings, None)

    assert platforms == [config.PLATFORM_VK, config.PLATFORM_RSS]


def test_feeds_need_nothing_set_up(tmp_path: Path) -> None:
    """Collect the feeds even when neither Telegram nor VK is set up.

    :param tmp_path: Temporary folder of the test.
    """
    _, platforms = cli.select_platforms(make_settings(tmp_path), None)

    assert platforms == [config.PLATFORM_RSS]


def test_only_limits_the_selection(tmp_path: Path) -> None:
    """Use one platform when ``--only`` names it, even if another is set up.

    :param tmp_path: Temporary folder of the test.
    """
    settings = make_settings(
        tmp_path,
        telegram_session=True,
        **{
            config.ENV_TELEGRAM_API_ID: "1",
            config.ENV_TELEGRAM_API_HASH: "hash",
            config.ENV_VK_TOKEN: "token",
        },
    )

    _, platforms = cli.select_platforms(settings, config.PLATFORM_VK)

    assert platforms == [config.PLATFORM_VK]


@pytest.mark.parametrize("only", [config.PLATFORM_TELEGRAM, config.PLATFORM_VK])
def test_selection_fails_when_nothing_is_set_up(tmp_path: Path, only: str | None) -> None:
    """Report a clear error when the wanted platforms are not set up.

    :param tmp_path: Temporary folder of the test.
    :param only: Platform named on the command line, or ``None``.
    """
    with pytest.raises(ConfigError):
        cli.select_platforms(make_settings(tmp_path), only)


def test_telegram_without_credentials_and_terminal_fails(tmp_path: Path) -> None:
    """Refuse to start Telegram when its API keys cannot be asked for.

    :param tmp_path: Temporary folder of the test.
    """
    settings = make_settings(tmp_path, telegram_session=True)

    with pytest.raises(ConfigError, match=config.ENV_TELEGRAM_API_ID):
        cli.select_platforms(settings, None)


def test_session_file_is_found_with_and_without_extension(tmp_path: Path) -> None:
    """Find the session file also when the configured path has no ".session" ending.

    :param tmp_path: Temporary folder of the test.
    """
    (tmp_path / "account.session").write_bytes(b"")
    env = {config.ENV_DATABASE_URL: "sqlite://"}

    with_extension = load_settings({**env, config.ENV_TELEGRAM_SESSION: str(tmp_path / "account")})
    missing = load_settings({**env, config.ENV_TELEGRAM_SESSION: str(tmp_path / "other")})

    assert cli.telegram_session_exists(with_extension) is True
    assert cli.telegram_session_exists(missing) is False


def test_vk_token_is_read_from_the_store(tmp_path: Path) -> None:
    """Use the stored VK token when the environment has none, without asking.

    :param tmp_path: Temporary folder of the test.
    """
    secret_store.store_secret(config.SECRET_VK_TOKEN, "stored-token")

    settings, platforms = cli.select_platforms(make_settings(tmp_path), None)

    assert platforms == [config.PLATFORM_VK, config.PLATFORM_RSS]
    assert settings.vk_token == "stored-token"


def test_environment_wins_over_the_store(tmp_path: Path) -> None:
    """Prefer the environment variable to the stored key.

    :param tmp_path: Temporary folder of the test.
    """
    secret_store.store_secret(config.SECRET_VK_TOKEN, "stored-token")

    settings = cli.with_vk_token(make_settings(tmp_path, **{config.ENV_VK_TOKEN: "env-token"}))

    assert settings.vk_token == "env-token"


def test_telegram_keys_are_read_from_the_store(tmp_path: Path) -> None:
    """Use the stored Telegram API keys when the environment has none.

    :param tmp_path: Temporary folder of the test.
    """
    secret_store.store_secret(config.SECRET_TELEGRAM_API_ID, "12345")
    secret_store.store_secret(config.SECRET_TELEGRAM_API_HASH, "stored-hash")

    settings, platforms = cli.select_platforms(
        make_settings(tmp_path, telegram_session=True), config.PLATFORM_TELEGRAM
    )

    assert platforms == [config.PLATFORM_TELEGRAM]
    assert (settings.telegram_api_id, settings.telegram_api_hash) == (12345, "stored-hash")


def test_only_the_missing_telegram_key_is_asked_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ask only for the key that is neither in the environment nor in the store.

    :param tmp_path: Temporary folder of the test.
    :param monkeypatch: Pytest helper used to fake the terminal.
    """
    prompts = type_hidden(monkeypatch, " typed-hash ")
    settings = make_settings(tmp_path, **{config.ENV_TELEGRAM_API_ID: "7"})

    settings = cli.with_telegram_credentials(settings)

    assert (settings.telegram_api_id, settings.telegram_api_hash) == (7, "typed-hash")
    assert len(prompts) == 1
    assert "hash" in prompts[0]


def test_stored_telegram_id_must_be_an_integer(tmp_path: Path) -> None:
    """Reject a stored Telegram API id that is not a number.

    :param tmp_path: Temporary folder of the test.
    """
    secret_store.store_secret(config.SECRET_TELEGRAM_API_ID, "not-a-number")
    secret_store.store_secret(config.SECRET_TELEGRAM_API_HASH, "stored-hash")

    with pytest.raises(ConfigError, match="integer"):
        cli.with_telegram_credentials(make_settings(tmp_path))


def test_secret_set_saves_the_typed_key_without_a_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Save a typed key, never print it, and work without the database setting.

    :param monkeypatch: Pytest helper used to fake the terminal and the environment.
    :param capsys: Pytest helper that captures the output.
    """
    monkeypatch.delenv(config.ENV_DATABASE_URL, raising=False)
    type_hidden(monkeypatch, "  s3cr3t-value  ")

    exit_code = cli.main(["secret-set", config.SECRET_VK_TOKEN])

    output = capsys.readouterr()
    assert exit_code == 0
    assert secret_store.read_secret(config.SECRET_VK_TOKEN) == "s3cr3t-value"
    assert f"Saved {config.SECRET_VK_TOKEN}" in output.out
    assert "s3cr3t-value" not in output.out + output.err


@pytest.mark.parametrize(
    ("name", "typed"),
    [(config.SECRET_VK_TOKEN, "   "), (config.SECRET_TELEGRAM_API_ID, "abc")],
)
def test_secret_set_rejects_empty_or_invalid_input(
    monkeypatch: pytest.MonkeyPatch, name: str, typed: str
) -> None:
    """Store nothing when the typed key is empty or not valid.

    :param monkeypatch: Pytest helper used to fake the terminal.
    :param name: Key name given on the command line.
    :param typed: Text typed at the hidden prompt.
    """
    type_hidden(monkeypatch, typed)

    assert cli.main(["secret-set", name]) == 1
    assert secret_store.read_secret(name) is None


def test_secret_set_needs_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse to save a key when there is no terminal for hidden input.

    :param monkeypatch: Pytest helper used to make sure nothing is asked.
    """
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": pytest.fail("asked"))

    assert cli.main(["secret-set", config.SECRET_VK_TOKEN]) == 1
    assert secret_store.read_secret(config.SECRET_VK_TOKEN) is None


def test_secret_list_shows_only_whether_keys_are_stored(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """List every key name with its state and never the value.

    :param capsys: Pytest helper that captures the output.
    """
    secret_store.store_secret(config.SECRET_VK_TOKEN, "s3cr3t-value")

    exit_code = cli.main(["secret-list"])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert output.splitlines() == [
        f"{config.SECRET_TELEGRAM_API_ID}: not stored",
        f"{config.SECRET_TELEGRAM_API_HASH}: not stored",
        f"{config.SECRET_VK_TOKEN}: stored",
        f"{config.SECRET_EMBEDDINGS_KEY}: not stored",
    ]
    assert "s3cr3t-value" not in output


def test_secret_delete_reports_what_it_did(capsys: pytest.CaptureFixture[str]) -> None:
    """Delete a stored key, then report that it is no longer stored.

    :param capsys: Pytest helper that captures the output.
    """
    secret_store.store_secret(config.SECRET_VK_TOKEN, "token")

    first = cli.main(["secret-delete", config.SECRET_VK_TOKEN])
    second = cli.main(["secret-delete", config.SECRET_VK_TOKEN])

    assert (first, second) == (0, 0)
    assert capsys.readouterr().out.splitlines() == [
        f"Deleted {config.SECRET_VK_TOKEN}",
        f"{config.SECRET_VK_TOKEN} was not stored",
    ]
    assert secret_store.read_secret(config.SECRET_VK_TOKEN) is None


def test_runner_keeps_other_collectors_running_after_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report a failed collector and still let the other one finish.

    :param tmp_path: Temporary folder of the test.
    :param monkeypatch: Pytest helper used to replace the real collectors.
    """
    finished: list[str] = []

    async def failing_collector(settings: Settings, session_factory: Any, *, once: bool) -> None:
        """Fail like a collector whose platform is not set up.

        :param settings: Runtime settings, unused.
        :param session_factory: Session factory, unused.
        :param once: Single-cycle flag, unused.
        :raises ConfigError: Always.
        """
        raise ConfigError("not set up")

    async def working_collector(settings: Settings, session_factory: Any, *, once: bool) -> None:
        """Finish like a collector that ran one cycle.

        :param settings: Runtime settings, unused.
        :param session_factory: Session factory, unused.
        :param once: Single-cycle flag, recorded to prove it was passed on.
        """
        finished.append(f"vk once={once}")

    monkeypatch.setattr(runner.telegram_collector, "run_collector", failing_collector)
    monkeypatch.setattr(runner.vk_collector, "run_collector", working_collector)
    platforms = [config.PLATFORM_TELEGRAM, config.PLATFORM_VK]

    all_ok = asyncio.run(runner.run_collectors(make_settings(tmp_path), None, platforms, once=True))
    only_working = asyncio.run(
        runner.run_collectors(make_settings(tmp_path), None, [config.PLATFORM_VK], once=True)
    )

    assert all_ok is False
    assert only_working is True
    assert finished == ["vk once=True", "vk once=True"]
