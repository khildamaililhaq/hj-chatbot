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
| `SEED_WORKSPACE` | `true` | Seed the Jasmine CS files into the workspace when they do not exist yet |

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
├── TOOLS.md       # tool/API reference (read on demand, not injected)
├── HEARTBEAT.md   # optional background check prompt
├── tools/         # helper scripts and credentials (erp.py, erp.env)
├── memory/        # long-term memory and history
├── skills/        # custom skills
├── cron/          # scheduled jobs
└── plugins/       # agent plugin packages
```

Edit them from the **Workspace** tab in the admin panel, with `railway run` / `railway shell` (`vi /data/.nanobot/workspace/SOUL.md`), a volume mount, or the nanobot WebUI file preview. `SOUL.md` and `USER.md` always come from this workspace; a project selected inside the WebUI only supplies its own `AGENTS.md`.

The admin editor is limited to `SOUL.md`, `AGENTS.md`, `USER.md`, `TOOLS.md`, `HEARTBEAT.md`, and `tools/erp.env`, so it can never write outside the workspace. Writes are atomic (temp file + rename), capped at 512 KiB, and apply to the next turn — the gateway does not need a restart.

`TOOLS.md` is **not** injected into the prompt automatically (nanobot only injects `AGENTS.md`, `SOUL.md`, and `USER.md`). `AGENTS.md` tells the agent to read it before touching the ERP, which keeps the per-turn prompt small.

## Jasmine CS (seeded on first boot)

`start.sh` seeds `seed/workspace/` into the volume when the target file does not exist yet, so a fresh deploy already has a working CS agent named **Jasmine**:

| File | Role |
|------|------|
| `SOUL.md` | Jasmine's voice: warm, brief, honest, no invented promises |
| `AGENTS.md` | Playbooks: prospect → educate → persuade → register → order → complain, plus escalation rules |
| `USER.md` | Business profile (brand, products, who the agent talks to) |
| `TOOLS.md` | ERP API reference and exact helper commands |
| `tools/erp.py` | CLI wrapper for the ERP API (stdlib only, no dependencies) |
| `tools/erp.env.example` | Template for the ERP base URL and token |

Nothing is overwritten: once a file exists, your edits from the admin panel or the WebUI win. Set `SEED_WORKSPACE=false` to skip seeding entirely.

### Connect the ERP

1. Open **Workspace → `tools/erp.env`** and fill in:

   ```
   OPENCLAW_BASE_URL=https://erp.your-domain.co
   OPENCLAW_TOKEN=your-openclaw-token
   OPENCLAW_PARENT_TENANT_ID=1
   OPENCLAW_TIMEOUT=30
   ```

   `OPENCLAW_BASE_URL` is the host only — the helper appends `/api/v3/...`. `OPENCLAW_PARENT_TENANT_ID` is the factory ID used when registering resellers; leave it empty if the agent should always ask.
2. Save. No restart needed: the helper reads the file on every call.
3. Verify from the admin panel's log view or `railway shell`:

   ```bash
   python /data/.nanobot/workspace/tools/erp.py doctor
   ```

   A healthy result reports the base URL, `"token": "terisi"`, and `probe_status: 200`.

### How the agent calls the ERP

Through the built-in `exec` tool, for example:

```bash
python /data/.nanobot/workspace/tools/erp.py catalog --phone 08123456789
python /data/.nanobot/workspace/tools/erp.py check --phone 08123456789
python /data/.nanobot/workspace/tools/erp.py tenants --q Bandung
python /data/.nanobot/workspace/tools/erp.py policy --phone 08123456789
python /data/.nanobot/workspace/tools/erp.py quote --phone 08123456789 --items "12:3,15:1"
python /data/.nanobot/workspace/tools/erp.py order-create --phone 08123456789 --items "12:3,15:1"
```

Each call prints one JSON line (`{"ok": true, "status": 200, "data": ...}`) and exits `0` on success, `1` on API/network errors, `2` when configuration is missing. The token is never printed.

The helper reads `tools/erp.env` directly, so it works even though nanobot gives the shell a minimal environment. If you prefer env vars, set `OPENCLAW_*` on the service **and** add them to `tools.exec.allowedEnvKeys` — otherwise the exec tool will not pass them through.

### Things worth knowing

- Prices come only from `product_catalog`; the agent is instructed never to invent discounts, shipping, or MOQ.
- Order items accept an optional `storage_type` (`ambient` = Normal, `cold` = Dingin). The helper takes `--items "12:3:cold,12:5"` so one product can be split across storage types. Cold is only offered when the catalog has `cold_chain_enabled: true` and `cold` in `allowed_storage_types`; the quote errors `STORAGE_TYPE_NOT_ALLOWED`, `COLD_CHAIN_DISABLED`, and `COLD_STORAGE_UNAVAILABLE` are documented in `TOOLS.md`.
- Policy questions (MOQ, shipping, discount, payment term, returns) are answered **only** from `GET /api/v3/sales_policy`, and every order is preceded by `POST /api/v3/product_purchase_orders/quote`. If the API returns `escalation_required: true` or `policy: null`, the agent escalates instead of guessing.
- The helper assumes the quote endpoint accepts the same body as order creation (`reseller_phone_number`, `items`, `payment_method`, `delivery_method`) — matching `swagger.yaml`. `pick_time` is only sent for `order-create`/`order-update`.
- Registration requires a `parent_tenant_id` chosen from `GET /api/v3/tenants` (exposed as `erp.py tenants [--q] [--limit]`). The agent lists branches, waits for the customer to pick one, and the choice is locked afterwards — catalog, policy and orders all follow that branch. Accounts with `is_registered: true` but `tenant_selected: false` (`next_step: choose_tenant`) are completed with `erp.py update --parent-tenant-id`.
- A phone number is the reseller identity. If registration returns `422` with `PHONE_ALREADY_REGISTERED`, the helper passes the machine-readable `code` and the existing `reseller` through (`details`), and the agent is instructed to continue with that account instead of registering again.
- `order-create` returns `tracking_url` (nullable) together with `order_number`, `total_price`, `delivery_cost`, `payment_term_days`, and `payment_due_date`. `AGENTS.md` requires the agent to forward that link verbatim in the order confirmation, to omit the line entirely when it is `null`, and never to invent or edit a link. Tracking links are only surfaced at creation time, not in order-history summaries.
- `tools/erp.env` sits inside the workspace, so it is readable by the agent. `AGENTS.md` forbids opening it. The admin panel is the access boundary for the file.
- The ERP host must be reachable from the container; private ERP installs need a public host or a tunnel.

## Inbound access control (whitelist)

Every channel decides per message whether the sender may talk to the agent. The rule nanobot applies (`BaseChannel.is_allowed`) is:

| `allowFrom` | Behaviour |
|---|---|
| `[]` (empty) | **Deny.** Unknown DM senders get a pairing code instead of the agent, and nothing reaches the LLM. |
| `["*"]` | Allow everyone. |
| explicit entries | Allow only exact matches. |
| pairing store | Senders approved once in nanobot's own WebUI (Settings → Pairing) stay allowed even when the list is empty. |

Entries are matched as opaque strings against the channel's sender id, so the format matters:

| Channel | Entry format | Example |
|---|---|---|
| Telegram | numeric user ID, or username without `@` | `123456789`, `budi_santoso` |
| WhatsApp (linked device) | international number without `+` | `6281234567890` |
| Feishu | `open_id` | `ou_xxx` |

The admin panel normalises these on save: a pasted `+62 812-3456-7890` or `0812-3456-7890` becomes `6281234567890` on WhatsApp, a leading `@` is stripped on Telegram, duplicates are removed, and `*` is preserved. Group JIDs (containing `@`) are left verbatim.

For a customer-service inbox, list the reseller numbers explicitly. With an empty list, a new contact still triggers a pairing reply — approve it in nanobot's WebUI (port `8765`) if you want them in without editing config.

> **WhatsApp “official API” caveat:** nanobot 0.4.0 ships two WhatsApp channels: `whatsapp` (linked device via Neonize, not the official Cloud API) and `whatsapp_agent` (Meta's *agent platform* API, which can only talk to its own creator). There is no WhatsApp Business Cloud API channel.
>
> **Use the Kirimdev bridge instead** — see [WhatsApp via Kirimdev](#whatsapp-via-kirimdev-official-cloud-api) below. It drives nanobot's WebSocket channel from Kirimdev webhooks, so you get the official Cloud API without touching the neonize channel.

## WhatsApp via Kirimdev (official Cloud API)

[Kirimdev](https://kirimdev.com) wraps Meta's WhatsApp Cloud API with a Meta-compatible REST API and signed webhooks. This template ships a bridge (`kirimdev_bridge.py`) that connects it to nanobot:

```
customer WhatsApp
      │
      ▼
Kirimdev Cloud API ── webhook POST /webhook/kirimdev (HMAC) ──► admin app
                                                                      │
                                              nanobot WebSocket client │ (127.0.0.1:8765)
                                                                      ▼
                                                                  nanobot agent
                                                                      │
Kirimdev REST ◄── POST /v1/{phone_number_id}/messages ◄── reply over WebSocket
```

One agent session per number (`chat_id = wa:<phone>`), so conversations keep their history across reconnects. Inbound messages are marked read with a typing indicator.

### Configure

Everything lives in the admin panel: **Configuration → Channels → WhatsApp (Kirimdev Cloud API)**.

| Field | Description |
|---|---|
| **Enabled** | Turn the bridge on/off |
| **API Key** | `kdv_live_...` from Kirimdev **Settings → API Keys** |
| **Webhook Signing Secret** | Signing secret of the webhook subscription; comma-separate several during rotation |
| **Phone Number ID** | Optional default sender id; normally read from each webhook's metadata |
| **Inbound allowlist** | Numbers allowed to talk to the agent. **Empty denies everyone; `*` allows everyone.** `0812...` is normalised to `62812...` |
| **MCP (read-only)** | Registers Kirimdev's MCP server in `tools.mcpServers` for operator commands |

The settings are stored in `/data/.nanobot/kirimdev.json`, so they survive restarts. Environment variables (`KIRIMDEV_API_KEY`, `KIRIMDEV_WEBHOOK_SECRET`, `KIRIMDEV_ALLOWED_NUMBERS`, `KIRIMDEV_PHONE_NUMBER_ID`, `KIRIMDEV_BRIDGE_DISABLED`, `KIRIMDEV_API_BASE`) still work as defaults when a value has not been saved from the panel; the panel wins.

Then in the Kirimdev dashboard create a webhook subscription:

1. **Webhook URL**: `https://<your-admin-domain>/webhook/kirimdev` (the card shows the exact URL)
2. **Events**: `message.received` (status/other events are accepted and ignored)
3. Copy the **signing secret** into the card.

Check the status pill on the card, or `GET /api/status` → `kirimdev.connected: true`. The bridge logs to the container output (`Kirimdev bridge: ...`).

### Notes

- **Gateway must be running** — the bridge talks to nanobot's WebSocket channel on `127.0.0.1:8765` and retries with backoff until it is up. If you set `channels.websocket.allowFrom` to a restricted list, add `kirimdev-bridge` to it.
- **Text only for now**: text messages are bridged; images, audio, documents and stickers are received but ignored (logged).
- **No internal traces in chat**: `channels.sendProgress`, `channels.sendToolHints`, and `channels.showReasoning` are forced off on every config save, and an existing config is migrated on boot. The bridge also drops `message` frames whose `kind` is `tool_hint` or `progress`, so things like `read TOOLS.md` or `$ erp.py check` can never be sent to a customer.
- **24-hour window**: WhatsApp only allows free-form replies within 24 hours of the customer's last message. Outside that window Meta rejects the send (`outside_24h_window`); the bridge logs it. Send an approved template from the Kirimdev dashboard to re-open the conversation.
- **Whitelist belongs here**, not in nanobot's `channels.whatsapp` (that card configures the neonize linked-device channel, which this bridge does not use).
- **Retries instead of drops**: while the bridge is not connected to the gateway (or its queue is full), `/webhook/kirimdev` answers `503`, so Kirimdev retries the delivery instead of the customer message being lost.
- **MCP is operator-only**: ticking the MCP box adds `tools.mcpServers.kirimdev` (Streamable HTTP, Bearer key) with a read-only tool allowlist — `list_phone_numbers`, `list_conversations`, `get_conversation`, `list_messages`, `get_message`, `search_contacts`, `list_labels`, `list_templates`. `send_message` is intentionally excluded so the agent cannot double-post replies that already go over the WebSocket channel. Restart the gateway after changing the MCP box.

## API Endpoints

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/` | Yes | Web UI |
| `GET` | `/health` | No | Health check |
| `GET` | `/api/config` | Yes | Get config (secrets masked) |
| `PUT` | `/api/config` | Yes | Save config |
| `GET` | `/api/status` | Yes | Gateway, provider, channel status |
| `GET` | `/api/logs` | Yes | Recent gateway log lines |
| `GET` | `/api/kirimdev` | Yes | Kirimdev bridge settings (secrets masked) + status |
| `PUT` | `/api/kirimdev` | Yes | Save bridge settings, sync MCP, restart bridge |
| `POST` | `/webhook/kirimdev` | No (HMAC) | Kirimdev inbound webhook for the WhatsApp bridge |
| `GET` | `/api/workspace` | Yes | List editable workspace files |
| `GET` | `/api/workspace/{name}` | Yes | Read one workspace file (supports `tools/erp.env`) |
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

## Persistence

State lives on the `/data` volume. **If it is not mounted, everything resets on redeploy** — the admin panel shows an amber warning and the container log prints `WARNING: HOME is not a mounted volume`.

| What | Where | Survives redeploy |
|---|---|---|
| nanobot config | `/data/.nanobot/config.json` | ✅ with volume |
| Kirimdev bridge settings (API key, whitelist) | `/data/.nanobot/kirimdev.json` | ✅ with volume |
| Generated admin password | `/data/.nanobot/admin_password` | ✅ with volume |
| Agent workspace (`AGENTS.md`, `SOUL.md`, `tools/erp.env`, …) | `/data/.nanobot/workspace/` | ✅ with volume |
| Sessions, memory, WhatsApp auth | `/data/.nanobot/` | ✅ with volume |
| `ADMIN_PASSWORD`, `ADMIN_USERNAME`, `SEED_WORKSPACE`, `KIRIMDEV_*` | Railway Variables | ✅ (service settings) |

Notes:

- If `ADMIN_PASSWORD` is not set, a random password is generated **once** and stored in `/data/.nanobot/admin_password` (mode 0600). It is reused on later boots, so redeploys no longer change it — as long as the volume exists.
- Panel settings override env vars. `KIRIMDEV_*` variables only act as defaults when a field has not been saved from the panel.
- Seeding (`SEED_WORKSPACE`) only copies files that do not exist yet, so panel/workspace edits are never overwritten.
- Railway: attach the volume to the service at mount path `/data`. Removing the volume or deploying a brand-new service starts from zero.

## Testing

Regression tests live in `tests/` and use only the standard library:

```bash
docker run --rm -v "$PWD":/src:ro -w /src \
  -e ADMIN_PASSWORD=test-password nanobot \
  python -m unittest discover -s tests -v
```

They cover webhook signature verification (including secret rotation and replay window), inbound payload parsing, allowlist normalisation, reply chunking, dropping of `tool_hint`/`progress` frames, secret masking for `Authorization` headers, and the Kirimdev settings file.
