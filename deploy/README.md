# Server setup checklist

Use this after [Path G](../README.md#path-g-ubuntu-production-systemd) when the machine should match a working deployment: the API on loopback, Supabase sign-in, a Cloudflare hostname, and a GPU that survives reboot. Each step has a command. Continue when that command looks like the sample.

Details live in the linked docs. This page is the order and the checks.

## 1. API

Install and enable the service with [`deploy/systemd/README.md`](systemd/README.md).

```bash
systemctl is-active ai-agent
curl -sS http://127.0.0.1:8000/health
```

`is-active` prints `active`. The curl prints `{"status":"ok"}`. Use your `API_BIND_PORT` if it is not `8000`.

If `systemctl status ai-agent` says `start-limit-hit`, the unit was restarted too many times (often by unattended upgrades) and systemd stopped trying. Fix the journal error, then:

```bash
sudo systemctl reset-failed ai-agent
sudo systemctl start ai-agent
curl -sS http://127.0.0.1:8000/health
```

## 2. Supabase

Create the project and the Discord provider as in [`clients/android/README.md`](../clients/android/README.md). Run [`supabase/migrations/0001_profiles.sql`](../supabase/migrations/0001_profiles.sql) once, in the Supabase SQL editor. On the server `.env`, set `SUPABASE_URL` and `SUPABASE_ANON_KEY` to the project URL and the **publishable** key. Leave the service-role key out.

In **Authentication → URL Configuration → Redirect URLs**, add these three lines:

| Client | Redirect URL |
|--------|----------------|
| Android app | `aiagent://login-callback` |
| Terminal client | `http://127.0.0.1:53682/callback` |
| Discord bot | `https://agent.example.com/callback` |

The Discord line uses your public hostname, with no query string. **Site URL** on that page should be the same public origin. A new project often still has `http://localhost:3000` there, and a finished login then jumps to that address.

Restart the API after changing `.env` (`sudo systemctl restart ai-agent`), then:

```bash
curl -sS http://127.0.0.1:8000/api/client-config
```

A working server returns JSON with `supabase_url` and `supabase_publishable_key`. HTTP 503 with `Supabase is not configured on this server` means one of those env values is empty. Chat clients download this document themselves. They do not read the server `.env`.

## 3. Cloudflare Tunnel

Follow [`deploy/cloudflared/README.md`](cloudflared/README.md). The public hostname needs the API route, and the Discord `/callback` route above it when you run the bot.

```bash
systemctl is-active cloudflared
curl -sS http://127.0.0.1:8000/health
curl -sS https://agent.example.com/health
```

Both curls print `{"status":"ok"}`. If only the loopback one does, the tunnel or its ingress rule is wrong. `journalctl -u cloudflared -b --no-pager` shows which local address received the request.

## 4. Discord bot

Optional. Setup is [`clients/discord/README.md`](../clients/discord/README.md). The bot is a second process. It does not start with `ai-agent.service`.

```bash
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:53683/callback
curl -sS https://agent.example.com/callback
```

`200` on the first command means the bot is listening. The public body is the bot's sign-in page (HTML that says it is finishing sign-in). JSON `{"detail":"Not Found"}` means Cloudflare sent `/callback` to the API. Connection refused on `53683` means `ai-agent-discord` is not running.

## 5. GPU

Skip this on a machine with no NVIDIA GPU. Path G's Ollama install from [ollama.com](https://ollama.com/) is the usual engine. Two host settings keep that GPU usable across reboots and package updates.

### Driver packages and unattended upgrades

An automatic NVIDIA update replaces the libraries on disk immediately. The kernel module that is already loaded stays at the old version until reboot. `nvidia-smi`, MQTT, and Ollama then fail with `Driver/library version mismatch`, and the model runs on CPU. Keep those packages out of unattended upgrades. Other security updates still install. When you want a newer driver, install it yourself and reboot.

```bash
sudo tee /etc/apt/apt.conf.d/52nvidia-unattended-blacklist >/dev/null <<'EOF'
// NVIDIA userspace is replaced as soon as apt installs it, but the kernel
// module stays loaded until reboot. NVML then reports a version mismatch.
// Install driver updates manually, then reboot.
Unattended-Upgrade::Package-Blacklist {
    "nvidia-";
    "libnvidia-";
    "xserver-xorg-video-nvidia-";
};
EOF
```

Check the running module against the library, then confirm the blacklist file is in place:

```bash
nvidia-smi
cat /sys/module/nvidia/version
grep -E 'nvidia-|libnvidia-' /etc/apt/apt.conf.d/52nvidia-unattended-blacklist
```

`nvidia-smi` prints a driver version. `/sys/module/nvidia/version` prints that same version. A mismatch means the new libraries are installed and the machine still needs a reboot. The `grep` prints the three blacklist patterns.

### Ollama snap and boot order

The snap only receives `libcuda` when `/sys/module/nvidia/version` already exists at start. If the snap and the driver start together, Ollama logs a CPU device and later chats stay on CPU, while MQTT (which uses the host library) still shows the card. Make the snap wait for the NVIDIA service:

```bash
sudo mkdir -p /etc/systemd/system/snap.ollama.listener.service.d
sudo tee /etc/systemd/system/snap.ollama.listener.service.d/after-nvidia.conf >/dev/null <<'EOF'
[Unit]
After=nvidia-persistenced.service
Wants=nvidia-persistenced.service
EOF
sudo systemctl daemon-reload
sudo snap restart ollama
```

An upstream `ollama.service` from ollama.com has the same race. Use that unit name in the drop-in path instead of `snap.ollama.listener.service.d` when the engine is not the snap.

Confirm the ordering, then load a model and read where it ran. The `journalctl` unit name is `snap.ollama.listener.service` for the snap and `ollama.service` otherwise.

```bash
systemctl show snap.ollama.listener.service -p After -p Wants
journalctl -u snap.ollama.listener.service -b --no-pager | grep "inference compute"
ollama ps
curl -sS http://127.0.0.1:11434/api/ps
```

`After` and `Wants` include `nvidia-persistenced.service`. The journal line for the GPU says `library=CUDA` and the card name. A line that says `library=cpu` and nothing else means discovery missed the driver; restart the snap after `nvidia-smi` succeeds. `ollama ps` is empty until something loads a model. After a chat or a warmup it shows `GPU`, and `/api/ps` reports a `size_vram` greater than 0. `size_vram` of 0 means the weights are in system RAM.
