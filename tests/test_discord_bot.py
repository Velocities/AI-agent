"""Discord bot state, sign-in, queue, and chat commands."""

from __future__ import annotations

import asyncio
import stat
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from ai_agent_cli.client_state import StoredSession
from ai_agent_cli.login import authorize_url, pkce_pair
from ai_agent_client.api import AgentApiError
from ai_agent_discord.chat import (
    ChatProblem,
    TurnText,
    bind_conversation,
    continue_chat,
    forget_deployment,
    list_chats,
    message_for_bot,
    parse_workflow_argument,
    use_deployment,
    workflow_command,
    workflow_gate,
)
from ai_agent_discord.app import main as discord_main
from ai_agent_discord.config import default_env_path, env_path, load_config, redirect_url
from ai_agent_discord.config_cmd import main as config_main
from ai_agent_discord.oauth import (
    LoginBroker,
    OAuthServer,
    discord_user_id_from_token,
)
from ai_agent_discord.present import decisions_for, explain_unreachable, explain_wait, pages
from ai_agent_discord.queue import DeploymentQueue
from ai_agent_discord.store import Deployment, UserStore

ALICE = 1001
BOB = 1002
ORIGIN = "https://agent.example.com"
OTHER = "https://other.example.com"


class _Config:
    def __init__(self, url: str, supabase: str = "https://proj.supabase.co", key: str = "publishable"):
        self.server_url = url
        self.supabase_url = supabase
        self.supabase_publishable_key = key


def _jwt(discord_id: str) -> str:
    import base64
    import json

    header = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode()
    body = json.dumps({"user_metadata": {"provider_id": discord_id}}).encode()
    payload = base64.urlsafe_b64encode(body).rstrip(b"=").decode()
    return f"{header}.{payload}."


def _store(tmp_path: Path) -> UserStore:
    return UserStore(tmp_path / "state.json")


def _deployment(url: str = ORIGIN, conversation_id: str | None = None) -> Deployment:
    return Deployment(
        server_url=url,
        supabase_url="https://proj.supabase.co",
        supabase_publishable_key="publishable",
        conversation_id=conversation_id,
    )


def _login_from_authorize_url(url: str) -> str:
    redirect = parse_qs(urlsplit(url).query)["redirect_to"][0]
    parts = urlsplit(redirect)
    assert parts.query == ""
    assert parts.path == "/callback"
    return parse_qs(parts.fragment)["login"][0]


def test_authorize_url_carries_state() -> None:
    _verifier, challenge = pkce_pair()
    url = authorize_url(
        supabase_url="https://proj.supabase.co",
        anon_key="publishable",
        redirect_to="https://bot.example.com/callback",
        challenge=challenge,
        state="bind-this-user",
    )
    assert "state=bind-this-user" in url
    assert "provider=discord" in url


def test_redirect_url_is_the_origin_plus_callback() -> None:
    assert redirect_url("https://bot.example.com/") == "https://bot.example.com/callback"
    with pytest.raises(ValueError):
        redirect_url("https://bot.example.com/discord")


def test_load_config_requires_token_and_public_url(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="DISCORD_BOT_TOKEN"):
        load_config({})
    with pytest.raises(ValueError, match="DISCORD_PUBLIC_URL"):
        load_config({"DISCORD_BOT_TOKEN": "token"})
    config = load_config(
        {
            "DISCORD_BOT_TOKEN": "token",
            "DISCORD_PUBLIC_URL": "https://bot.example.com",
            "AI_AGENT_DISCORD_STATE": str(tmp_path / "state.json"),
            "DISCORD_GUILD_ID": "42",
        }
    )
    assert config.oauth_port == 53683
    assert config.guild_id == 42
    assert config.state_path == tmp_path / "state.json"


def test_env_file_supplies_values_unless_the_process_has_them(tmp_path: Path) -> None:
    env_file = tmp_path / "env"
    env_file.write_text(
        "\n".join(
            [
                "# discord bot",
                "export DISCORD_BOT_TOKEN='from-file'",
                "DISCORD_PUBLIC_URL=\"https://bot.example.com\"",
                "DISCORD_OAUTH_PORT=53690",
                "",
            ]
        ),
        encoding="utf-8",
    )
    from_file = load_config({}, env_file=env_file)
    assert from_file.token == "from-file"
    assert from_file.public_url == "https://bot.example.com"
    assert from_file.oauth_port == 53690

    overridden = load_config(
        {
            "DISCORD_BOT_TOKEN": "from-process",
            "DISCORD_PUBLIC_URL": "https://other.example.com",
        },
        env_file=env_file,
    )
    assert overridden.token == "from-process"
    assert overridden.public_url == "https://other.example.com"
    assert overridden.oauth_port == 53690

    missing = tmp_path / "missing"
    with pytest.raises(ValueError, match=str(missing)):
        load_config({}, env_file=missing)


def test_default_env_file_is_dot_env() -> None:
    assert default_env_path().name == ".env"
    assert default_env_path() == Path.home() / ".config" / "ai-agent-discord" / ".env"


def test_config_path_prints_the_env_file_without_creating_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "private" / "env"
    code = config_main(["path"], environ={"AI_AGENT_DISCORD_ENV": str(target)})
    assert code == 0
    assert capsys.readouterr().out.strip() == str(target.resolve())
    assert not target.exists()
    assert not target.parent.exists()


def test_config_without_a_subcommand_lists_path_and_set(capsys: pytest.CaptureFixture[str]) -> None:
    code = config_main([])
    assert code == 0
    help_text = capsys.readouterr().out
    assert "path" in help_text
    assert "set" in help_text


def test_config_set_creates_a_private_env_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "ai-agent-discord" / "env"
    code = config_main(
        ["set", "--token", "secret-token", "--public-url", "https://bot.example.com/"],
        environ={"AI_AGENT_DISCORD_ENV": str(target)},
        interactive=False,
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "secret-token" not in captured.out
    assert str(target.resolve()) in captured.out
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    loaded = load_config({}, env_file=target)
    assert loaded.token == "secret-token"
    assert loaded.public_url == "https://bot.example.com"

    again = config_main(
        ["set", "--oauth-port", "53690", "--guild-id", "42"],
        environ={"AI_AGENT_DISCORD_ENV": str(target)},
        interactive=False,
    )
    assert again == 0
    capsys.readouterr()
    loaded = load_config({}, env_file=target)
    assert loaded.token == "secret-token"
    assert loaded.oauth_port == 53690
    assert loaded.guild_id == 42
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_config_set_leaves_an_existing_custom_directory_mode_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = tmp_path / "shared"
    parent.mkdir()
    parent.chmod(0o755)
    target = parent / "env"
    code = config_main(
        ["set", "--token", "secret-token", "--public-url", "https://bot.example.com"],
        environ={"AI_AGENT_DISCORD_ENV": str(target)},
        interactive=False,
    )
    assert code == 0
    capsys.readouterr()
    assert stat.S_IMODE(parent.stat().st_mode) == 0o755
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_config_set_rejects_a_bad_public_url_before_creating_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "new" / "env"
    code = config_main(
        ["set", "--public-url", "https://bot.example.com/discord"],
        environ={"AI_AGENT_DISCORD_ENV": str(target)},
        interactive=False,
    )
    assert code == 2
    assert not target.exists()
    assert not target.parent.exists()
    assert "origin" in capsys.readouterr().err


def test_discord_command_routes_config_and_rejects_unknown_commands(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert discord_main(["config", "path"]) == 0
    assert capsys.readouterr().out.strip() == str(env_path().expanduser().resolve())
    assert discord_main(["nope"]) == 2


def test_each_discord_user_keeps_their_own_deployment_and_session(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.save_deployment(ALICE, _deployment(ORIGIN, "alice-chat"))
    store.save_deployment(BOB, _deployment(OTHER, "bob-chat"))
    store.save_session(
        ALICE,
        ORIGIN,
        StoredSession("alice-access", "alice-refresh", time.time() + 3600),
    )
    assert store.active_deployment(ALICE).server_url == ORIGIN
    assert store.active_deployment(ALICE).conversation_id == "alice-chat"
    assert store.active_deployment(BOB).conversation_id == "bob-chat"
    assert store.session_for(BOB, ORIGIN) is None
    assert store.session_for(ALICE, ORIGIN).access_token == "alice-access"
    mode = (tmp_path / "state.json").stat().st_mode & 0o777
    assert mode == stat.S_IRUSR | stat.S_IWUSR


def test_use_and_remove_deployment_round_trip(tmp_path: Path) -> None:
    store = _store(tmp_path)
    seen: list[str] = []

    def fetch(url: str, client=None):
        seen.append(url)
        if url == OTHER:
            raise httpx.ConnectError("connection refused")
        return _Config(url)

    reply = use_deployment(store, ALICE, "https://agent.example.com/", fetch=fetch)
    assert reply.deployment == ORIGIN
    assert "Not signed in" in reply.text
    assert seen == [ORIGIN]
    store.save_session(
        ALICE,
        ORIGIN,
        StoredSession("access", "refresh", time.time() + 3600),
    )
    store.set_conversation(ALICE, ORIGIN, "from-phone")
    again = use_deployment(store, ALICE, ORIGIN, fetch=fetch)
    assert "Not signed in" not in again.text
    assert store.active_deployment(ALICE).conversation_id == "from-phone"

    with pytest.raises(ChatProblem, match="unreachable") as caught:
        use_deployment(store, ALICE, OTHER, fetch=fetch)
    assert caught.value.deployment == OTHER
    assert store.active_deployment(ALICE).server_url == ORIGIN

    use_deployment(store, ALICE, "https://second.example.com", fetch=fetch)
    removed = forget_deployment(store, ALICE, "https://second.example.com")
    assert removed.deployment == ORIGIN
    assert store.find(ALICE, "https://second.example.com") is None
    assert store.session_for(ALICE, ORIGIN) is not None


def test_supabase_change_drops_the_saved_sign_in(tmp_path: Path) -> None:
    store = _store(tmp_path)
    use_deployment(store, ALICE, ORIGIN, fetch=lambda url, client=None: _Config(url))
    store.save_session(ALICE, ORIGIN, StoredSession("access", "refresh", time.time() + 60))
    store.set_conversation(ALICE, ORIGIN, "chat-1")

    def fetch(url: str, client=None):
        return _Config(url, supabase="https://other.supabase.co", key="new-key")

    use_deployment(store, ALICE, ORIGIN, fetch=fetch)
    assert store.session_for(ALICE, ORIGIN) is None
    assert store.active_deployment(ALICE).conversation_id is None


def test_login_saves_only_the_matching_discord_account(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.save_deployment(ALICE, _deployment())
    sessions: list[StoredSession] = []

    def exchange(*, supabase_url, anon_key, code, verifier, client=None):
        discord_id = "1001" if code == "alice-code" else "9999"
        return StoredSession(_jwt(discord_id), "refresh", time.time() + 3600)

    broker = LoginBroker(
        store,
        redirect_url="https://bot.example.com/callback",
        exchange=exchange,
    )
    url = broker.begin(ALICE, _deployment())
    state = _login_from_authorize_url(url)
    mismatch = broker.complete({"code": ["bob-code"], "login": [state]})
    assert "does not match" in mismatch
    assert store.session_for(ALICE, ORIGIN) is None

    url = broker.begin(ALICE, _deployment())
    state = _login_from_authorize_url(url)
    matched = broker.complete({"code": ["alice-code"], "login": [state]})
    assert "Signed in" in matched
    saved = store.session_for(ALICE, ORIGIN)
    assert saved is not None
    sessions.append(saved)
    assert discord_user_id_from_token(saved.access_token) == "1001"


def test_oauth_callback_http(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.save_deployment(ALICE, _deployment())

    def exchange(*, supabase_url, anon_key, code, verifier, client=None):
        return StoredSession(_jwt(str(ALICE)), "refresh", time.time() + 3600)

    broker = LoginBroker(store, redirect_url="http://127.0.0.1/callback", exchange=exchange)
    url = broker.begin(ALICE, _deployment())
    state = _login_from_authorize_url(url)
    server = OAuthServer(broker, "127.0.0.1", 0)
    server.start()
    try:
        held = httpx.get(
            f"http://127.0.0.1:{server.port}/callback",
            params={"code": "ok"},
        )
        assert held.status_code == 200
        assert "text/html" in held.headers["content-type"]
        assert "location.hash" in held.text
        assert store.session_for(ALICE, ORIGIN) is None
        response = httpx.get(
            f"http://127.0.0.1:{server.port}/callback",
            params={"code": "ok", "login": state},
        )
    finally:
        server.close()
    assert response.status_code == 200
    assert "Signed in" in response.text
    assert store.session_for(ALICE, ORIGIN) is not None


def test_message_addressing_ignores_channel_chatter() -> None:
    assert (
        message_for_bot(
            is_dm=False,
            mentions_bot=False,
            replies_to_bot=False,
            content="hello team",
            bot_id=50,
            has_images=False,
        )
        is None
    )
    assert (
        message_for_bot(
            is_dm=False,
            mentions_bot=True,
            replies_to_bot=False,
            content="<@50> what is listening on port 80?",
            bot_id=50,
            has_images=False,
        )
        == "what is listening on port 80?"
    )
    assert (
        message_for_bot(
            is_dm=True,
            mentions_bot=False,
            replies_to_bot=False,
            content="hello",
            bot_id=50,
            has_images=False,
        )
        == "hello"
    )
    assert (
        message_for_bot(
            is_dm=False,
            mentions_bot=True,
            replies_to_bot=False,
            content="<@!50>",
            bot_id=50,
            has_images=True,
        )
        == ""
    )


def test_resume_uses_the_newest_chat_when_none_is_saved(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.save_deployment(ALICE, _deployment())

    class Client:
        def get_conversation(self, conversation_id):
            if conversation_id == "gone":
                raise AgentApiError(404, "Conversation not found.")
            return {"id": conversation_id, "title": "Kept"}

        def list_conversations(self):
            return [{"id": "from-phone", "title": "Phone chat"}]

        def create_conversation(self, title="", workflow=None, parameters=None):
            return {"id": "created", "title": title}

    conversation_id, notice = bind_conversation(Client(), store, ALICE, _deployment())
    assert conversation_id == "from-phone"
    assert notice == "Resuming Phone chat."
    assert store.active_deployment(ALICE).conversation_id == "from-phone"

    conversation_id, notice = bind_conversation(
        Client(),
        store,
        ALICE,
        _deployment(conversation_id="gone"),
    )
    assert conversation_id == "from-phone"
    assert "Resuming" in notice


def test_list_chats_returns_rows_for_the_signed_in_user(tmp_path: Path, monkeypatch) -> None:
    store = _store(tmp_path)
    store.save_deployment(ALICE, _deployment(conversation_id="from-phone"))
    store.save_session(ALICE, ORIGIN, StoredSession("access", "refresh", time.time() + 3600))

    class Client:
        def __init__(self, base_url, access_token):
            assert access_token == "access"
            assert base_url == ORIGIN

        def list_conversations(self):
            return [{"id": "from-phone", "title": "Phone chat", "workflow": {}}]

        def close(self):
            return None

    monkeypatch.setattr("ai_agent_discord.chat.AgentApiClient", Client)
    reply = list_chats(store, ALICE)
    assert reply.deployment == ORIGIN
    assert reply.conversations[0]["id"] == "from-phone"
    assert "Phone chat" in reply.text
    assert "*" in reply.text


def test_continue_chat_switches_the_saved_id(tmp_path: Path, monkeypatch) -> None:
    store = _store(tmp_path)
    store.save_deployment(ALICE, _deployment(conversation_id="current"))
    store.save_session(ALICE, ORIGIN, StoredSession("access", "refresh", time.time() + 3600))

    class Client:
        def __init__(self, base_url, access_token):
            pass

        def get_conversation(self, conversation_id):
            assert conversation_id == "older"
            return {"id": "older", "title": "Older chat"}

        def close(self):
            return None

    monkeypatch.setattr("ai_agent_discord.chat.AgentApiClient", Client)
    reply = continue_chat(store, ALICE, "older")
    assert reply.text == "Continuing Older chat."
    assert store.active_deployment(ALICE).conversation_id == "older"


def test_workflow_requires_parameters_and_parses_pairs(tmp_path: Path, monkeypatch) -> None:
    assert parse_workflow_argument("fetch url=https://example.com extra") == (
        "fetch",
        {"url": "https://example.com"},
    )
    store = _store(tmp_path)
    store.save_deployment(ALICE, _deployment())
    store.save_session(ALICE, ORIGIN, StoredSession("access", "refresh", time.time() + 3600))
    catalog = [
        {
            "name": "fetch",
            "description": "Fetch pages",
            "parameters": [{"name": "url", "required": True, "description": "Page"}],
        }
    ]

    class Client:
        def __init__(self, base_url, access_token):
            pass

        def list_workflows(self):
            return catalog

        def create_conversation(self, title="", workflow=None, parameters=None):
            assert workflow == "fetch"
            assert parameters == {"url": "https://example.com"}
            return {
                "id": "wf1",
                "title": title,
                "workflow": {"name": "fetch", "status": "is_ready"},
            }

        def close(self):
            return None

    monkeypatch.setattr("ai_agent_discord.chat.AgentApiClient", Client)
    missing = workflow_command(store, ALICE, "fetch")
    assert "url" in missing.text
    started = workflow_command(store, ALICE, "fetch url=https://example.com")
    assert "Started workflow fetch" in started.text
    assert store.active_deployment(ALICE).conversation_id == "wf1"
    assert workflow_gate({"workflow": {"status": "is_building"}})
    assert workflow_gate({"workflow": {"status": "is_ready"}}) is None


def test_turn_text_keeps_tokens_notices_and_errors() -> None:
    text = TurnText()
    assert text.feed({"type": "token", "text": "Hel"}) is None
    assert text.feed({"type": "token", "text": "lo"}) is None
    assert text.feed({"type": "notice", "text": "running uname"}) is None
    assert text.finish() == "Hello\n· running uname"
    failed = TurnText()
    assert failed.feed({"type": "error", "message": "Turn failed."}) == "Turn failed."


def test_wait_copy_and_unreachable_name_the_situation() -> None:
    assert "1 person is ahead" in explain_wait(1)
    assert "2 people are ahead" in explain_wait(2)
    text = explain_unreachable("https://agent.example.com", ConnectionError("timed out"))
    assert "https://agent.example.com" in text
    assert "unreachable" in text
    long = "word " * 2000
    assert "".join(pages(long, limit=1000)).strip() == long.strip()
    assert decisions_for([{}, {}], {2}) == [
        {"id": 1, "decision": "reject"},
        {"id": 2, "decision": "accept"},
    ]


@pytest.mark.asyncio
async def test_queue_is_per_deployment_and_pings_the_waiter() -> None:
    queue = DeploymentQueue()
    first = await queue.join(ORIGIN)
    second = await queue.join(ORIGIN)
    other = await queue.join(OTHER)
    assert first.ahead == 0
    assert second.ahead == 1
    assert other.ahead == 0
    await first.wait()
    await other.wait()
    waiting = asyncio.create_task(second.wait())
    await asyncio.sleep(0.05)
    assert not waiting.done()
    await first.close()
    await asyncio.wait_for(waiting, timeout=1)
    await second.close()
    await other.close()

    abandoned = await queue.join(ORIGIN)
    assert abandoned.ahead == 0
    await abandoned.close()
    nxt = await queue.join(ORIGIN)
    assert nxt.ahead == 0
    await nxt.close()
