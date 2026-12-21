"""Unit tests for the Kirimdev <-> nanobot bridge helpers."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
import unittest

from kirimdev_bridge import (
    BridgeConfig,
    KirimdevBridge,
    chat_id_for,
    parse_allowed_numbers,
    parse_message_received,
    split_text,
    to_whatsapp_text,
    verify_signature,
)


class SignatureTests(unittest.TestCase):
    def setUp(self):
        self.body = b'{"hello":"world"}'
        self.ts = int(time.time())
        self.sig = hmac.new(
            b"s1", f"{self.ts}.".encode() + self.body, hashlib.sha256
        ).hexdigest()
        self.header = f"t={self.ts},v1={self.sig}"

    def test_valid(self):
        self.assertTrue(verify_signature(self.body, self.header, ["s1"]))

    def test_wrong_secret(self):
        self.assertFalse(verify_signature(self.body, self.header, ["other"]))

    def test_tampered_body(self):
        self.assertFalse(verify_signature(self.body + b" ", self.header, ["s1"]))

    def test_stale_timestamp(self):
        old = int(time.time()) - 900
        sig = hmac.new(b"s1", f"{old}.".encode() + self.body, hashlib.sha256).hexdigest()
        self.assertFalse(verify_signature(self.body, f"t={old},v1={sig}", ["s1"]))

    def test_secret_rotation(self):
        second = hmac.new(b"new", f"{self.ts}.".encode() + self.body, hashlib.sha256).hexdigest()
        header = f"t={self.ts},v1={self.sig},v1={second}"
        self.assertTrue(verify_signature(self.body, header, ["s2", "new"]))

    def test_missing_header(self):
        self.assertFalse(verify_signature(self.body, None, ["s1"]))

    def test_no_secrets_configured(self):
        self.assertFalse(verify_signature(self.body, self.header, []))


class PayloadTests(unittest.TestCase):
    def payload(self, message=None):
        return {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "id": "waba",
                    "changes": [
                        {
                            "value": {
                                "metadata": {"phone_number_id": "1065"},
                                "contacts": [
                                    {"wa_id": "6281234567890", "profile": {"name": "Budi"}}
                                ],
                                "messages": [message]
                                if message
                                else [
                                    {
                                        "from": "6281234567890",
                                        "id": "wamid.1",
                                        "type": "text",
                                        "text": {"body": "Halo"},
                                    }
                                ],
                            },
                            "field": "messages",
                        }
                    ],
                }
            ],
        }

    def test_text_message(self):
        messages = parse_message_received(self.payload())
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].text, "Halo")
        self.assertEqual(messages[0].wa_id, "6281234567890")
        self.assertEqual(messages[0].phone_number_id, "1065")
        self.assertEqual(messages[0].contact_name, "Budi")
        self.assertEqual(messages[0].message_id, "wamid.1")

    def test_media_is_ignored(self):
        body = self.payload(
            {"from": "628", "id": "w2", "type": "image", "image": {"id": "media"}}
        )
        self.assertEqual(parse_message_received(body), [])

    def test_status_only_payload(self):
        body = {"entry": [{"changes": [{"value": {"statuses": [{"id": "x"}]}}]}]}
        self.assertEqual(parse_message_received(body), [])

    def test_empty_inputs(self):
        self.assertEqual(parse_message_received(None), [])
        self.assertEqual(parse_message_received({}), [])


class AllowlistTests(unittest.TestCase):
    def test_empty_denies_everyone(self):
        self.assertEqual(parse_allowed_numbers(""), frozenset())
        self.assertEqual(parse_allowed_numbers(None), frozenset())

    def test_star_allows_everyone(self):
        self.assertIsNone(parse_allowed_numbers("*"))

    def test_normalises_numbers(self):
        self.assertEqual(
            parse_allowed_numbers("+62 812-3456-7890, 628111"),
            frozenset({"6281234567890", "628111"}),
        )


class TextTests(unittest.TestCase):
    def test_split_long_text(self):
        chunks = split_text("a" * 5000)
        self.assertEqual(len(chunks), 2)
        self.assertTrue(all(len(chunk) <= 4096 for chunk in chunks))

    def test_split_short_text(self):
        self.assertEqual(split_text("hi"), ["hi"])

    def test_empty_text(self):
        self.assertEqual(split_text(""), [])

    def test_chat_id(self):
        self.assertEqual(chat_id_for("6281234567890"), "wa:6281234567890")

    def test_markdown_is_flattened(self):
        raw = (
            "### Ringkasan\n\n"
            "**Total:** Rp 25.000\n\n"
            "- Teh Tarik x1\n"
            "* Teh Bahagia x2\n\n"
            "Lihat [katalog](https://example.com/k) atau `erp.py`.\n"
            "```json\n{\"a\": 1}\n```\n"
        )
        out = to_whatsapp_text(raw)
        self.assertNotIn("###", out)
        self.assertNotIn("**", out)
        self.assertNotIn("`", out)
        self.assertIn("Ringkasan", out)
        self.assertIn("*Total:* Rp 25.000", out)
        self.assertIn("• Teh Tarik x1", out)
        self.assertIn("• Teh Bahagia x2", out)
        self.assertIn("katalog (https://example.com/k)", out)
        self.assertIn("erp.py", out)
        self.assertIn('{"a": 1}', out)

    def test_plain_text_is_untouched(self):
        text = "Halo kak, pesanan *PO-1* sudah diproses.\n\nAda lagi?"
        self.assertEqual(to_whatsapp_text(text), text)


class FrameTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bridge = KirimdevBridge(
            BridgeConfig(api_key="k", enabled=False), log=lambda _message: None
        )
        self.delivered = []

        async def fake_deliver(chat_id, text):
            self.delivered.append((chat_id, text))

        self.bridge._deliver = fake_deliver
        self.bridge._pending["wa:1"] = "6281"

    async def feed(self, *frames):
        for frame in frames:
            await self.bridge._handle_ws_frame(json.dumps(frame))

    async def test_tool_hints_and_progress_are_dropped(self):
        await self.feed(
            {"event": "message", "chat_id": "wa:1", "text": "read TOOLS.md", "kind": "tool_hint"},
            {"event": "message", "chat_id": "wa:1", "text": "$ erp.py check", "kind": "progress"},
            {"event": "message", "chat_id": "wa:1", "text": "Halo kak"},
        )
        self.assertEqual(self.delivered, [("wa:1", "Halo kak")])

    async def test_streaming_deltas_are_merged(self):
        await self.feed(
            {"event": "delta", "chat_id": "wa:1", "stream_id": "s1", "text": "Ha"},
            {"event": "delta", "chat_id": "wa:1", "stream_id": "s1", "text": "lo"},
            {"event": "stream_end", "chat_id": "wa:1", "stream_id": "s1"},
        )
        self.assertEqual(self.delivered, [("wa:1", "Halo")])

    async def test_interleaved_streams_stay_separate(self):
        await self.feed(
            {"event": "delta", "chat_id": "wa:1", "stream_id": "a", "text": "A"},
            {"event": "delta", "chat_id": "wa:1", "stream_id": "b", "text": "B"},
            {"event": "stream_end", "chat_id": "wa:1", "stream_id": "b"},
            {"event": "stream_end", "chat_id": "wa:1", "stream_id": "a"},
        )
        self.assertEqual(self.delivered, [("wa:1", "B"), ("wa:1", "A")])

    async def test_enqueue_reports_full_queue(self):
        bridge = KirimdevBridge(
            BridgeConfig(api_key="k", enabled=False), log=lambda _message: None
        )
        bridge.queue = asyncio.Queue(maxsize=1)
        self.assertTrue(bridge.enqueue("message.received", {}))
        self.assertFalse(bridge.enqueue("message.received", {}))


if __name__ == "__main__":
    unittest.main()
