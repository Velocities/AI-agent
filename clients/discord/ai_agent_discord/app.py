"""Entry point for the Discord bot (`ai-agent-discord`)."""

from __future__ import annotations

import sys

from ai_agent_discord.config import env_file_warning, env_path, load_config, redirect_url
from ai_agent_discord.oauth import LoginBroker, OAuthServer
from ai_agent_discord.store import UserStore


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    if args[:1] == ["config"]:
        from ai_agent_discord.config_cmd import main as config_main

        return config_main(args[1:])
    if args:
        print("usage: ai-agent-discord [config]", file=sys.stderr)
        return 2
    return _run_bot()


def _run_bot() -> int:
    try:
        config = load_config()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    warning = env_file_warning(env_path())
    if warning:
        print(warning, file=sys.stderr)
    try:
        from ai_agent_discord.bot import AgentBot
    except ImportError as exc:
        if "discord" in str(exc).lower() or exc.name == "discord":
            print(
                "Discord support is not installed. Run: pip install 'ai-agent[discord]'",
                file=sys.stderr,
            )
            return 1
        raise
    store = UserStore(config.state_path)
    broker = LoginBroker(store, redirect_url=redirect_url(config.public_url))
    oauth = OAuthServer(broker, config.oauth_host, config.oauth_port)
    try:
        oauth.start()
    except OSError as exc:
        print(
            f"Could not listen on {config.oauth_host}:{config.oauth_port}: {exc}",
            file=sys.stderr,
        )
        return 1
    bot = AgentBot(store, broker, guild_id=config.guild_id)
    try:
        import discord

        bot.run(config.token)
    except discord.LoginFailure:
        print("Discord rejected the bot token.", file=sys.stderr)
        return 1
    finally:
        oauth.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
