"""Command-line entry point: database setup, Telegram sign-in, stored keys and the collectors."""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import getpass
import io
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from alpheus import config, secret_store
from alpheus.db.engine import create_db_engine, create_session_factory, init_db
from alpheus.exceptions import AlpheusError, ConfigError
from alpheus.logging_setup import configure_logging
from alpheus.settings import Settings, load_settings

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser of the ``alpheus`` command.

    :return: Parser with one sub-command per action.
    """
    parser = argparse.ArgumentParser(prog="alpheus", description="Alpheus personal feed.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-db", help="create the database tables")
    commands.add_parser("telegram-login", help="sign in to Telegram and save the session file")

    sync = commands.add_parser("sync-sources", help="import the list of VK communities (Telegram channels are added by link)")
    collect = commands.add_parser("collect", help="collect new posts in a loop")
    collect.add_argument("--once", action="store_true", help="run one cycle and exit")
    for command in (sync, collect):
        command.add_argument(
            "--only",
            choices=config.COLLECTOR_PLATFORMS,
            help="use one platform instead of every platform that is set up",
        )
    vk_add = commands.add_parser(
        "vk-add", help="add VK communities by id, short name or address and switch them on"
    )
    vk_add.add_argument("communities", nargs="+", help="for example 1, apiclub or vk.com/apiclub")

    secret_names = list(config.SECRET_LABELS)
    secret_set = commands.add_parser(
        "secret-set", help="save a key in the credential store; the input is hidden"
    )
    secret_set.add_argument("name", choices=secret_names)
    secret_delete = commands.add_parser(
        "secret-delete", help="delete a key from the credential store"
    )
    secret_delete.add_argument("name", choices=secret_names)
    commands.add_parser("secret-list", help="show which keys are in the credential store")
    commands.add_parser(
        "embeddings-check", help="send test texts to the embeddings API and compare them"
    )
    commands.add_parser(
        "ads-scan", help="apply the ad rules to all stored posts again and count the matches"
    )
    commands.add_parser(
        "events-update", help="embed the new posts and group the recent ones into events"
    )
    cleanup = commands.add_parser(
        "cleanup",
        help=f"delete posts older than {config.ENV_KEEP_DAYS} days (saved and filed posts stay)",
    )
    cleanup.add_argument(
        "--days", type=int, help=f"days to keep instead of {config.ENV_KEEP_DAYS}"
    )
    cleanup.add_argument(
        "--dry-run", action="store_true", help="only count what would be deleted"
    )
    export = commands.add_parser(
        "export-settings",
        help="write sources, folders, muted words and saved posts to a JSON file",
    )
    export.add_argument("file", type=Path, help="JSON file to write")
    import_ = commands.add_parser(
        "import-settings", help="add the settings of an export-settings file to this database"
    )
    import_.add_argument("file", type=Path, help="JSON file from export-settings")
    return parser


def _parse_telegram_api_id(text: str) -> int:
    """Convert a typed or stored Telegram API id to an integer.

    :param text: The id as text.
    :return: The id.
    :raises ConfigError: If the text is not an integer. The text itself is not reported,
        because it is a secret.
    """
    try:
        return int(text.strip())
    except ValueError as err:
        raise ConfigError("The Telegram API id must be an integer") from err


def with_telegram_credentials(settings: Settings) -> Settings:
    """Return settings that hold the Telegram API credentials.

    A credential missing from the environment is read from the credential store, and one
    missing there too is asked for with hidden input. No way stores it in a file or shows
    it on screen.

    :param settings: Settings read from the environment.
    :return: Settings with both credentials set.
    :raises ConfigError: If a credential is missing and there is no terminal to ask in, or
        if a typed or stored value is invalid.
    """
    api_id = settings.telegram_api_id
    if api_id is None:
        stored_id = secret_store.read_secret(config.SECRET_TELEGRAM_API_ID)
        api_id = None if stored_id is None else _parse_telegram_api_id(stored_id)
    api_hash = settings.telegram_api_hash or secret_store.read_secret(
        config.SECRET_TELEGRAM_API_HASH
    )
    if api_id is not None and api_hash:
        return dataclasses.replace(settings, telegram_api_id=api_id, telegram_api_hash=api_hash)

    if not sys.stdin.isatty():
        raise ConfigError(
            f"Set {config.ENV_TELEGRAM_API_ID} and {config.ENV_TELEGRAM_API_HASH} or save the "
            "keys with `secret-set`: there is no terminal to ask for them"
        )
    if api_id is None:
        api_id = _parse_telegram_api_id(getpass.getpass("Telegram API id (input is hidden): "))
    if not api_hash:
        api_hash = getpass.getpass("Telegram API hash (input is hidden): ").strip()
        if not api_hash:
            raise ConfigError("The Telegram API hash is empty")
    return dataclasses.replace(settings, telegram_api_id=api_id, telegram_api_hash=api_hash)


def with_vk_token(settings: Settings) -> Settings:
    """Return settings that hold the VK token when one is available.

    A token missing from the environment is read from the credential store, and one
    missing there too is asked for with hidden input. An empty answer means "do not use VK
    now".

    :param settings: Settings read from the environment.
    :return: Settings with the token set, or without a token when there is none.
    """
    if settings.vk_token:
        return settings
    token = secret_store.read_secret(config.SECRET_VK_TOKEN)
    if token is None and sys.stdin.isatty():
        token = getpass.getpass("VK access token (input is hidden, Enter to skip VK): ").strip()
    return dataclasses.replace(settings, vk_token=token or None)


def with_embeddings_key(settings: Settings) -> Settings:
    """Return settings that hold the embeddings API key when the store has one.

    There is no prompt: an API without a master key needs no key at all.

    :param settings: Settings read from the environment.
    :return: Settings with the key set when the environment or the store has one.
    """
    if settings.embeddings_key:
        return settings
    key = secret_store.read_secret(config.SECRET_EMBEDDINGS_KEY)
    return dataclasses.replace(settings, embeddings_key=key)


def _missing_vk_token() -> ConfigError:
    """Build the error for a VK command that has no token.

    :return: The error, ready to raise.
    """
    return ConfigError(
        f"The VK token is missing: set {config.ENV_VK_TOKEN} or run "
        f"`secret-set {config.SECRET_VK_TOKEN}`"
    )


def telegram_session_exists(settings: Settings) -> bool:
    """Tell whether a Telegram session file was saved by ``telegram-login``.

    Telethon adds ".session" to a path that does not end with it, so both names are
    checked.

    :param settings: Settings with the session path.
    :return: ``True`` when the file exists.
    """
    path = settings.telegram_session
    return path.exists() or Path(f"{path}.session").exists()


def select_platforms(settings: Settings, only: str | None) -> tuple[Settings, list[str]]:
    """Decide which platforms to use and complete their credentials.

    Without ``only``, every platform that is set up is used: Telegram when a session
    file exists, VK when a token is given. With ``only``, that platform must be set up.

    :param settings: Settings read from the environment.
    :param only: One platform chosen on the command line, or ``None``.
    :return: Settings with the credentials filled in, and the platforms to use.
    :raises ConfigError: If no platform is set up, or the chosen one is not.
    """
    platforms = []

    if only in (None, config.PLATFORM_TELEGRAM):
        if telegram_session_exists(settings):
            settings = with_telegram_credentials(settings)
            platforms.append(config.PLATFORM_TELEGRAM)
        elif only:
            raise ConfigError("Telegram is not signed in; run `telegram-login` first")
        else:
            logger.info("Telegram is skipped: no session file; run `telegram-login` to add it")

    if only in (None, config.PLATFORM_VK):
        settings = with_vk_token(settings)
        if settings.vk_token:
            platforms.append(config.PLATFORM_VK)
        elif only:
            raise _missing_vk_token()
        else:
            logger.info(
                "VK is skipped: no token; set %s or run `secret-set %s` to add it",
                config.ENV_VK_TOKEN,
                config.SECRET_VK_TOKEN,
            )

    # Feeds need no credentials, so RSS is always set up.
    if only in (None, config.PLATFORM_RSS):
        platforms.append(config.PLATFORM_RSS)

    if not platforms:
        raise ConfigError(
            "No platform is set up: sign in with `telegram-login` or give a VK token"
        )
    return settings, platforms


def _run_command(args: argparse.Namespace, settings: Settings) -> int:
    """Run the chosen sub-command.

    The collector modules are imported only by the commands that need them, so
    ``init-db`` works without Telethon or a network.

    :param args: Parsed command-line arguments.
    :param settings: Settings read from the environment.
    :return: Process exit code.
    :raises AlpheusError: If a setting is missing or a platform rejects the credentials.
    """
    if args.command == "embeddings-check":
        # Needs no database, so it runs before the tables are touched.
        from alpheus.events.embeddings import check_embeddings

        settings = with_embeddings_key(settings)
        size, same, other = asyncio.run(check_embeddings(settings))
        # The result of the command, not log lines.
        print(f"Model {settings.embeddings_model}: vectors of {size} numbers")
        print(f"Same event, other words: similarity {same:.3f}")
        print(f"Unrelated text:          similarity {other:.3f}")
        return 0

    engine = create_db_engine(settings.database_url)
    init_db(engine)
    if args.command == "init-db":
        logger.info("Database tables are ready")
        return 0

    if args.command == "ads-scan":
        from alpheus.feed.ads import scan_all_items

        with create_session_factory(engine)() as session:
            counts, checked = scan_all_items(session)
            session.commit()
        # The result of the command, not log lines.
        print(f"Checked {checked} posts, {sum(counts.values())} match an ad rule")
        for rule, count in counts.most_common():
            print(f"  {rule}: {count}")
        return 0

    if args.command == "cleanup":
        from alpheus.maintenance.cleanup import clean_up

        keep_days = args.days if args.days is not None else settings.keep_days
        if keep_days is None:
            raise ConfigError(f"Set {config.ENV_KEEP_DAYS} or pass --days")
        if keep_days < config.MIN_KEEP_DAYS:
            raise ConfigError(f"Keep at least {config.MIN_KEEP_DAYS} days")
        result = clean_up(
            create_session_factory(engine), keep_days, settings.media_dir, dry_run=args.dry_run
        )
        # The result of the command, not log lines.
        verb = "Would delete" if args.dry_run else "Deleted"
        print(f"{verb} {result.posts} posts collected more than {keep_days} days ago")
        print(f"{verb} {result.previews} preview files")
        print(f"{verb} {len(result.sources)} switched-off sources without posts")
        for title in result.sources:
            print(f"  {title}")
        return 0

    if args.command == "export-settings":
        from alpheus.maintenance.transfer import export_settings, write_settings_file

        data = export_settings(create_session_factory(engine), settings.media_dir)
        write_settings_file(data, args.file)
        previews = sum(len(post["previews"]) for post in data["posts"])
        # The result of the command, not log lines.
        print(f"Wrote {args.file}")
        print(f"Sources: {len(data['sources'])}, folders: {len(data['folders'])}, "
              f"muted words: {len(data['muted'])}")
        print(f"Saved or filed posts: {len(data['posts'])} with {previews} previews")
        return 0

    if args.command == "import-settings":
        from alpheus.maintenance.transfer import import_settings, read_settings_file

        result = import_settings(
            create_session_factory(engine), read_settings_file(args.file), settings.media_dir
        )
        # The result of the command, not log lines.
        print(f"Added sources: {result.sources}, folders: {result.folders}, "
              f"channels in folders: {result.folder_sources}")
        print(f"Added muted words: {result.muted}, events-off marks: {result.events_off}")
        print(f"Added posts: {result.posts}, previews: {result.previews}")
        for line in result.skipped:
            print(f"  skipped {line}")
        return 0

    if args.command == "events-update":
        from alpheus.events.grouping import update_events

        settings = with_embeddings_key(settings)
        result = asyncio.run(update_events(settings, create_session_factory(engine)))
        # The result of the command, not log lines.
        print(f"Embedded {result.embedded} posts")
        print(f"Events: {result.events} with {result.grouped_items} posts")
        return 0

    if args.command == "telegram-login":
        from alpheus.telegram.client import login

        settings = with_telegram_credentials(settings)
        account_name = asyncio.run(login(settings))
        # The result of the command, not a log line.
        print(f"Signed in as {account_name}. Session file: {settings.telegram_session}")
        return 0

    if args.command == "vk-add":
        from alpheus.vk.collector import run_add

        settings = with_vk_token(settings)
        if not settings.vk_token:
            raise _missing_vk_token()
        results = asyncio.run(
            run_add(settings, create_session_factory(engine), args.communities)
        )
        for result in results:
            # The result of the command, not a log line.
            print(f"{result.outcome}: {result.title or result.ref}")
        return 0

    from alpheus.collection.runner import run_collectors, run_sync

    settings, platforms = select_platforms(settings, args.only)
    session_factory = create_session_factory(engine)

    if args.command == "sync-sources":
        created = asyncio.run(run_sync(settings, session_factory, platforms))
        for platform, count in created.items():
            print(f"New {platform} sources: {count}")
        return 0

    if not args.once and settings.embeddings_url:
        settings = with_embeddings_key(settings)
    all_ok = asyncio.run(run_collectors(settings, session_factory, platforms, once=args.once))
    return 0 if all_ok else 1


def _run_secret_command(args: argparse.Namespace) -> int:
    """Run one of the ``secret-*`` commands. They need no database and no settings.

    The value of a key is never printed: ``secret-list`` shows only whether each key is
    stored.

    :param args: Parsed command-line arguments.
    :return: Process exit code.
    :raises ConfigError: If there is no terminal for hidden input, or the typed value is
        empty or invalid.
    :raises CredentialStoreError: If the credential store cannot save or delete the key.
    """
    if args.command == "secret-list":
        for name in config.SECRET_LABELS:
            state = "stored" if secret_store.read_secret(name) else "not stored"
            print(f"{name}: {state}")
        return 0

    if args.command == "secret-delete":
        deleted = secret_store.delete_secret(args.name)
        print(f"Deleted {args.name}" if deleted else f"{args.name} was not stored")
        return 0

    if not sys.stdin.isatty():
        raise ConfigError("secret-set needs a terminal for the hidden input")
    label = config.SECRET_LABELS[args.name]
    value = getpass.getpass(f"{label} (input is hidden): ").strip()
    if not value:
        raise ConfigError(f"Nothing was entered; {args.name} is unchanged")
    if args.name == config.SECRET_TELEGRAM_API_ID:
        _parse_telegram_api_id(value)
    secret_store.store_secret(args.name, value)
    print(f"Saved {args.name} in the credential store")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run the ``alpheus`` command.

    :param argv: Command-line arguments; ``sys.argv`` when omitted.
    :return: Process exit code.
    """
    args = build_parser().parse_args(argv)
    # Channel titles can hold emoji that a Windows console code page cannot show; such a
    # character is printed as "?" instead of failing the command after its work is done.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")
    try:
        if args.command.startswith("secret-"):
            configure_logging(config.SECRET_COMMAND_LOG_LEVEL)
            return _run_secret_command(args)
        settings = load_settings()
        configure_logging(settings.log_level)
        return _run_command(args, settings)
    except AlpheusError as err:
        # Expected setup problems are reported as one line, without a traceback.
        sys.stderr.write(f"error: {err}\n")
        return 1
    except KeyboardInterrupt:
        logger.info("Stopped by the user")
        return 130


if __name__ == "__main__":
    sys.exit(main())
