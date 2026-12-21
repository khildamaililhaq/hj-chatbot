import asyncio
import base64
import json
import os
import re
import secrets
import signal
import tempfile
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path

from starlette.applications import Starlette
from starlette.authentication import (
    AuthCredentials,
    AuthenticationBackend,
    AuthenticationError,
    SimpleUser,
)
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route
from starlette.templating import Jinja2Templates

from nanobot.config.loader import (
    load_config,
    save_config,
)
from nanobot.config.schema import Config

from kirimdev_bridge import DEFAULT_API_BASE, BridgeConfig, KirimdevBridge

ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")
SECRET_FIELDS = {
    "api_key",
    "apiKey",
    "token",
    "app_secret",
    "appSecret",
    "encrypt_key",
    "encryptKey",
    "verification_token",
    "verificationToken",
    "webhook_secret_token",
    "webhookSecretToken",
    "token_issue_secret",
    "tokenIssueSecret",
    "webhookSecret",
}
# Header-style secrets (MCP servers) are matched case-insensitively.
_EXTRA_SECRET_KEYS = {"authorization", "proxy-authorization", "x-api-key"}
KNOWN_CHANNELS = ("telegram", "whatsapp", "feishu", "websocket")
# nanobot ships the WebUI/WebSocket channel as always enabled, so an absent
# config block still means "running".
CHANNEL_DEFAULTS = {"websocket": True}
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
KNOWN_PROVIDERS = ("anthropic", "openai", "openrouter", "deepseek", "groq", "gemini", "zhipu", "vllm")

# Editable workspace files: the Markdown docs nanobot injects into its prompt plus
# the ERP credential file used by tools/erp.py. Restricting the list keeps the
# admin panel from writing anywhere else in the workspace.
WORKSPACE_FILES = (
    "SOUL.md",
    "AGENTS.md",
    "USER.md",
    "TOOLS.md",
    "HEARTBEAT.md",
    "tools/erp.env",
)
MAX_DOC_BYTES = 512 * 1024

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

DATA_HOME = Path.home()


def storage_is_persistent() -> bool:
    """True when HOME (``/data`` in the image) is a mounted volume."""
    try:
        return os.path.ismount(str(DATA_HOME))
    except OSError:
        return False


def load_or_create_admin_password() -> tuple[str, bool]:
    """Reuse the generated password so redeploys keep working credentials."""
    path = DATA_HOME / ".nanobot" / "admin_password"
    try:
        existing = path.read_text(encoding="utf-8").strip()
        if existing:
            return existing, False
    except OSError:
        pass
    password = secrets.token_urlsafe(16)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(password + "\n")
        os.chmod(path, 0o600)
    except OSError:
        pass
    return password, True


ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "").strip()

if not ADMIN_PASSWORD:
    ADMIN_PASSWORD, _generated = load_or_create_admin_password()
    if _generated:
        print(f"Generated admin password: {ADMIN_PASSWORD}")
    else:
        print("Using stored admin password from " + str(DATA_HOME / ".nanobot" / "admin_password"))

if not storage_is_persistent():
    print(
        "WARNING: HOME is not a mounted volume - config, workspace and sessions "
        "will be lost on redeploy. Mount a volume at " + str(DATA_HOME)
    )


class BasicAuthBackend(AuthenticationBackend):
    async def authenticate(self, conn):
        if "Authorization" not in conn.headers:
            return None

        auth = conn.headers["Authorization"]
        try:
            scheme, credentials = auth.split()
            if scheme.lower() != "basic":
                return None
            decoded = base64.b64decode(credentials).decode("ascii")
        except (ValueError, UnicodeDecodeError):
            raise AuthenticationError("Invalid credentials")

        username, _, password = decoded.partition(":")
        if username == ADMIN_USERNAME and password == ADMIN_PASSWORD:
            return AuthCredentials(["authenticated"]), SimpleUser(username)

        raise AuthenticationError("Invalid credentials")


def require_auth(request: Request):
    if not request.user.is_authenticated:
        return PlainTextResponse(
            "Unauthorized",
            status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="nanobot"'},
        )
    return None


class GatewayManager:
    def __init__(self):
        self.process: asyncio.subprocess.Process | None = None
        self.state = "stopped"
        self.logs: deque[str] = deque(maxlen=500)
        self.start_time: float | None = None
        self.restart_count = 0
        self._read_tasks: list[asyncio.Task] = []

    async def start(self):
        if self.process and self.process.returncode is None:
            return
        self.state = "starting"
        try:
            self.process = await asyncio.create_subprocess_exec(
                "nanobot", "gateway", "--verbose",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            self.state = "running"
            self.start_time = time.time()
            task = asyncio.create_task(self._read_output())
            self._read_tasks.append(task)
        except Exception as e:
            self.state = "error"
            self.logs.append(f"Failed to start gateway: {e}")

    async def stop(self):
        if not self.process or self.process.returncode is not None:
            self.state = "stopped"
            return
        self.state = "stopping"
        self.process.terminate()
        try:
            await asyncio.wait_for(self.process.wait(), timeout=10)
        except asyncio.TimeoutError:
            self.process.kill()
            await self.process.wait()
        self.state = "stopped"
        self.start_time = None

    async def restart(self):
        await self.stop()
        self.restart_count += 1
        await self.start()

    async def _read_output(self):
        try:
            while self.process and self.process.stdout:
                line = await self.process.stdout.readline()
                if not line:
                    break
                decoded = line.decode("utf-8", errors="replace").rstrip()
                cleaned = ANSI_ESCAPE.sub("", decoded)
                self.logs.append(cleaned)
        except asyncio.CancelledError:
            return
        if self.process and self.process.returncode is not None and self.state == "running":
            self.state = "error"
            self.logs.append(f"Gateway exited with code {self.process.returncode}")

    def get_status(self) -> dict:
        pid = None
        if self.process and self.process.returncode is None:
            pid = self.process.pid
        uptime = None
        if self.start_time and self.state == "running":
            uptime = int(time.time() - self.start_time)
        return {
            "state": self.state,
            "pid": pid,
            "uptime": uptime,
            "restart_count": self.restart_count,
        }


gateway = GatewayManager()
config_lock = asyncio.Lock()
workspace_lock = asyncio.Lock()
bridge: KirimdevBridge | None = None


def resolve_workspace() -> Path:
    """Return the agent workspace, falling back to the env-configured path."""
    try:
        return load_config().workspace_path
    except Exception:
        raw = (
            os.environ.get("NANOBOT_AGENTS__DEFAULTS__WORKSPACE")
            or os.environ.get("NANOBOT_WORKSPACE")
            or str(Path.home() / ".nanobot" / "workspace")
        )
        return Path(raw).expanduser()


def _doc_path(name: str) -> Path:
    if name not in WORKSPACE_FILES:
        raise ValueError(
            f"Unknown workspace file {name!r}. Allowed: {', '.join(WORKSPACE_FILES)}"
        )
    root = resolve_workspace().resolve()
    path = (root / name).resolve()
    if root != path and root not in path.parents:
        raise ValueError(f"Path escapes the workspace: {name!r}")
    return path


def _doc_info(path: Path, name: str | None = None) -> dict:
    info = {"name": name or path.name, "exists": path.is_file(), "size": 0, "modified": None}
    if info["exists"]:
        try:
            st = path.stat()
            info["size"] = st.st_size
            info["modified"] = int(st.st_mtime)
        except OSError:
            pass
    return info


def _atomic_write_text(
    path: Path, text: str, *, mode: int | None = None, force_mode: bool = False
) -> None:
    """Write via a temp file + rename so the gateway never reads a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        target_mode = mode if mode is not None else 0o644
        if force_mode:
            try:
                os.chmod(tmp, target_mode)
            except OSError:
                pass
        elif path.exists():
            try:
                os.chmod(tmp, path.stat().st_mode & 0o777)
            except OSError:
                pass
        else:
            # mkstemp creates 0600; workspace docs are ordinary Markdown files.
            try:
                os.chmod(tmp, target_mode)
            except OSError:
                pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _is_secret_key(key: str) -> bool:
    return key in SECRET_FIELDS or key.lower() in _EXTRA_SECRET_KEYS


def mask_secrets(data, _path=""):
    if isinstance(data, dict):
        result = {}
        for k, v in data.items():
            if _is_secret_key(k) and isinstance(v, str) and v:
                result[k] = v[:8] + "***" if len(v) > 8 else "***"
            else:
                result[k] = mask_secrets(v, f"{_path}.{k}")
        return result
    if isinstance(data, list):
        return [mask_secrets(item, _path) for item in data]
    return data


def _collect_secret_values(data, field_name):
    values = []
    if isinstance(data, dict):
        for k, v in data.items():
            if k == field_name and isinstance(v, str):
                values.append(v)
            else:
                values.extend(_collect_secret_values(v, field_name))
    elif isinstance(data, list):
        for item in data:
            values.extend(_collect_secret_values(item, field_name))
    return values


def merge_config(new_data, existing_data):
    """Merge the submitted form over the existing config.

    The admin UI only exposes a subset of nanobot's settings. Starting from
    the existing config keeps fields it does not manage (MCP servers, model
    presets, proxy settings, advanced channel options, ...) when saving.
    """
    if isinstance(new_data, dict):
        result = dict(existing_data) if isinstance(existing_data, dict) else {}
        for key, value in new_data.items():
            existing_value = existing_data.get(key) if isinstance(existing_data, dict) else None
            if _is_secret_key(key) and isinstance(value, str) and (value.endswith("***") or value == ""):
                result[key] = existing_value if existing_value is not None else ""
            elif value is None and isinstance(existing_data, dict) and key in existing_data:
                # The admin form uses null for untouched optional fields.
                result[key] = existing_value
            else:
                result[key] = merge_config(value, existing_value)
        return result
    if isinstance(new_data, list):
        return list(new_data)
    return new_data


def validate_websocket_config(data):
    """Reject WebUI listener settings that would expose it or fail to start."""
    channels = data.get("channels")
    ws = channels.get("websocket") if isinstance(channels, dict) else None
    if ws is None:
        return
    if not isinstance(ws, dict):
        raise ValueError("channels.websocket must be an object")

    enabled = ws.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError("channels.websocket.enabled must be true or false")
    if not enabled:
        return

    host = ws.get("host", "127.0.0.1")
    if not isinstance(host, str) or not host.strip():
        raise ValueError("channels.websocket.host must be a non-empty string")
    host = host.strip()

    port = ws.get("port", 8765)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("channels.websocket.port must be an integer between 1 and 65535")

    public_ws_url = ws.get("publicWsUrl", ws.get("public_ws_url", ""))
    if public_ws_url is not None and not isinstance(public_ws_url, str):
        raise ValueError("channels.websocket.publicWsUrl must be a string")

    requires_token = ws.get(
        "websocketRequiresToken",
        ws.get("websocket_requires_token", True),
    )
    if not isinstance(requires_token, bool):
        raise ValueError("channels.websocket.websocketRequiresToken must be true or false")

    static_token = ws.get("token")
    issue_secret = ws.get("tokenIssueSecret") or ws.get("token_issue_secret")
    trusted_proxy = ws.get("trustedProxyAuth") or ws.get("trusted_proxy_auth")
    has_static = isinstance(static_token, str) and bool(static_token.strip())
    has_issue = isinstance(issue_secret, str) and bool(issue_secret.strip())
    has_proxy_auth = isinstance(trusted_proxy, dict) and bool(trusted_proxy)

    # nanobot refuses a non-loopback bind without authentication. Requiring it
    # here gives a clear message instead of a gateway crash loop.
    if host not in LOOPBACK_HOSTS and not (
        has_static or has_proxy_auth or (has_issue and requires_token)
    ):
        raise ValueError(
            f"WebUI host {host!r} is reachable from outside the container, so it needs "
            "a tokenIssueSecret with 'Require a token' enabled (or a static token). "
            "Use 127.0.0.1 for local-only access."
        )


def clean_allow_from(entries, digits_only=False):
    """Normalise an inbound allowlist the way each channel matches it.

    nanobot compares `allowFrom` entries as opaque strings against the sender
    id, so a pasted `+62 812-3456-789` never matches WhatsApp's `628123456789`.
    Telegram usernames are compared without the leading `@`.
    """
    cleaned = []
    seen = set()
    for raw in entries:
        if not isinstance(raw, str):
            continue
        value = raw.strip()
        if not value:
            continue
        if value == "*":
            token = "*"
        elif digits_only:
            # Group JIDs (`...@g.us`) and LIDs must stay verbatim.
            if "@" in value:
                token = value
            else:
                token = re.sub(r"\D", "", value)
                # WhatsApp sender ids are E.164 without `+` (62812...), so a
                # pasted local number (0812...) would never match on its own.
                if token.startswith("0"):
                    token = "62" + token[1:]
        else:
            token = value.lstrip("@").strip()
        if not token or token in seen:
            continue
        seen.add(token)
        cleaned.append(token)
    return cleaned


def normalize_config(data):
    """Apply nanobot 0.4 migrations that Config.model_validate() does not run."""
    tools = data.get("tools")
    if isinstance(tools, dict):
        exec_cfg = tools.get("exec")
        if isinstance(exec_cfg, dict):
            legacy = exec_cfg.pop("restrictToWorkspace", None)
            if legacy is not None:
                tools["restrictToWorkspace"] = legacy
            # 0.4 rejects timeout together with maxRuntime.
            if "timeout" in exec_cfg and ("maxRuntime" in exec_cfg or "max_runtime" in exec_cfg):
                exec_cfg.pop("timeout")

    channels = data.get("channels")
    if isinstance(channels, dict):
        whatsapp = channels.get("whatsapp")
        if isinstance(whatsapp, dict):
            # WhatsApp now uses linked-device pairing instead of a bridge.
            for legacy in ("bridgeUrl", "bridge_url", "bridgeToken", "bridge_token"):
                whatsapp.pop(legacy, None)

        for name, chan in channels.items():
            if not isinstance(chan, dict):
                continue
            digits_only = name in {"whatsapp", "whatsapp_agent"}
            for key in ("allowFrom", "allow_from"):
                if isinstance(chan.get(key), list):
                    chan[key] = clean_allow_from(chan[key], digits_only=digits_only)

        # Customer-facing replies must not leak internal tool traces, progress
        # strings, or model reasoning. Force these off for every save.
        for key in ("sendProgress", "sendToolHints", "showReasoning"):
            channels[key] = False
    return data


async def homepage(request: Request):
    auth_err = require_auth(request)
    if auth_err:
        return auth_err
    return templates.TemplateResponse(request, "index.html")


async def health(request: Request):
    return JSONResponse({"status": "ok", "gateway": gateway.state})


async def api_config_get(request: Request):
    auth_err = require_auth(request)
    if auth_err:
        return auth_err
    config = load_config()
    data = config.model_dump(by_alias=True)
    return JSONResponse(mask_secrets(data))


async def api_config_put(request: Request):
    auth_err = require_auth(request)
    if auth_err:
        return auth_err

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "Config payload must be a JSON object"}, status_code=400)

    try:
        restart = body.pop("_restartGateway", False)

        async with config_lock:
            existing_config = load_config()
            existing_data = existing_config.model_dump(by_alias=True)

            merged = normalize_config(merge_config(body, existing_data))

            try:
                validate_websocket_config(merged)
            except ValueError as e:
                return JSONResponse({"error": str(e)}, status_code=400)

            try:
                new_config = Config.model_validate(merged)
            except Exception as e:
                err_msg = str(e)
                for field in SECRET_FIELDS:
                    for val in _collect_secret_values(merged, field):
                        if val and len(val) > 3:
                            err_msg = err_msg.replace(val, "***")
                return JSONResponse({"error": f"Validation error: {err_msg}"}, status_code=400)

            save_config(new_config)

        if restart:
            asyncio.create_task(gateway.restart())

        return JSONResponse({"ok": True, "restarting": restart})
    except Exception as e:
        print(f"Config save error: {type(e).__name__}: {e}")
        return JSONResponse({"error": str(e)}, status_code=500)


async def api_status(request: Request):
    auth_err = require_auth(request)
    if auth_err:
        return auth_err

    config = load_config()
    data = config.model_dump()

    provider_data = {
        name: prov
        for name, prov in data.get("providers", {}).items()
        if isinstance(prov, dict)
    }
    provider_names = list(KNOWN_PROVIDERS)
    for name, prov in provider_data.items():
        if name not in provider_names and (prov.get("api_key") or prov.get("api_base")):
            provider_names.append(name)
    providers = {
        name: {
            "configured": bool(
                provider_data.get(name, {}).get("api_key")
                or provider_data.get(name, {}).get("api_base")
            ),
        }
        for name in provider_names
    }

    channels: dict[str, dict[str, object]] = {
        name: {"enabled": CHANNEL_DEFAULTS.get(name, False)}
        for name in KNOWN_CHANNELS
    }
    for name, chan in data.get("channels", {}).items():
        if isinstance(chan, dict):
            channels[name] = {"enabled": bool(chan.get("enabled", False))}

    if channels.get("websocket", {}).get("enabled"):
        ws_data = data.get("channels", {}).get("websocket")
        if not isinstance(ws_data, dict):
            ws_data = {}
        public = ws_data.get("publicWsUrl") or ws_data.get("public_ws_url") or ""
        if public:
            # publicWsUrl is a ws:// or wss:// endpoint; the browser opens it as HTTP.
            address = public.replace("wss://", "https://", 1).replace("ws://", "http://", 1)
        else:
            host = ws_data.get("host", "127.0.0.1")
            port = ws_data.get("port", 8765)
            address = f"{host}:{port}"
        channels["websocket"]["address"] = address

    # nanobot 0.4 stores scheduled jobs in <workspace>/cron/jobs.json and
    # migrates the legacy <config-dir>/cron/jobs.json location on startup.
    cron_jobs = []
    workspace_store = config.workspace_path / "cron" / "jobs.json"
    legacy_store = Path.home() / ".nanobot" / "cron" / "jobs.json"
    store_file = next(
        (path for path in (workspace_store, legacy_store) if path.exists()),
        None,
    )
    if store_file is not None:
        try:
            store = json.loads(store_file.read_text())
            if isinstance(store, dict) and isinstance(store.get("jobs"), list):
                cron_jobs = store["jobs"]
        except Exception:
            pass
    else:
        # Older releases stored one JSON file per job.
        for f in (Path.home() / ".nanobot" / "cron").glob("*.json"):
            try:
                cron_jobs.append(json.loads(f.read_text()))
            except Exception:
                pass

    return JSONResponse({
        "gateway": gateway.get_status(),
        "providers": providers,
        "channels": channels,
        "cron": {"count": len(cron_jobs), "jobs": cron_jobs},
        "kirimdev": bridge.status_dict() if bridge is not None else {"enabled": False},
        "storage": {
            "home": str(DATA_HOME),
            "persistent": storage_is_persistent(),
        },
    })


async def api_logs(request: Request):
    auth_err = require_auth(request)
    if auth_err:
        return auth_err
    return JSONResponse({"lines": list(gateway.logs)})


async def api_kirimdev_get(request: Request):
    auth_err = require_auth(request)
    if auth_err:
        return auth_err
    settings = load_kirimdev_settings()
    return JSONResponse({
        "enabled": bool(settings.get("enabled")),
        "apiKey": _mask_secret(settings.get("apiKey")),
        "webhookSecret": _mask_secret(settings.get("webhookSecret")),
        "phoneNumberId": str(settings.get("phoneNumberId") or ""),
        "allowedNumbers": list(settings.get("allowedNumbers") or []),
        "mcpEnabled": bool(settings.get("mcpEnabled")),
        "apiBase": str(settings.get("apiBase") or DEFAULT_API_BASE),
        "webhookPath": "/webhook/kirimdev",
        "status": bridge.status_dict() if bridge is not None else {"enabled": False},
    })


async def api_kirimdev_put(request: Request):
    auth_err = require_auth(request)
    if auth_err:
        return auth_err
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "Payload must be a JSON object"}, status_code=400)

    existing = load_kirimdev_settings()
    settings = dict(existing)
    for key in ("enabled", "mcpEnabled"):
        if key in body:
            if not isinstance(body[key], bool):
                return JSONResponse(
                    {"error": f"{key} must be true or false"}, status_code=400
                )
            settings[key] = body[key]
    if "phoneNumberId" in body:
        settings["phoneNumberId"] = str(body.get("phoneNumberId") or "").strip()
    if "apiBase" in body:
        base = str(body.get("apiBase") or "").strip().rstrip("/")
        settings["apiBase"] = base or DEFAULT_API_BASE
    if "allowedNumbers" in body:
        raw = body.get("allowedNumbers")
        if not isinstance(raw, list):
            return JSONResponse(
                {"error": "allowedNumbers must be a list"}, status_code=400
            )
        settings["allowedNumbers"] = clean_allow_from(
            [str(item) for item in raw], digits_only=True
        )
    settings["apiKey"] = _keep_secret(
        body.get("apiKey"), str(existing.get("apiKey") or "")
    )
    settings["webhookSecret"] = _keep_secret(
        body.get("webhookSecret"), str(existing.get("webhookSecret") or "")
    )

    if settings["enabled"]:
        if not settings["apiKey"]:
            return JSONResponse(
                {"error": "API key is required when the bridge is enabled"}, status_code=400
            )
        if not settings["webhookSecret"]:
            return JSONResponse(
                {"error": "Webhook signing secret is required when the bridge is enabled"},
                status_code=400,
            )

    try:
        save_kirimdev_settings(settings)
    except OSError as e:
        return JSONResponse({"error": f"Failed to save settings: {e}"}, status_code=500)

    sync_kirimdev_mcp(settings)
    await restart_bridge()
    return JSONResponse({"ok": True})


async def kirimdev_webhook(request: Request):
    """Signed inbound webhook from Kirimdev (WhatsApp Cloud API)."""
    if bridge is None or not bridge.cfg.enabled:
        return JSONResponse(
            {"error": "Kirimdev bridge is not configured"}, status_code=503
        )
    raw = await request.body()
    if not bridge.verify(raw, request.headers.get("x-kirim-signature")):
        return JSONResponse({"error": "invalid signature"}, status_code=401)
    try:
        payload = json.loads(raw) if raw else {}
    except ValueError:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)
    event = request.headers.get("x-kirim-event", "")
    if event in ("", "message.received") and not bridge.status.get("connected"):
        # Make Kirimdev retry instead of silently dropping a customer message.
        return JSONResponse({"error": "bridge not connected"}, status_code=503)
    if not bridge.enqueue(event, payload):
        return JSONResponse({"error": "bridge queue full"}, status_code=503)
    return JSONResponse({"ok": True})


async def api_workspace_list(request: Request):
    auth_err = require_auth(request)
    if auth_err:
        return auth_err
    workspace = resolve_workspace()
    return JSONResponse({
        "workspace": str(workspace),
        "maxBytes": MAX_DOC_BYTES,
        "files": [_doc_info(workspace / name, name) for name in WORKSPACE_FILES],
    })


async def api_workspace_file(request: Request):
    auth_err = require_auth(request)
    if auth_err:
        return auth_err

    name = request.path_params.get("name", "")
    try:
        path = _doc_path(name)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=404)

    if request.method == "GET":
        info = _doc_info(path, name)
        content = ""
        if info["exists"]:
            try:
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                return JSONResponse(
                    {"error": f"{path.name} is not valid UTF-8 text"}, status_code=415
                )
            except OSError as e:
                return JSONResponse(
                    {"error": f"Failed to read {path.name}: {e}"}, status_code=500
                )
        return JSONResponse({**info, "path": str(path), "content": content})

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "Payload must be a JSON object"}, status_code=400)

    content = body.get("content")
    if not isinstance(content, str):
        return JSONResponse({"error": "content must be a string"}, status_code=400)
    if len(content.encode("utf-8")) > MAX_DOC_BYTES:
        return JSONResponse(
            {"error": f"{path.name} is larger than {MAX_DOC_BYTES // 1024} KiB"},
            status_code=413,
        )

    try:
        async with workspace_lock:
            if name.endswith(".env"):
                _atomic_write_text(path, content, mode=0o600, force_mode=True)
            else:
                _atomic_write_text(path, content)
    except OSError as e:
        return JSONResponse(
            {"error": f"Failed to write {path.name}: {e}"}, status_code=500
        )

    return JSONResponse({"ok": True, **_doc_info(path, name), "path": str(path)})


async def api_gateway_start(request: Request):
    auth_err = require_auth(request)
    if auth_err:
        return auth_err
    asyncio.create_task(gateway.start())
    return JSONResponse({"ok": True})


async def api_gateway_stop(request: Request):
    auth_err = require_auth(request)
    if auth_err:
        return auth_err
    asyncio.create_task(gateway.stop())
    return JSONResponse({"ok": True})


async def api_gateway_restart(request: Request):
    auth_err = require_auth(request)
    if auth_err:
        return auth_err
    asyncio.create_task(gateway.restart())
    return JSONResponse({"ok": True})


def enforce_customer_safe_channels(config) -> bool:
    """Disable agent progress/tool/reasoning traces on existing configs.

    normalize_config() only runs on save; this migrates a config written by an
    older template so tool calls stop leaking into customer channels after the
    next restart.
    """
    try:
        channels = config.channels
    except Exception:
        return False
    changed = False
    for flag in ("send_progress", "send_tool_hints", "show_reasoning"):
        if getattr(channels, flag, False):
            try:
                setattr(channels, flag, False)
                changed = True
            except Exception:
                pass
    if changed:
        try:
            save_config(config)
            print(
                "Channel safety: disabled progress, tool hints and reasoning "
                "for customer-facing replies"
            )
        except Exception as e:
            print(f"Channel safety migration error: {type(e).__name__}: {e}")
    return changed


def _config_ready(config) -> bool:
    """Return whether the config has a usable provider (key or local endpoint)."""
    try:
        if config.get_api_key():
            return True
    except Exception:
        pass
    try:
        data = config.model_dump()
    except Exception:
        return False
    for prov in data.get("providers", {}).values():
        if isinstance(prov, dict) and (prov.get("api_key") or prov.get("api_base")):
            return True
    return False


KIRIMDEV_SETTINGS_FILE = Path.home() / ".nanobot" / "kirimdev.json"
# Read-only MCP tools exposed to the agent. send_message is deliberately absent:
# replies already travel over the WebSocket channel, so letting the agent send
# directly would double-post to the customer.
KIRIMDEV_MCP_TOOLS = (
    "list_phone_numbers",
    "list_conversations",
    "get_conversation",
    "list_messages",
    "get_message",
    "search_contacts",
    "list_labels",
    "list_templates",
)


def _kirimdev_env_settings() -> dict:
    api_key = os.environ.get("KIRIMDEV_API_KEY", "").strip()
    disabled = os.environ.get("KIRIMDEV_BRIDGE_DISABLED", "").strip().lower() in {
        "1", "true", "yes", "on",
    }
    return {
        "enabled": bool(api_key and os.environ.get("KIRIMDEV_WEBHOOK_SECRET", "").strip())
        and not disabled,
        "apiKey": api_key,
        "webhookSecret": os.environ.get("KIRIMDEV_WEBHOOK_SECRET", "").strip(),
        "phoneNumberId": os.environ.get("KIRIMDEV_PHONE_NUMBER_ID", "").strip(),
        "allowedNumbers": [
            part.strip()
            for part in os.environ.get("KIRIMDEV_ALLOWED_NUMBERS", "").split(",")
            if part.strip()
        ],
        "mcpEnabled": bool(api_key),
        "apiBase": os.environ.get("KIRIMDEV_API_BASE", DEFAULT_API_BASE).rstrip("/"),
    }


def load_kirimdev_settings() -> dict:
    """Env vars provide defaults; values saved from the admin panel win."""
    settings = _kirimdev_env_settings()
    try:
        raw = json.loads(KIRIMDEV_SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        raw = None
    if isinstance(raw, dict):
        for key in list(settings):
            if key in raw:
                settings[key] = raw[key]
    return settings


def save_kirimdev_settings(settings: dict) -> None:
    KIRIMDEV_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(
        KIRIMDEV_SETTINGS_FILE,
        json.dumps(settings, indent=2, ensure_ascii=False) + "\n",
        mode=0o600,
        force_mode=True,
    )


def _mask_secret(value: object) -> str:
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 8:
        return "***"
    return text[:8] + "***"


def _keep_secret(new_value: object, existing: str) -> str:
    """Empty or masked form values keep the stored secret."""
    if not isinstance(new_value, str):
        return existing
    value = new_value.strip()
    if not value or value.endswith("***"):
        return existing
    return value


def sync_kirimdev_mcp(settings: dict) -> None:
    """Keep tools.mcpServers.kirimdev in sync with the bridge settings."""
    try:
        config = load_config()
    except Exception:
        return
    from nanobot.config.schema import MCPServerConfig

    servers = dict(config.tools.mcp_servers)
    existing = servers.get("kirimdev")
    want = bool(settings.get("mcpEnabled")) and bool(settings.get("apiKey"))

    if want:
        base = str(settings.get("apiBase") or DEFAULT_API_BASE).rstrip("/")
        wanted = MCPServerConfig(
            type="streamableHttp",
            url=f"{base}/mcp",
            headers={"Authorization": f"Bearer {settings['apiKey']}"},
            enabled_tools=list(KIRIMDEV_MCP_TOOLS),
        )
        if existing is not None and existing.model_dump(by_alias=True) == wanted.model_dump(
            by_alias=True
        ):
            return
        servers["kirimdev"] = wanted
    else:
        if existing is None:
            return
        servers.pop("kirimdev", None)

    config.tools.mcp_servers = servers
    try:
        save_config(config)
    except Exception as e:
        print(f"Kirimdev MCP sync error: {type(e).__name__}: {e}")


def _build_bridge(config, settings: dict | None = None) -> KirimdevBridge:
    """Wire the Kirimdev bridge to the gateway's WebSocket listener."""
    try:
        data = config.model_dump(by_alias=True) if config is not None else {}
    except Exception:
        data = {}
    ws = ((data.get("channels") or {}).get("websocket") or {}) if isinstance(data, dict) else {}
    if not isinstance(ws, dict):
        ws = {}
    host = str(ws.get("host") or "127.0.0.1")
    connect_host = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host
    port = int(ws.get("port") or 8765)
    path = str(ws.get("path") or "/")
    secret = ws.get("tokenIssueSecret") or ws.get("token_issue_secret") or ""
    resolved = settings if settings is not None else load_kirimdev_settings()
    cfg = BridgeConfig.from_settings(
        resolved,
        ws_url=f"ws://{connect_host}:{port}{path}",
        token_issue_secret=str(secret),
    )
    return KirimdevBridge(cfg)


async def restart_bridge() -> KirimdevBridge:
    global bridge
    if bridge is not None:
        await bridge.stop()
    try:
        config = load_config()
    except Exception:
        config = None
    bridge = _build_bridge(config)
    if bridge.cfg.enabled:
        await bridge.start()
    return bridge


@asynccontextmanager
async def lifespan(app):
    global bridge
    try:
        config = load_config()
    except Exception as e:
        message = f"Config load error: {type(e).__name__}: {e}"
        print(message)
        gateway.logs.append(message)
        config = None
    if config is not None:
        enforce_customer_safe_channels(config)
    settings = load_kirimdev_settings()
    sync_kirimdev_mcp(settings)
    bridge = _build_bridge(config, settings)
    if bridge.cfg.enabled:
        await bridge.start()
    if config is not None and _config_ready(config):
        asyncio.create_task(gateway.start())
    try:
        yield
    finally:
        if bridge is not None:
            await bridge.stop()
        await gateway.stop()


routes = [
    Route("/", homepage),
    Route("/health", health),
    Route("/api/config", api_config_get, methods=["GET"]),
    Route("/api/config", api_config_put, methods=["PUT"]),
    Route("/api/status", api_status),
    Route("/api/logs", api_logs),
    Route("/api/kirimdev", api_kirimdev_get, methods=["GET"]),
    Route("/api/kirimdev", api_kirimdev_put, methods=["PUT"]),
    Route("/webhook/kirimdev", kirimdev_webhook, methods=["POST"]),
    Route("/api/workspace", api_workspace_list, methods=["GET"]),
    Route("/api/workspace/{name:path}", api_workspace_file, methods=["GET", "PUT"]),
    Route("/api/gateway/start", api_gateway_start, methods=["POST"]),
    Route("/api/gateway/stop", api_gateway_stop, methods=["POST"]),
    Route("/api/gateway/restart", api_gateway_restart, methods=["POST"]),
]

app = Starlette(
    routes=routes,
    middleware=[Middleware(AuthenticationMiddleware, backend=BasicAuthBackend())],
    lifespan=lifespan,
)


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8080"))

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    config = uvicorn.Config(app, host="0.0.0.0", port=port, log_level="info", loop="asyncio")
    server = uvicorn.Server(config)

    def handle_signal():
        loop.create_task(gateway.stop())
        server.should_exit = True

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, handle_signal)

    loop.run_until_complete(server.serve())
