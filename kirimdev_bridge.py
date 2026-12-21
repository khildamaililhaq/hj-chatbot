"""Kirimdev (WhatsApp Cloud API) <-> nanobot WebSocket bridge.

Kirimdev delivers customer messages over signed webhooks; nanobot exposes a
WebSocket channel that can drive the agent and stream replies back. This module
glues the two:

    inbound   Kirimdev webhook -> POST /webhook/kirimdev -> nanobot WebSocket
    outbound  nanobot reply     -> Kirimdev  POST /v1/{phone_number_id}/messages

Configuration comes from environment variables:

    KIRIMDEV_API_KEY            kdv_live_... bearer token (required)
    KIRIMDEV_WEBHOOK_SECRET     signing secret(s), comma-separated for rotation
    KIRIMDEV_PHONE_NUMBER_ID    default sender id (webhook metadata usually has it)
    KIRIMDEV_ALLOWED_NUMBERS    comma-separated E.164 numbers; "*" allows everyone
    KIRIMDEV_API_BASE           default https://api.kirimdev.com
    KIRIMDEV_BRIDGE_DISABLED    "true" to turn the bridge off

An empty KIRIMDEV_ALLOWED_NUMBERS rejects every sender, matching the gateway's
default-deny posture.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

try:  # websockets is a transitive dependency of nanobot, pin it explicitly too.
    import websockets
except ImportError:  # pragma: no cover - surfaced at runtime
    websockets = None  # type: ignore[assignment]

DEFAULT_API_BASE = "https://api.kirimdev.com"
SIGNATURE_TOLERANCE_S = 300
MAX_TEXT_CHARS = 4096
_MAX_SEEN = 5000


# --------------------------------------------------------------------------- #
# pure helpers
# --------------------------------------------------------------------------- #
def verify_signature(
    raw_body: bytes,
    header: str | None,
    secrets: list[str] | tuple[str, ...],
    *,
    tolerance: int = SIGNATURE_TOLERANCE_S,
) -> bool:
    """Check `X-Kirim-Signature: t=...,v1=...` over the raw request bytes."""
    if not header or not secrets:
        return False
    parts: dict[str, list[str]] = {}
    for chunk in header.split(","):
        key, _, value = chunk.strip().partition("=")
        parts.setdefault(key, []).append(value)
    if not parts.get("t") or not parts.get("v1"):
        return False
    try:
        timestamp = int(parts["t"][0])
    except ValueError:
        return False
    if abs(time.time() - timestamp) > tolerance:
        return False
    signed = f"{timestamp}.".encode() + raw_body
    received = parts["v1"]
    for secret in secrets:
        expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
        for candidate in received:
            if hmac.compare_digest(expected, candidate):
                return True
    return False


@dataclass(frozen=True)
class InboundMessage:
    phone_number_id: str
    wa_id: str
    message_id: str
    text: str
    contact_name: str = ""


def parse_message_received(payload: Any) -> list[InboundMessage]:
    """Extract text messages from a `message.received` Meta passthrough body."""
    if not isinstance(payload, dict):
        return []
    entries = payload.get("entry")
    if not isinstance(entries, list):
        return []
    kirim = payload.get("kirim") if isinstance(payload.get("kirim"), dict) else {}
    out: list[InboundMessage] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for change in entry.get("changes") or []:
            value = (change or {}).get("value") if isinstance(change, dict) else None
            if not isinstance(value, dict):
                continue
            metadata = value.get("metadata") if isinstance(value.get("metadata"), dict) else {}
            phone_number_id = str(
                metadata.get("phone_number_id") or kirim.get("phone_number_id") or ""
            )
            names = {}
            for contact in value.get("contacts") or []:
                if isinstance(contact, dict) and contact.get("wa_id"):
                    profile = contact.get("profile") if isinstance(contact.get("profile"), dict) else {}
                    names[str(contact["wa_id"])] = str(profile.get("name") or "")
            for message in value.get("messages") or []:
                if not isinstance(message, dict):
                    continue
                if message.get("type") != "text":
                    continue
                text = str((message.get("text") or {}).get("body") or "").strip()
                wa_id = str(message.get("from") or "")
                message_id = str(message.get("id") or "")
                if not (wa_id and text):
                    continue
                out.append(
                    InboundMessage(
                        phone_number_id=phone_number_id,
                        wa_id=wa_id,
                        message_id=message_id,
                        text=text,
                        contact_name=names.get(wa_id, ""),
                    )
                )
    return out


def parse_allowed_numbers(raw: str | None) -> frozenset[str] | None:
    """`None` means allow everyone (`*`); an empty set denies everyone."""
    if raw is None or not raw.strip():
        return frozenset()
    allowed: set[str] = set()
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        if item == "*":
            return None
        digits = re.sub(r"\D", "", item)
        if digits:
            allowed.add(digits)
    return frozenset(allowed)


def split_text(text: str, limit: int = MAX_TEXT_CHARS) -> list[str]:
    """Split a reply into WhatsApp-sized chunks, preferring line breaks."""
    text = text or ""
    if len(text) <= limit:
        return [text] if text else []
    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        cut = remaining.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(remaining[:cut])
        remaining = remaining[cut:].lstrip("\n")
    if remaining:
        chunks.append(remaining)
    return chunks


def to_whatsapp_text(text: str) -> str:
    """Flatten common Markdown into plain WhatsApp-friendly text.

    The agent is instructed not to use Markdown, but LLMs slip; this keeps
    ``**bold**``, ``# headings``, fenced code and Markdown links out of customer
    chats while preserving WhatsApp's own ``*bold*`` syntax.
    """
    out = text or ""
    # ```lang ... ``` -> inner text
    out = re.sub(r"```[^\n`]*\n", "", out)
    out = out.replace("```", "")
    # "### Title" -> "Title"
    out = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", out)
    # **bold** -> *bold* (WhatsApp bold)
    out = re.sub(r"\*\*(.+?)\*\*", r"*\1*", out, flags=re.S)
    # [text](https://...) -> text (https://...)
    out = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r"\1 (\2)", out)
    # leading "- item" / "* item" -> "• item"
    out = re.sub(r"(?m)^\s*[-*]\s+", "• ", out)
    # leftover inline `code`
    out = out.replace("`", "")
    return out


def chat_id_for(phone: str) -> str:
    """Stable nanobot chat id per WhatsApp number (`^[A-Za-z0-9_:-]{1,64}$`)."""
    safe = re.sub(r"[^A-Za-z0-9_:-]", "", phone)
    return f"wa:{safe}"[:64]


# --------------------------------------------------------------------------- #
# configuration
# --------------------------------------------------------------------------- #
@dataclass
class BridgeConfig:
    api_key: str = ""
    api_base: str = DEFAULT_API_BASE
    webhook_secrets: tuple[str, ...] = ()
    allowed: frozenset[str] | None = field(default=None)
    default_phone_number_id: str = ""
    ws_url: str = "ws://127.0.0.1:8765/"
    token_issue_secret: str = ""
    client_id: str = "kirimdev-bridge"
    enabled: bool = True

    @classmethod
    def from_settings(
        cls, settings: dict, *, ws_url: str, token_issue_secret: str = ""
    ) -> "BridgeConfig":
        raw_secrets = str(settings.get("webhookSecret") or "")
        secrets = tuple(s.strip() for s in raw_secrets.split(",") if s.strip())
        api_key = str(settings.get("apiKey") or "").strip()
        allowed_raw = settings.get("allowedNumbers")
        if isinstance(allowed_raw, list):
            allowed_raw = ",".join(str(item) for item in allowed_raw)
        enabled = bool(settings.get("enabled")) and bool(api_key and secrets)
        return cls(
            api_key=api_key,
            api_base=str(settings.get("apiBase") or DEFAULT_API_BASE).rstrip("/"),
            webhook_secrets=secrets,
            allowed=parse_allowed_numbers(allowed_raw if isinstance(allowed_raw, str) else None),
            default_phone_number_id=str(settings.get("phoneNumberId") or "").strip(),
            ws_url=ws_url,
            token_issue_secret=token_issue_secret or "",
            enabled=enabled,
        )


# --------------------------------------------------------------------------- #
# bridge
# --------------------------------------------------------------------------- #
class KirimdevBridge:
    """Owns the nanobot WebSocket connection and forwards replies to Kirimdev."""

    def __init__(self, cfg: BridgeConfig, log: Callable[[str], None] | None = None):
        self.cfg = cfg
        self._log = log or print
        self.queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=1000)
        self._tasks: list[asyncio.Task] = []
        self._ws: Any = None
        self._running = False
        self._pending: dict[str, str] = {}      # chat_id -> phone
        self._numbers: dict[str, str] = {}      # chat_id -> phone_number_id
        self._streams: dict[str, str] = {}      # chat_id -> streaming buffer
        self._seen: dict[str, float] = {}
        self._http: httpx.AsyncClient | None = None
        self._connected = False
        self._bootstrapped = False
        self.status: dict[str, Any] = {
            "enabled": cfg.enabled,
            "connected": False,
            "last_error": None,
            "last_inbound_at": None,
        }

    def status_dict(self) -> dict[str, Any]:
        data = dict(self.status)
        data["allowed_mode"] = (
            "all" if self.cfg.allowed is None else f"{len(self.cfg.allowed)} number(s)"
        )
        return data

    # -- lifecycle ---------------------------------------------------------
    async def start(self) -> None:
        if not self.cfg.enabled or self._running:
            return
        if websockets is None:
            self._log("Kirimdev bridge: websockets package is missing")
            self.status["last_error"] = "websockets missing"
            return
        self._running = True
        self._http = httpx.AsyncClient(timeout=30.0)
        self._tasks = [
            asyncio.create_task(self._ws_loop(), name="kirimdev-ws"),
            asyncio.create_task(self._worker(), name="kirimdev-worker"),
        ]
        if self.cfg.allowed is not None and not self.cfg.allowed:
            self._log(
                "Kirimdev bridge: KIRIMDEV_ALLOWED_NUMBERS is empty - every "
                "inbound sender will be rejected"
            )
        self._log("Kirimdev bridge: started")

    async def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        if self._http is not None:
            await self._http.aclose()
            self._http = None
        self.status["connected"] = False
        self._connected = False

    # -- webhook entry point ----------------------------------------------
    def verify(self, raw_body: bytes, header: str | None) -> bool:
        return verify_signature(raw_body, header, self.cfg.webhook_secrets)

    def enqueue(self, event: str, payload: Any) -> bool:
        """Queue a verified webhook event for the worker (never blocks)."""
        try:
            self.queue.put_nowait((event, payload))
        except asyncio.QueueFull:
            self._log("Kirimdev bridge: queue full, dropping event")
            return False
        return True

    async def _worker(self) -> None:
        while self._running:
            try:
                event, payload = await self.queue.get()
            except asyncio.CancelledError:
                return
            try:
                await self._handle_event(event, payload)
            except Exception as exc:  # keep the worker alive
                self._log(f"Kirimdev bridge: event error: {type(exc).__name__}: {exc}")
            finally:
                self.queue.task_done()

    async def _handle_event(self, event: str, payload: Any) -> None:
        if event and event != "message.received":
            return
        for message in parse_message_received(payload):
            await self._handle_inbound(message)

    async def _handle_inbound(self, message: InboundMessage) -> None:
        if not self._is_allowed(message.wa_id):
            self._log(
                f"Kirimdev bridge: sender {message.wa_id} is not in "
                "KIRIMDEV_ALLOWED_NUMBERS - ignored"
            )
            return
        if self._is_duplicate(message.message_id):
            return
        self.status["last_inbound_at"] = int(time.time())
        chat_id = chat_id_for(message.wa_id)
        self._pending[chat_id] = message.wa_id
        if message.phone_number_id:
            self._numbers[chat_id] = message.phone_number_id

        if message.message_id:
            # Best-effort receipt; never block the queue on the upstream call.
            asyncio.create_task(self._mark_read(message.phone_number_id, message.message_id))

        if not await self._ensure_connected():
            self._log(
                f"Kirimdev bridge: no nanobot connection, dropping message from {message.wa_id}"
            )
            return
        envelope = {"type": "message", "chat_id": chat_id, "content": message.text}
        try:
            await self._ws.send(json.dumps(envelope, ensure_ascii=False))
        except Exception as exc:
            self._log(f"Kirimdev bridge: ws send failed: {exc}")
            self._connected = False
            self.status["connected"] = False

    def _is_allowed(self, wa_id: str) -> bool:
        if self.cfg.allowed is None:
            return True
        return re.sub(r"\D", "", wa_id) in self.cfg.allowed

    def _is_duplicate(self, message_id: str) -> bool:
        if not message_id:
            return False
        now = time.time()
        if message_id in self._seen:
            return True
        self._seen[message_id] = now
        if len(self._seen) > _MAX_SEEN:
            cutoff = now - 3600
            self._seen = {k: v for k, v in self._seen.items() if v >= cutoff}
        return False

    # -- nanobot websocket -------------------------------------------------
    async def _bootstrap_token(self) -> str:
        assert self._http is not None
        parts = urlsplit(self.cfg.ws_url)
        scheme = "https" if parts.scheme == "wss" else "http"
        origin = f"{scheme}://{parts.netloc}"
        headers = {}
        if self.cfg.token_issue_secret:
            headers["Authorization"] = f"Bearer {self.cfg.token_issue_secret}"
        response = await self._http.get(f"{origin}/webui/bootstrap", headers=headers)
        response.raise_for_status()
        return str(response.json().get("token") or "")

    async def _ensure_connected(self) -> bool:
        if self._connected and self._ws is not None:
            return True
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if self._connected and self._ws is not None:
                return True
            await asyncio.sleep(0.1)
        return False

    async def _ws_loop(self) -> None:
        delay = 2.0
        last_logged = None
        while self._running:
            try:
                token = await self._bootstrap_token()
                sep = "&" if "?" in self.cfg.ws_url else "?"
                url = f"{self.cfg.ws_url}{sep}client_id={self.cfg.client_id}"
                if token:
                    url = f"{url}&token={token}"
                async with websockets.connect(
                    url, max_size=None, ping_interval=20, ping_timeout=20
                ) as ws:
                    self._ws = ws
                    self._connected = True
                    self.status["connected"] = True
                    self.status["last_error"] = None
                    delay = 2.0
                    last_logged = None
                    async for raw in ws:
                        await self._handle_ws_frame(raw)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                detail = f"{type(exc).__name__}: {exc}"
                self.status["last_error"] = detail
                if detail != last_logged:
                    self._log(f"Kirimdev bridge: nanobot ws error: {detail}")
                    last_logged = detail
            finally:
                self._ws = None
                self._connected = False
                self.status["connected"] = False
                self._streams.clear()
            if not self._running:
                return
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30.0)

    async def _handle_ws_frame(self, raw: Any) -> None:
        try:
            frame = json.loads(raw if isinstance(raw, str) else raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return
        if not isinstance(frame, dict):
            return
        event = frame.get("event")
        chat_id = str(frame.get("chat_id") or "")
        stream_key = (chat_id, str(frame.get("stream_id") or ""))
        if event == "delta":
            self._streams[stream_key] = self._streams.get(stream_key, "") + str(
                frame.get("text") or ""
            )
        elif event == "stream_end":
            text = self._streams.pop(stream_key, "")
            if text.strip():
                await self._deliver(chat_id, text)
        elif event == "message":
            # nanobot marks intermediate breadcrumbs with kind=tool_hint|progress;
            # those must never reach the customer.
            if frame.get("kind") in {"tool_hint", "progress"}:
                return
            text = str(frame.get("text") or "")
            if text.strip():
                await self._deliver(chat_id, text)
        elif event == "error":
            self._log(f"Kirimdev bridge: nanobot error: {frame.get('detail')}")

    # -- outbound ----------------------------------------------------------
    async def _deliver(self, chat_id: str, text: str) -> None:
        phone = self._pending.get(chat_id)
        if not phone:
            self._log(f"Kirimdev bridge: reply for unknown chat {chat_id!r} dropped")
            return
        phone_number_id = self._numbers.get(chat_id) or self.cfg.default_phone_number_id
        if not phone_number_id:
            self._log(
                "Kirimdev bridge: no phone_number_id known for this chat "
                "(set KIRIMDEV_PHONE_NUMBER_ID)"
            )
            return
        for chunk in split_text(to_whatsapp_text(text)):
            await self._send_text(phone_number_id, phone, chunk)

    async def _send_text(self, phone_number_id: str, to: str, body: str) -> None:
        if self._http is None:
            return
        digits = re.sub(r"[^0-9]", "", to)
        payload = {
            "messaging_product": "whatsapp",
            "to": f"+{digits}",
            "type": "text",
            "text": {"body": body},
        }
        url = f"{self.cfg.api_base}/v1/{phone_number_id}/messages"
        try:
            response = await self._http.post(
                url,
                headers={
                    "Authorization": f"Bearer {self.cfg.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
        except Exception as exc:
            self._log(f"Kirimdev bridge: send failed: {type(exc).__name__}: {exc}")
            return
        if response.status_code >= 400:
            self._log(
                f"Kirimdev bridge: send rejected ({response.status_code}): "
                f"{response.text[:200]}"
            )

    async def _mark_read(self, phone_number_id: str, message_id: str) -> None:
        if self._http is None or not phone_number_id or not message_id:
            return
        payload = {
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": message_id,
            "typing_indicator": {"type": "text"},
        }
        url = f"{self.cfg.api_base}/v1/{phone_number_id}/messages"
        try:
            await self._http.post(
                url,
                headers={
                    "Authorization": f"Bearer {self.cfg.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
        except Exception:
            pass  # read receipt is best-effort
