# Cloudflare Tunnel

The API listens on loopback. The tunnel is the HTTPS address the CLI, the Android app, and the Discord bot's browser sign-in use. Point the tunnel at the API (`http://127.0.0.1:8000`, or your `API_BIND_PORT`). Do not point it at the LLM facade or at Ollama.

Two ways to run it are below. The ingress rules are the same either way. Full server order: [`deploy/README.md`](../README.md).

## Routes

Ingress is first match. `path` is a Go regular expression. `^/callback$` matches only `/callback`.

| Order | Hostname | Path | Service |
|-------|----------|------|---------|
| 1 | your public hostname | `^/callback$` | `http://127.0.0.1:53683` (Discord bot sign-in) |
| 2 | your public hostname | none | `http://127.0.0.1:8000` (API) |
| 3 | none | none | `http_status:404` |

Rule 1 is what [`clients/discord/README.md`](../../clients/discord/README.md) needs. Leave it out only when you are not running the Discord bot. If it sits under rule 2, `/callback` is sent to the API and the browser shows `{"detail":"Not Found"}`.

## Dashboard tunnel (token)

This is a service that runs `cloudflared tunnel run --token`. The live routes are the tunnel's public hostnames in the Cloudflare dashboard, not [`config.yml.example`](config.yml.example). The control is labeled **Public Hostname**, **Published application**, or **Add route**.

On the server, install `cloudflared` from [Cloudflare's download page](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/), then install the service with the token from the dashboard:

```bash
sudo cloudflared service install <token>
sudo systemctl enable --now cloudflared
```

That writes `/etc/cloudflared/token` and a unit matching [`cloudflared.service.example`](cloudflared.service.example). The token stays on the server. Do not commit it.

## Config-file tunnel

Use this when you create the tunnel yourself with `cloudflared tunnel create`.

```bash
cloudflared tunnel login
cloudflared tunnel create ai-agent
cloudflared tunnel route dns ai-agent agent.example.com
```

Copy [`config.yml.example`](config.yml.example) to `config.yml`. Fill in the tunnel id, the credentials file path, and your hostname. If you changed `API_BIND_PORT`, change the origin port on rule 2. `config.yml` is gitignored.

```bash
cloudflared tunnel --config deploy/cloudflared/config.yml run
```

Leave that process running. To start it at boot, use the same unit as [`cloudflared.service.example`](cloudflared.service.example) with this `ExecStart` instead of the token command:

```text
ExecStart=/usr/bin/cloudflared --no-autoupdate tunnel --config /absolute/path/deploy/cloudflared/config.yml run
```

## Checks

Run these on the server. Replace the hostname and the port if yours differ. The loopback check does not involve Cloudflare. The public check does.

```bash
systemctl is-active ai-agent cloudflared
curl -sS http://127.0.0.1:8000/health
curl -sS https://agent.example.com/health
```

`is-active` prints `active` twice. Both curls return the same body: `{"status":"ok"}`. A Cloudflare page on the public URL means the tunnel is up and the origin it selected is not. `journalctl -u cloudflared -b --no-pager` names the origin and the ingress rule.

Discord sign-in, after `ai-agent-discord` is running:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:53683/callback
curl -sS https://agent.example.com/callback
```

The first command prints `200`. The second is HTML that says it is finishing sign-in. JSON `{"detail":"Not Found"}` means rule 1 is missing or listed under rule 2. `connection refused` on port `53683` means the bot is not running.
