"""CLI contract tests for the ERP helper (seed/workspace/tools/erp.py)."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SCRIPT = Path(__file__).resolve().parents[1] / "seed" / "workspace" / "tools" / "erp.py"
TOKEN = "test-token"

GENERIC = {"message": "ok", "products": [], "orders": [], "is_registered": False}


class FakeERP:
    def __init__(self):
        self.calls: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _handle(self):
                parsed = urlparse(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                body = json.loads(raw) if raw else None
                outer.calls.append(
                    {
                        "method": self.command,
                        "path": parsed.path,
                        "query": {k: v[0] for k, v in parse_qs(parsed.query).items()},
                        "body": body,
                    }
                )
                if parsed.path == "/api/v3/reseller_registration" and (
                    body or {}
                ).get("phone_number") == "089999999999":
                    self._send(
                        422,
                        {
                            "code": "PHONE_ALREADY_REGISTERED",
                            "message": "phone number already registered",
                            "retryable": False,
                            "is_registered": True,
                            "reseller": {"id": 9, "name": "Budi Lama"},
                        },
                    )
                    return
                self._send(200, GENERIC)

            def _send(self, code, payload):
                data = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self):
        self.server.shutdown()


class ErpCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.erp = FakeERP()

    @classmethod
    def tearDownClass(cls):
        cls.erp.close()

    def run_cli(self, *args):
        env = {
            "OPENCLAW_BASE_URL": self.erp.url,
            "OPENCLAW_TOKEN": TOKEN,
            "OPENCLAW_PARENT_TENANT_ID": "7",
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/tmp",
        }
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        output = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.stdout.strip() else {}
        return proc.returncode, output, proc.stderr

    def test_tenants_lists_choices(self):
        self.erp.calls.clear()
        code, out, _ = self.run_cli("tenants")
        call = self.erp.calls[-1]
        self.assertEqual(code, 0)
        self.assertTrue(out["ok"])
        self.assertEqual(call["path"], "/api/v3/tenants")
        self.assertEqual(call["query"]["openclaw_token"], TOKEN)
        self.assertNotIn("q", call["query"])
        self.assertNotIn("limit", call["query"])

    def test_tenants_search_and_limit(self):
        self.erp.calls.clear()
        code, out, _ = self.run_cli("tenants", "--q", "Bandung", "--limit", "10")
        call = self.erp.calls[-1]
        self.assertEqual(code, 0)
        self.assertEqual(call["query"]["q"], "Bandung")
        self.assertEqual(call["query"]["limit"], "10")

    def test_register_sends_selected_tenant(self):
        self.erp.calls.clear()
        code, out, _ = self.run_cli(
            "register",
            "--name", "Budi",
            "--email", "b@x.com",
            "--username", "budi",
            "--phone", "081234567890",
            "--parent-tenant-id", "42",
        )
        call = self.erp.calls[-1]
        self.assertEqual(code, 0)
        self.assertEqual(call["path"], "/api/v3/reseller_registration")
        self.assertEqual(call["body"]["parent_tenant_id"], 42)

    def test_register_duplicate_phone_keeps_code(self):
        code, out, _ = self.run_cli(
            "register",
            "--name", "Budi",
            "--email", "b@x.com",
            "--username", "budi",
            "--phone", "089999999999",
            "--parent-tenant-id", "42",
        )
        self.assertEqual(code, 1)
        self.assertEqual(out["code"], "PHONE_ALREADY_REGISTERED")
        self.assertEqual(out["details"]["reseller"]["name"], "Budi Lama")
        self.assertFalse(out["details"]["retryable"])

    def test_update_can_set_tenant(self):
        self.erp.calls.clear()
        code, out, _ = self.run_cli(
            "update", "--phone", "081234567890", "--parent-tenant-id", "42"
        )
        call = self.erp.calls[-1]
        self.assertEqual(code, 0)
        self.assertEqual(call["path"], "/api/v3/reseller_update")
        self.assertEqual(call["body"]["parent_tenant_id"], 42)

    def test_quote_has_no_pick_time(self):
        self.erp.calls.clear()
        code, out, _ = self.run_cli(
            "quote", "--phone", "081234567890", "--items", "12:3"
        )
        call = self.erp.calls[-1]
        self.assertEqual(code, 0)
        self.assertEqual(call["path"], "/api/v3/product_purchase_orders/quote")
        self.assertNotIn("pick_time", call["body"])
        self.assertEqual(call["body"]["items"], [{"product_id": 12, "quantity": 3}])

    def test_items_support_storage_split(self):
        self.erp.calls.clear()
        code, out, _ = self.run_cli(
            "order-create", "--phone", "081234567890", "--items", "12:3:cold,12:5"
        )
        call = self.erp.calls[-1]
        self.assertEqual(code, 0)
        self.assertEqual(
            call["body"]["items"],
            [
                {"product_id": 12, "quantity": 3, "storage_type": "cold"},
                {"product_id": 12, "quantity": 5},
            ],
        )

    def test_quote_accepts_storage(self):
        self.erp.calls.clear()
        code, out, _ = self.run_cli(
            "quote", "--phone", "081234567890", "--items", "12:3:cold"
        )
        call = self.erp.calls[-1]
        self.assertEqual(code, 0)
        self.assertEqual(
            call["body"]["items"],
            [{"product_id": 12, "quantity": 3, "storage_type": "cold"}],
        )

    def test_bad_storage_is_rejected(self):
        code, out, _ = self.run_cli(
            "quote", "--phone", "081234567890", "--items", "12:3:frozen"
        )
        self.assertEqual(code, 2)
        self.assertFalse(out["ok"])

    def test_policy_path(self):
        self.erp.calls.clear()
        code, out, _ = self.run_cli("policy", "--phone", "+62 812-3456-7890")
        call = self.erp.calls[-1]
        self.assertEqual(code, 0)
        self.assertEqual(call["path"], "/api/v3/sales_policy")
        self.assertEqual(call["query"]["reseller_phone_number"], "081234567890")


if __name__ == "__main__":
    unittest.main()
