#!/usr/bin/env python3
"""Happy Jasmine ERP (OpenClaw API v3) helper for the Jasmine CS agent.

Every command prints a single JSON line:

    {"ok": true,  "status": 200, "data": {...}}
    {"ok": false, "status": 422, "error": "...", "code": "...", "details": {...}}

Exit codes: 0 success, 1 API/network error, 2 missing configuration.

`code` and `details` are kept on errors so the agent can branch on machine-readable
codes such as `PHONE_ALREADY_REGISTERED` instead of only reading a message.

Configuration lives in `tools/erp.env` next to this file:

    OPENCLAW_BASE_URL=https://erp.example.com
    OPENCLAW_TOKEN=...
    OPENCLAW_PARENT_TENANT_ID=1   # optional default factory
    OPENCLAW_TIMEOUT=30           # optional, seconds

The token is never printed, and errors from the server are returned as-is so
the agent can explain them in plain language.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent / "erp.env"
DEFAULT_TIMEOUT = 30.0
CONFIG_KEYS = (
    "OPENCLAW_BASE_URL",
    "OPENCLAW_TOKEN",
    "OPENCLAW_PARENT_TENANT_ID",
    "OPENCLAW_TIMEOUT",
)


# --------------------------------------------------------------------------- #
# configuration / utilities
# --------------------------------------------------------------------------- #
def load_env() -> dict[str, str]:
    """Read tools/erp.env, then let real environment variables override it."""
    cfg: dict[str, str] = {}
    if ENV_FILE.is_file():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            cfg[key.strip()] = value.strip().strip('"').strip("'")
    for key in CONFIG_KEYS:
        if os.environ.get(key):
            cfg[key] = os.environ[key]
    return cfg


def normalize_phone(raw: str) -> str:
    """Normalise an Indonesian number to local `08...` form."""
    digits = re.sub(r"[^\d+]", "", raw or "")
    if digits.startswith("+"):
        digits = digits[1:]
    if digits.startswith("62") and len(digits) >= 12:
        digits = "0" + digits[2:]
    elif digits.startswith("8") and len(digits) >= 9:
        digits = "0" + digits
    return digits


def parse_items(spec: str) -> list[dict[str, object]]:
    items: list[dict[str, object]] = []
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        fields = part.split(":")
        if len(fields) not in (2, 3):
            raise ValueError(
                "format item harus product_id:qty atau product_id:qty:storage, "
                f"bukan {part!r}"
            )
        try:
            pid = int(fields[0])
            qty = int(fields[1])
        except ValueError:
            raise ValueError(
                f"product_id dan qty harus angka ({part!r})"
            ) from None
        if pid <= 0 or qty <= 0:
            raise ValueError(
                f"product_id dan qty harus lebih dari 0 ({part!r})"
            )
        item: dict[str, object] = {"product_id": pid, "quantity": qty}
        if len(fields) == 3:
            storage = fields[2].strip().lower()
            if storage not in {"ambient", "cold"}:
                raise ValueError(
                    f"storage harus ambient atau cold, bukan {fields[2]!r}"
                )
            item["storage_type"] = storage
        items.append(item)
    if not items:
        raise ValueError("minimal satu item, contoh: --items 12:3 atau 12:3:cold")
    return items


def error_payload(raw: bytes) -> dict:
    """Turn an error response into a structured payload the agent can act on."""
    text = raw.decode("utf-8", "replace").strip()
    result: dict = {"error": text[:300] or "tidak ada pesan dari server"}
    try:
        payload = json.loads(text)
    except ValueError:
        return result

    if not isinstance(payload, dict):
        result["details"] = payload
        return result

    message = payload.get("message") or payload.get("error") or payload.get("detail")
    errors = payload.get("errors")
    code = payload.get("code")

    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
        if not code:
            code = errors[0].get("code")
        if not message:
            message = errors[0].get("message")

    if isinstance(message, str) and message:
        result["error"] = message
    if isinstance(code, str) and code:
        result["code"] = code

    result["details"] = payload
    return result


def api(
    cfg: dict[str, str],
    method: str,
    path: str,
    params: dict[str, str] | None = None,
    body: dict | None = None,
) -> tuple[dict, int]:
    base = (cfg.get("OPENCLAW_BASE_URL") or "").rstrip("/")
    token = cfg.get("OPENCLAW_TOKEN") or ""
    if not base or not token:
        return {
            "ok": False,
            "error": (
                "ERP belum dikonfigurasi: isi OPENCLAW_BASE_URL dan OPENCLAW_TOKEN "
                "di tools/erp.env"
            ),
        }, 2

    query = dict(params or {})
    query["openclaw_token"] = token
    url = f"{base}{path}?{urllib.parse.urlencode(query)}"

    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        timeout = float(cfg.get("OPENCLAW_TIMEOUT") or DEFAULT_TIMEOUT)
    except ValueError:
        timeout = DEFAULT_TIMEOUT

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        return {
            "ok": False,
            "status": exc.code,
            **error_payload(exc.read()),
        }, 1
    except urllib.error.URLError as exc:
        return {"ok": False, "error": f"tidak bisa menghubungi ERP: {exc.reason}"}, 1
    except TimeoutError:
        return {"ok": False, "error": "waktu habis saat menghubungi ERP"}, 1

    if not raw:
        return {"ok": True, "status": status, "data": {}}, 0
    try:
        payload = json.loads(raw.decode("utf-8"))
    except ValueError:
        return {
            "ok": False,
            "status": status,
            "error": f"respons bukan JSON: {raw[:200]!r}",
        }, 1
    return {"ok": True, "status": status, "data": payload}, 0


def parent_tenant(cfg: dict[str, str], explicit: str | None) -> int:
    raw = explicit or cfg.get("OPENCLAW_PARENT_TENANT_ID") or ""
    if not str(raw).strip():
        raise ValueError(
            "parent tenant belum diketahui. Tanyakan factory-nya ke calon reseller "
            "atau isi OPENCLAW_PARENT_TENANT_ID di tools/erp.env"
        )
    return int(raw)


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #
def run(args: argparse.Namespace, cfg: dict[str, str]) -> tuple[dict, int]:
    phone = getattr(args, "phone", None)
    use_raw = getattr(args, "raw_phone", False)

    def ph(value: str) -> str:
        return value.strip() if use_raw else normalize_phone(value)

    if args.command == "catalog":
        return api(
            cfg,
            "GET",
            "/api/v3/product_catalog",
            {"reseller_phone_number": ph(phone)},
        )

    if args.command == "check":
        return api(
            cfg,
            "GET",
            "/api/v3/reseller_check_registration",
            {"phone_number": ph(phone)},
        )

    if args.command == "tenants":
        params = {}
        if getattr(args, "q", None):
            params["q"] = args.q.strip()
        if getattr(args, "limit", None):
            params["limit"] = str(args.limit)
        return api(cfg, "GET", "/api/v3/tenants", params)

    if args.command == "policy":
        return api(
            cfg,
            "GET",
            "/api/v3/sales_policy",
            {"reseller_phone_number": ph(phone)},
        )

    if args.command == "register":
        body: dict = {
            "name": args.name.strip(),
            "email": args.email.strip(),
            "username": args.username.strip(),
            "phone_number": ph(phone),
        }
        if args.address:
            body["address"] = args.address.strip()
        try:
            body["parent_tenant_id"] = parent_tenant(cfg, args.parent_tenant_id)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}, 2
        return api(cfg, "POST", "/api/v3/reseller_registration", body=body)

    if args.command == "update":
        body = {"phone_number": ph(phone)}
        if args.email is not None:
            body["email"] = args.email.strip()
        if args.address is not None:
            body["address"] = args.address.strip()
        if args.parent_tenant_id is not None:
            try:
                body["parent_tenant_id"] = int(args.parent_tenant_id)
            except ValueError:
                return {"ok": False, "error": "parent tenant harus berupa angka"}, 2
        if len(body) == 1:
            return {
                "ok": False,
                "error": "tidak ada yang diubah: pakai --email, --address, atau --parent-tenant-id",
            }, 2
        return api(cfg, "PUT", "/api/v3/reseller_update", body=body)

    if args.command == "orders":
        return api(
            cfg,
            "GET",
            "/api/v3/product_purchase_orders",
            {"reseller_phone_number": ph(phone)},
        )

    if args.command == "order-create":
        try:
            items = parse_items(args.items)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}, 2
        body = {
            "reseller_phone_number": ph(phone),
            "payment_method": args.payment,
            "delivery_method": args.delivery,
            "items": items,
        }
        if args.pick_time:
            body["pick_time"] = args.pick_time
        return api(cfg, "POST", "/api/v3/product_purchase_orders", body=body)

    if args.command == "quote":
        try:
            items = parse_items(args.items)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}, 2
        # The quote endpoint accepts no pick_time; that belongs to order-create.
        return api(
            cfg,
            "POST",
            "/api/v3/product_purchase_orders/quote",
            body={
                "reseller_phone_number": ph(phone),
                "payment_method": args.payment,
                "delivery_method": args.delivery,
                "items": items,
            },
        )

    if args.command == "order-update":
        body = {"reseller_phone_number": ph(phone)}
        if args.items:
            try:
                body["items"] = parse_items(args.items)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}, 2
        if args.payment:
            body["payment_method"] = args.payment
        if args.delivery:
            body["delivery_method"] = args.delivery
        if args.pick_time:
            body["pick_time"] = args.pick_time
        if len(body) == 1:
            return {
                "ok": False,
                "error": "tidak ada yang diubah: pakai --items, --payment, --delivery, atau --pick-time",
            }, 2
        return api(
            cfg,
            "PUT",
            f"/api/v3/product_purchase_orders/{urllib.parse.quote(args.id, safe='')}",
            body=body,
        )

    if args.command == "complaint":
        body = {
            "reseller_phone_number": ph(phone),
            "title": args.title.strip(),
            "description": args.description.strip(),
        }
        return api(cfg, "POST", "/api/v3/complaints", body=body)

    if args.command == "doctor":
        summary = {
            "base_url": cfg.get("OPENCLAW_BASE_URL") or "(belum diisi)",
            "token": "terisi" if cfg.get("OPENCLAW_TOKEN") else "(belum diisi)",
            "parent_tenant_id": cfg.get("OPENCLAW_PARENT_TENANT_ID") or "(belum diisi)",
            "env_file": str(ENV_FILE),
            "env_file_exists": ENV_FILE.is_file(),
        }
        if not cfg.get("OPENCLAW_BASE_URL") or not cfg.get("OPENCLAW_TOKEN"):
            return {"ok": False, "error": "konfigurasi belum lengkap", "config": summary}, 2
        probe, code = api(
            cfg,
            "GET",
            "/api/v3/reseller_check_registration",
            {"phone_number": "080000000000"},
        )
        summary["probe_status"] = probe.get("status")
        return {
            "ok": code == 0,
            "config": summary,
            "probe": probe,
        }, code

    return {"ok": False, "error": f"perintah tidak dikenal: {args.command}"}, 2


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--raw-phone",
        action="store_true",
        help="kirim nomor persis seperti yang diberikan (tanpa normalisasi)",
    )

    parser = argparse.ArgumentParser(
        prog="erp.py",
        description="Happy Jasmine ERP (OpenClaw API v3) helper",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("catalog", parents=[common], help="katalog & harga reseller")
    p.add_argument("--phone", required=True)

    p = sub.add_parser("check", parents=[common], help="cek status pendaftaran")
    p.add_argument("--phone", required=True)

    p = sub.add_parser(
        "tenants",
        parents=[common],
        help="daftar cabang/pabrik yang bisa dipilih saat pendaftaran",
    )
    p.add_argument("--q", help="cari nama cabang")
    p.add_argument("--limit", type=int, help="maksimal hasil (default 50, maks 100)")

    p = sub.add_parser(
        "policy",
        parents=[common],
        help="kebijakan penjualan: MOQ, ongkir, diskon, termin, retur",
    )
    p.add_argument("--phone", required=True)

    p = sub.add_parser("register", parents=[common], help="daftarkan reseller baru")
    p.add_argument("--name", required=True)
    p.add_argument("--email", required=True)
    p.add_argument("--username", required=True)
    p.add_argument("--phone", required=True)
    p.add_argument("--address")
    p.add_argument("--parent-tenant-id")

    p = sub.add_parser("update", parents=[common], help="ubah profil reseller")
    p.add_argument("--phone", required=True)
    p.add_argument("--email")
    p.add_argument("--address")
    p.add_argument("--parent-tenant-id")

    p = sub.add_parser("orders", parents=[common], help="riwayat pesanan")
    p.add_argument("--phone", required=True)

    p = sub.add_parser("order-create", parents=[common], help="buat pesanan")
    p.add_argument("--phone", required=True)
    p.add_argument("--items", required=True, help='format "12:3,15:2:cold"')
    p.add_argument("--payment", default="cash")
    p.add_argument("--delivery", default="pickup")
    p.add_argument("--pick-time")

    p = sub.add_parser("order-update", parents=[common], help="ubah pesanan")
    p.add_argument("--id", required=True)
    p.add_argument("--phone", required=True)
    p.add_argument("--items")
    p.add_argument("--payment")
    p.add_argument("--delivery")
    p.add_argument("--pick-time")

    p = sub.add_parser("complaint", parents=[common], help="kirim komplain")
    p.add_argument("--phone", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--description", required=True)

    p = sub.add_parser("quote", parents=[common], help="estimasi total pesanan (wajib sebelum order)")
    p.add_argument("--phone", required=True)
    p.add_argument("--items", required=True, help='format "12:3,15:2:cold"')
    p.add_argument("--payment", default="cash")
    p.add_argument("--delivery", default="pickup")

    sub.add_parser("doctor", parents=[common], help="cek konfigurasi & koneksi")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        payload, code = run(args, load_env())
    except ValueError as exc:
        payload, code = {"ok": False, "error": str(exc)}, 2
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
