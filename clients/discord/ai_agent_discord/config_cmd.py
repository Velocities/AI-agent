"""`ai-agent-discord config`: write the bot env file, or print its path."""

from __future__ import annotations

import argparse
import getpass
import sys
from collections.abc import Mapping
from pathlib import Path

from ai_agent_discord.config import (
    ENV_KEYS,
    env_path,
    read_env_file,
    redirect_url,
    write_env_file,
)


def main(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    interactive: bool | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="ai-agent-discord config",
        description="Configure the Discord bot environment file.",
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("path", help="Print the full path of the env file.")
    set_parser = sub.add_parser("set", help="Write Discord bot settings into the env file.")
    set_parser.add_argument("--token", help="DISCORD_BOT_TOKEN. The bot token from the Discord developer portal.")
    set_parser.add_argument(
        "--public-url",
        help="DISCORD_PUBLIC_URL. https origin where /callback is reachable.",
    )
    set_parser.add_argument("--oauth-host", help="DISCORD_OAUTH_HOST. Bind address for /callback.")
    set_parser.add_argument("--oauth-port", help="DISCORD_OAUTH_PORT. Bind port for /callback.")
    set_parser.add_argument("--guild-id", help="DISCORD_GUILD_ID. Sync slash commands to this server immediately.")
    set_parser.add_argument(
        "--state",
        help="AI_AGENT_DISCORD_STATE. Path of the deployments and sign-in file.",
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    path = env_path(environ).expanduser().resolve()
    if args.command is None:
        parser.print_help()
        return 0
    if args.command == "path":
        print(path)
        return 0
    if args.command == "set":
        return _set(args, path, interactive=interactive)
    parser.print_help()
    return 0


def _set(args: argparse.Namespace, path: Path, *, interactive: bool | None) -> int:
    provided = _provided(args)
    if not provided:
        if interactive is None:
            interactive = sys.stdin.isatty()
        if not interactive:
            print(
                "Pass at least one setting, for example: "
                "ai-agent-discord config set --token TOKEN --public-url https://bot.example.com",
                file=sys.stderr,
            )
            return 2
        token = getpass.getpass("Discord bot token: ").strip()
        public = input("Public URL: ").strip()
        if token:
            provided["DISCORD_BOT_TOKEN"] = token
        if public:
            provided["DISCORD_PUBLIC_URL"] = public
        if not provided:
            print("No settings entered.", file=sys.stderr)
            return 2
    try:
        updates = _validate(provided)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    write_env_file(path, updates)
    print(f"Updated {path}")
    saved = read_env_file(path)
    missing = [
        key
        for key in ("DISCORD_BOT_TOKEN", "DISCORD_PUBLIC_URL")
        if not saved.get(key, "").strip()
    ]
    if missing:
        print(
            f"Still missing in {path}: {', '.join(missing)}",
            file=sys.stderr,
        )
    return 0


def _provided(args: argparse.Namespace) -> dict[str, str]:
    pairs = {
        "DISCORD_BOT_TOKEN": args.token,
        "DISCORD_PUBLIC_URL": args.public_url,
        "DISCORD_OAUTH_HOST": args.oauth_host,
        "DISCORD_OAUTH_PORT": args.oauth_port,
        "DISCORD_GUILD_ID": args.guild_id,
        "AI_AGENT_DISCORD_STATE": args.state,
    }
    return {key: value.strip() for key, value in pairs.items() if value is not None and value.strip()}


def _validate(updates: Mapping[str, str]) -> dict[str, str]:
    checked = dict(updates)
    public = checked.get("DISCORD_PUBLIC_URL")
    if public is not None:
        redirect_url(public)
        checked["DISCORD_PUBLIC_URL"] = public.rstrip("/")
    port = checked.get("DISCORD_OAUTH_PORT")
    if port is not None:
        try:
            number = int(port)
        except ValueError as exc:
            raise ValueError(f"DISCORD_OAUTH_PORT is not a port: {port}") from exc
        if number < 0 or number > 65535:
            raise ValueError(f"DISCORD_OAUTH_PORT is not a port: {port}")
        checked["DISCORD_OAUTH_PORT"] = str(number)
    guild = checked.get("DISCORD_GUILD_ID")
    if guild is not None and not guild.isdigit():
        raise ValueError("DISCORD_GUILD_ID must be a numeric server id.")
    for key, value in checked.items():
        if key not in ENV_KEYS:
            raise ValueError(f"Unknown setting: {key}")
        if "\n" in value or "\r" in value:
            raise ValueError(f"{key} must be a single line.")
    return checked
