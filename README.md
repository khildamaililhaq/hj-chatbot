# nanobot Railway Template

One-click deploy [nanobot](https://github.com/HKUDS/nanobot) (pinned to **0.4.0**) on [Railway](https://railway.app) with a web-based config UI and status dashboard.

[![Deploy on Railway](https://railway.com/button.svg)](https://railway.com/template/nanobot)

## What you get

- **Web Config UI** — configure providers, channels, tools, and agent defaults from your browser
- **Status Dashboard** — monitor gateway state, uptime, provider/channel status, and live logs
- **Workspace Editor** — edit `SOUL.md`, `AGENTS.md`, `USER.md`, `TOOLS.md`, and `HEARTBEAT.md` from the browser
- **Gateway Management** — start, stop, and restart the nanobot gateway from the UI
- **nanobot WebUI access** — optionally expose nanobot's own browser workbench (chat, skills, automations) with token login
- **Basic Auth** — password-protected admin panel
- **Persistent Storage** — config and data survive container restarts via Railway volume

## Quick Start

### Deploy to Railway

1. Click the "Deploy on Railway" button above
2. Set the `ADMIN_PASSWORD` environment variable (or a random one will be generated and printed to logs)
3. Attach a volume mounted at `/data`
4. Open your app URL — you'll be prompted for credentials (default username: `admin`)
5. Configure at least one provider API key, choose the matching provider under **Agent Defaults**, and hit Save
6. Once setup is complete, remove the public endpoint from your Railway service if you only need the admin panel for initial configuration. nanobot keeps operating through its configured channels (Telegram, WhatsApp, etc.). If you want the nanobot WebUI instead, see [nanobot WebUI](#nanobot-webui-browser-workbench).

### Run Locally with Docker

```bash
docker build -t nanobot .
docker run --rm -it -p 8080:8080 -e PORT=8080 -e ADMIN_PASSWORD=changeme -v nanobot-data:/data nanobot
```

Open `http://localhost:8080` and log in with `admin` / `changeme`.

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `PORT` | `8080` | Web server port |
| `ADMIN_USERNAME` | `admin` | Basic auth username |
| `ADMIN_PASSWORD` | *(generated)* | Basic auth password. If unset, a random password is generated and printed to stdout |

Nanobot config can also be set via environment variables with the `NANOBOT_` prefix (e.g. `NANOBOT_PROVIDERS__ANTHROPIC__API_KEY`), but the web UI is the recommended way to manage configuration.

## Architecture

```
Railway Container
├── Python Web Server (Starlette + uvicorn)
│   ├── / — Config editor + status dashboard
│   ├── /health — Health check (no auth)
│   └── /api/* — Config, status, logs, gateway control
└── nanobot gateway — managed as async subprocess
```

The web server runs on `$PORT` and manages the nanobot gateway as a child process. Gateway stdout/stderr is captured into a ring buffer and viewable in the dashboard.

The gateway also serves nanobot's own WebUI on `channels.websocket.port` (default `8765`), bound to `127.0.0.1` unless you change it.

## nanobot WebUI (browser workbench)

This admin panel and nanobot's WebUI are two different things:

| | Admin panel | nanobot WebUI |
|---|---|---|
| Port | `$PORT` (default `8080`) | `8765` |
| Purpose | Edit `config.json`, start/stop the gateway, read logs | Chat with the agent, manage skills, MCP apps, automations, workspace files |
| Auth | HTTP Basic (`ADMIN_USERNAME` / `ADMIN_PASSWORD`) | `tokenIssueSecret` login form |

nanobot ships the WebSocket/WebUI channel enabled by default, but it listens on `127.0.0.1` inside the container, so it is not reachable from outside. To open it:

1. In the admin panel, scroll to **Channels → WebUI (WebSocket)**.
2. Set **Host** to `0.0.0.0` and keep **Port** at `8765`.
3. Click **Generate** next to **Login Token / Password** and keep **Require a token** checked. A non-local host is rejected without a token, matching nanobot's own startup check.
4. Save and restart the gateway. The logs should show `WebSocket server listening on ws://0.0.0.0:8765/`.
5. In Railway, add a public domain or TCP proxy for port `8765`, then open the URL and enter the token you generated.

If a reverse proxy rewrites the public host, also set **Public WebSocket URL** (for example `wss://nanobot.example.com/`). Its path must match the WebSocket path, which defaults to `/`.

Treat the WebUI URL plus token as an admin credential: the WebUI can run shell commands and edit files in the workspace. Expose port `8765` only when you need it, and use a long random token.

## Agent files (AGENTS.md, SOUL.md, USER.md)

These are plain Markdown files in the nanobot workspace on the `/data` volume:

```
/data/.nanobot/workspace/
├── AGENTS.md      # project instructions injected into every turn
├── SOUL.md        # persona and behaviour
├── USER.md        # facts about you
├── HEARTBEAT.md   # optional background check prompt
├── memory/        # long-term memory and history
├── skills/        # custom skills
├── cron/          # scheduled jobs
└── plugins/       # agent plugin packages
```

Edit them from the **Workspace** tab in the admin panel, with `railway run` / `railway shell` (`vi /data/.nanobot/workspace/SOUL.md`), a volume mount, or the nanobot WebUI file preview. `SOUL.md` and `USER.md` always come from this workspace; a project selected inside the WebUI only supplies its own `AGENTS.md`.

The admin editor is limited to `SOUL.md`, `AGENTS.md`, `USER.md`, `TOOLS.md`, and `HEARTBEAT.md`, so it can never write outside the workspace. Writes are atomic (temp file + rename), capped at 512 KiB, and apply to the next turn — the gateway does not need a restart.

## API Endpoints

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/` | Yes | Web UI |
| `GET` | `/health` | No | Health check |
| `GET` | `/api/config` | Yes | Get config (secrets masked) |
| `PUT` | `/api/config` | Yes | Save config |
| `GET` | `/api/status` | Yes | Gateway, provider, channel status |
| `GET` | `/api/logs` | Yes | Recent gateway log lines |
| `GET` | `/api/workspace` | Yes | List workspace Markdown files |
| `GET` | `/api/workspace/{name}` | Yes | Read one workspace file |
| `PUT` | `/api/workspace/{name}` | Yes | Write one workspace file |
| `POST` | `/api/gateway/start` | Yes | Start gateway |
| `POST` | `/api/gateway/stop` | Yes | Stop gateway |
| `POST` | `/api/gateway/restart` | Yes | Restart gateway |

## Supported Providers

Anthropic, OpenAI, OpenRouter, DeepSeek, Groq, Gemini, Zhipu, vLLM

## Supported Channels

- **Telegram** — configure the bot token and allowed users in the web UI
- **Feishu/Lark** — configure the app ID, app secret, and optional encryption/verification keys
- **WhatsApp** — configure the allow-list and group policy in the web UI, then pair the device once with `nanobot channels login whatsapp` (QR scan). WhatsApp is no longer a bridge process in nanobot 0.4.x.
- **WebUI (WebSocket)** — nanobot's browser workbench and the WebSocket API, on port `8765`. Disabled from the outside by default; see [nanobot WebUI](#nanobot-webui-browser-workbench).

## Upgrading from older templates

This template installs `nanobot-ai==0.4.0` and pins `mcp<2.0.0`. Older deployments could fail with:

```
cannot import name 'CacheableResult' from 'mcp.types'
```

That came from the old litellm-based provider stack being resolved against mcp 2.x. nanobot 0.4.x uses the OpenAI SDK directly and requires mcp 1.x, so a rebuild resolves the conflict. Rebuild the Railway service after pulling this change.

Your existing `/data/.nanobot/config.json` is preserved. After the rebuild, open the admin panel once and save the configuration to write it in the 0.4 schema. If you use OpenRouter, select **OpenRouter** under **Agent Defaults** so provider detection is explicit.
