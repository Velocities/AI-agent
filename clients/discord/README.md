# AI Agent — Discord bot

A Discord bot that chats with any deployment of this project over the same HTTP API as `ai-agent-chat`. Install `discord.py` with the extra:

```bash
pip install 'ai-agent[discord]'
```

The bot token is the gateway login. Each person still signs in with their own Discord account through the deployment's Supabase project, so `/list` shows the chats they already have on the Android app or the terminal.

Two programs are involved. `ai-agent` is the API (loopback port `8000`). `ai-agent-discord` is this bot. Its browser sign-in page is a different process, on port `53683`, path `/callback`. A public hostname that already points at the API does not reach that page until you add a separate route for `/callback`.

## Discord application

The [Discord developer portal](https://discord.com/developers/applications) has the bot and the invite link on different pages. Open your application, then use the left sidebar.

**Bot** is the process token and the intent. **Token** on that page is `DISCORD_BOT_TOKEN`. The OAuth2 client secret is a different value: Supabase's Discord provider uses it, and this bot does not. **Privileged Gateway Intents** on the same Bot page has **Message Content Intent**. Turn that on. The bot reads a message only when it is mentioned, when someone replies to it, or in a direct message. Other channel chatter is ignored.

**OAuth2 → URL Generator** is the invite link. Scopes: `bot` and `applications.commands`. Bot permissions: View Channels, Send Messages, Embed Links, Read Message History. Administrator is unnecessary. Open the generated URL, pick the server, and authorize. The server starts with no deployments and no sign-ins.

The same Discord application can already be the Supabase login provider for the Android app. That setup (client id, secret, and Supabase's own callback) is in [`clients/android/README.md`](../android/README.md). This bot adds a second redirect, below, for its own sign-in page.

## Sign-in redirect

`/login` sends the browser to Supabase, then back to `{DISCORD_PUBLIC_URL}/callback`. Supabase only accepts that return address when it is on the project's redirect allow list.

In the Supabase dashboard, open the project and go to **Authentication → URL Configuration**. The field is **Redirect URLs**. Add the callback with no query string, for example `https://agent.example.com/callback`. Save. That page is also linked from the project as `https://supabase.com/dashboard/project/<project-ref>/auth/url-configuration`. **Authentication → Providers → Discord** is the client id and secret, not this list.

**Site URL** on the same URL Configuration page is where Supabase sends the browser when the redirect is missing or does not match. A new project often still has `http://localhost:3000` there. After a real login the address bar should stay on your public hostname. A jump to `localhost:3000` means this page rejected the redirect.

One entry covers every Discord user of that deployment. Add the same kind of entry on each deployment people will log into. The terminal client uses `http://127.0.0.1:53682/callback`, and the Android app uses `aiagent://login-callback`. Those are separate lines in the same Redirect URLs list.

## Public `/callback` route

`DISCORD_PUBLIC_URL` is only the origin, such as `https://agent.example.com`. The bot listens on `DISCORD_OAUTH_HOST` (default `0.0.0.0`) and `DISCORD_OAUTH_PORT` (default `53683`). Something in front has to forward `https://<that-origin>/callback` to `http://127.0.0.1:53683`.

For a Cloudflare tunnel created in the dashboard (a service that runs `cloudflared tunnel run --token`), the live routes are on the tunnel, not in [`deploy/cloudflared/config.yml.example`](../../deploy/cloudflared/config.yml.example). That file is what a tunnel you start yourself with `cloudflared tunnel --config … run` reads, and it already lists this route first. In the dashboard, open the tunnel and look for its public hostnames. The control is labeled **Public Hostname**, **Published application**, or **Add route**, depending on the page. Install and checks: [`deploy/cloudflared/README.md`](../../deploy/cloudflared/README.md).

Add a route for the same hostname as the API, path `^/callback$`, service `http://127.0.0.1:53683`. The path is a regular expression. `^/callback$` matches only that path. Leave the existing hostname route, the one with no path, pointed at the API (`http://127.0.0.1:8000`). Ingress is first match. The `/callback` route has to sit above the no-path route for that hostname, or `/callback` is sent to the API.

You can tell which process answered:

| What the browser shows | What happened |
|---|---|
| JSON `{"detail":"Not Found"}` | The API received `/callback`. The path route is missing, or it is listed under the no-path route. |
| Plain text from the bot | `/callback` reached `ai-agent-discord`. |
| `localhost` in the address bar | Supabase rejected the redirect and used **Site URL**. |

The bot process has to be running before you open the login link. A stopped bot is a connection error from the tunnel, not either of the pages above.

```bash
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:53683/callback
curl -sS https://agent.example.com/callback
```

The first command prints `200` when the bot is listening. The second is the bot's HTML page. JSON `{"detail":"Not Found"}` means the API received `/callback`.

## Run

`ai-agent-discord config` writes `~/.config/ai-agent-discord/.env`. That file is separate from the agent `.env` in the checkout. The command creates the directory (mode `700`) and the file (mode `600`). The bot reads the file on startup. A value already set in the shell wins over the file.

```bash
ai-agent-discord config set --token '...' --public-url https://bot.example.com
ai-agent-discord config path
ai-agent-discord
```

`--token` is the **Bot** page token. `--public-url` is the origin only. `config path` prints the full path of the env file. `config set` with no flags prompts for the token and the public URL. `ai-agent-discord config` with no subcommand lists the subcommands.

A bot that is already running keeps the settings it loaded at startup. After `config set`, stop it and start `ai-agent-discord` again. Deployments and Discord sign-ins are stored in `~/.config/ai-agent-discord/state.json`, so a later start does not need `/server use` or `/login` again. The process itself does not start on boot.

Optional keys in that same file:

| Variable | Role |
|---|---|
| `AI_AGENT_DISCORD_ENV` | Path to this file, when set in the process environment. Default `~/.config/ai-agent-discord/.env`. |
| `AI_AGENT_DISCORD_STATE` | JSON file for deployments and sign-ins. Default `~/.config/ai-agent-discord/state.json`. Mode `600`. |
| `DISCORD_GUILD_ID` | Publish slash commands to this server immediately. Leave unset to publish them globally, which can take about an hour and is what you want when the bot is in more than one server. |
| `DISCORD_OAUTH_HOST` | Bind address for `/callback`. |
| `DISCORD_OAUTH_PORT` | Bind port for `/callback`. |

## Commands

Slash commands manage the session. They do not send a chat message. A chat turn is an ordinary message that mentions the bot, a reply to one of the bot's messages, or a direct message to the bot. In a server channel that looks like `@AI Agent what is 2 + 2`. Images attached to that message are uploaded with it. PNG, JPEG, and WebP only.

On a new server, `/server use` the deployment URL, then `/login`, then send a message as above. `/login` posts a link only you can see. A finished sign-in stays on your public hostname and tells you to return to Discord.

| Command | What it does |
|---|---|
| `/server use URL` | Add a deployment or switch to it. The bot fetches `/api/client-config`. |
| `/server list` | List saved deployments. `*` is the active one. |
| `/server remove URL` | Forget a deployment and its sign-in. |
| `/login` | Discord sign-in for the active deployment. The link is only visible to you. |
| `/logout` | Forget the active deployment's sign-in. |
| `/new` | Start a new chat. |
| `/list` | List your chats. The menu continues one, including chats started on another client. |
| `/workflow` | List workflows. `/workflow name key=value` starts one. |
| `/model-info` | Model id, engine, and whether it accepts images and tools. |

Every reply names the active deployment in the embed author line. If the deployment does not answer, the reply says it is unreachable.

When someone else is already in a turn on that same deployment, the bot replies immediately, mentions you, and says how many people are ahead. You are mentioned again on the reply. People using a different deployment are not in that line. The line is inside this bot process; a phone client talking to the same deployment is not counted.

Approvals are buttons on the message. Approve, reject, or allow the same risk for the rest of the server session. When several commands are listed, choose some and press Confirm. If nobody answers, the commands are rejected so the line can move.
