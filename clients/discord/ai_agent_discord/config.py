"""Process environment for the Discord bot.

The agent reads the checkout `.env`. This bot reads a different file,
`~/.config/ai-agent-discord/.env`, so the bot token stays with the Discord
state and out of the agent configuration. A value already set in the process
environment wins over the file.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


@dataclass(frozen=True)
class DiscordConfig:
    token: str
    public_url: str
    oauth_host: str
    oauth_port: int
    state_path: Path
    guild_id: int | None


def default_env_path() -> Path:
    return Path.home() / ".config" / "ai-agent-discord" / ".env"


def read_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE lines. Blank lines and `#` comments are ignored."""
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export ") :].strip()
            if "=" not in stripped:
                continue
        name, value = stripped.split("=", 1)
        name = name.strip()
        if name:
            values[name] = _unquote(value.strip())
    return values


def env_file_warning(path: Path) -> str | None:
    if not path.is_file():
        return None
    mode = path.stat().st_mode & 0o777
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        return f"{path} is readable by other users. Restrict it with: chmod 600 {path}"
    return None


ENV_KEYS = (
    "DISCORD_BOT_TOKEN",
    "DISCORD_PUBLIC_URL",
    "DISCORD_OAUTH_HOST",
    "DISCORD_OAUTH_PORT",
    "DISCORD_GUILD_ID",
    "AI_AGENT_DISCORD_STATE",
)


def write_env_file(path: Path, updates: Mapping[str, str]) -> None:
    """Merge keys into the env file. The directory is owner-only, the file mode 600.

    An existing parent that is not the Discord config directory is left alone,
    so a custom path cannot chmod a shared directory such as `/tmp`.
    """
    parent = path.parent
    default_parent = default_env_path().parent.resolve()
    restrict_parent = parent.resolve() == default_parent or not parent.exists()
    parent.mkdir(parents=True, exist_ok=True)
    if restrict_parent:
        parent.chmod(stat.S_IRWXU)
    current = read_env_file(path)
    current.update(updates)
    _replace_private(path, _render_env(current))


def _render_env(values: Mapping[str, str]) -> str:
    lines = ["# Discord bot settings. This file is not the agent .env."]
    written: set[str] = set()
    for key in ENV_KEYS:
        if values.get(key, "").strip():
            lines.append(f"{key}={values[key]}")
            written.add(key)
    for key, value in values.items():
        if key not in written and value.strip():
            lines.append(f"{key}={value}")
    lines.append("")
    return "\n".join(lines)


def _replace_private(path: Path, text: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            descriptor = -1
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    temporary.chmod(stat.S_IRUSR | stat.S_IWUSR)
    os.replace(temporary, path)
    path.chmod(stat.S_IRUSR | stat.S_IWUSR)


def load_config(
    environ: Mapping[str, str] | None = None,
    *,
    env_file: Path | None = None,
) -> DiscordConfig:
    env, source = _resolve_environ(environ, env_file)
    token = env.get("DISCORD_BOT_TOKEN", "").strip()
    if not token:
        raise ValueError(f"Set DISCORD_BOT_TOKEN{_where(source)} to the Discord bot token.")
    public = env.get("DISCORD_PUBLIC_URL", "").strip()
    if not public:
        raise ValueError(
            "Set DISCORD_PUBLIC_URL"
            f"{_where(source)} to the https origin where this bot's "
            "/callback redirect is reachable."
        )
    redirect_url(public)
    host = env.get("DISCORD_OAUTH_HOST", "0.0.0.0").strip() or "0.0.0.0"
    port_text = env.get("DISCORD_OAUTH_PORT", "53683").strip() or "53683"
    try:
        port = int(port_text)
    except ValueError as exc:
        raise ValueError(f"DISCORD_OAUTH_PORT is not a port: {port_text}") from exc
    if port < 0 or port > 65535:
        raise ValueError(f"DISCORD_OAUTH_PORT is not a port: {port_text}")
    state = env.get("AI_AGENT_DISCORD_STATE", "").strip()
    path = Path(state) if state else Path.home() / ".config" / "ai-agent-discord" / "state.json"
    guild_text = env.get("DISCORD_GUILD_ID", "").strip()
    guild_id = None
    if guild_text:
        if not guild_text.isdigit():
            raise ValueError("DISCORD_GUILD_ID must be a numeric server id.")
        guild_id = int(guild_text)
    return DiscordConfig(
        token=token,
        public_url=public.rstrip("/"),
        oauth_host=host,
        oauth_port=port,
        state_path=path,
        guild_id=guild_id,
    )


def redirect_url(public_url: str) -> str:
    origin = public_url.strip().rstrip("/")
    parsed = urlparse(origin)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("DISCORD_PUBLIC_URL must be an http or https origin.")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ValueError("DISCORD_PUBLIC_URL must be the origin only, without a path.")
    if parsed.username or parsed.password:
        raise ValueError("DISCORD_PUBLIC_URL must not include a username or password.")
    return f"{origin}/callback"


def _resolve_environ(
    environ: Mapping[str, str] | None,
    env_file: Path | None,
) -> tuple[Mapping[str, str], Path | None]:
    if environ is not None and env_file is None:
        return environ, None
    process = os.environ if environ is None else environ
    path = env_file if env_file is not None else env_path(process)
    merged = read_env_file(path)
    for key, value in process.items():
        if value.strip():
            merged[key] = value
    return merged, path


def env_path(process: Mapping[str, str] | None = None) -> Path:
    process = os.environ if process is None else process
    override = process.get("AI_AGENT_DISCORD_ENV", "").strip()
    if override:
        return Path(override)
    return default_env_path()


def _where(source: Path | None) -> str:
    if source is None:
        return ""
    return f" in {source}"


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value
