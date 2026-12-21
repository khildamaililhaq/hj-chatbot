"""Regression tests for server.py helpers."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test-password")

import server  # noqa: E402  (import after env setup)


class MaskingTests(unittest.TestCase):
    def test_masks_plain_secret(self):
        masked = server.mask_secrets({"channels": {"websocket": {"tokenIssueSecret": "super-secret-token"}}})
        self.assertEqual(
            masked["channels"]["websocket"]["tokenIssueSecret"], "super-se***"
        )

    def test_masks_authorization_header_case_insensitively(self):
        config = {
            "tools": {
                "mcpServers": {
                    "kirimdev": {
                        "headers": {"Authorization": "Bearer kdv_live_abcdefgh"}
                    }
                }
            }
        }
        masked = server.mask_secrets(config)
        value = masked["tools"]["mcpServers"]["kirimdev"]["headers"]["Authorization"]
        self.assertEqual(value, "Bearer k***")
        self.assertNotIn("kdv_live_abcdefgh", str(masked))

    def test_merge_keeps_masked_authorization(self):
        existing = {
            "tools": {
                "mcpServers": {
                    "kirimdev": {"headers": {"Authorization": "Bearer kdv_live_abcdefgh"}}
                }
            }
        }
        incoming = {
            "tools": {
                "mcpServers": {
                    "kirimdev": {"headers": {"Authorization": "Bearer k***"}}
                }
            }
        }
        merged = server.merge_config(incoming, existing)
        self.assertEqual(
            merged["tools"]["mcpServers"]["kirimdev"]["headers"]["Authorization"],
            "Bearer kdv_live_abcdefgh",
        )

    def test_merge_keeps_masked_channel_secret(self):
        existing = {"channels": {"telegram": {"token": "123:real-token"}}}
        incoming = {"channels": {"telegram": {"token": "123:real***"}}}
        merged = server.merge_config(incoming, existing)
        self.assertEqual(merged["channels"]["telegram"]["token"], "123:real-token")


class NormalizeTests(unittest.TestCase):
    def test_forces_customer_safe_channel_flags(self):
        data = {
            "channels": {
                "sendProgress": True,
                "sendToolHints": True,
                "showReasoning": True,
                "telegram": {"token": "t", "allowFrom": ["@budi", "123", "  "]},
                "whatsapp": {"allowFrom": ["0812-3456-7890", "*", "+62 812-3456-7890"]},
            }
        }
        out = server.normalize_config(data)
        self.assertIs(out["channels"]["sendProgress"], False)
        self.assertIs(out["channels"]["sendToolHints"], False)
        self.assertIs(out["channels"]["showReasoning"], False)
        self.assertEqual(out["channels"]["telegram"]["allowFrom"], ["budi", "123"])
        self.assertEqual(
            out["channels"]["whatsapp"]["allowFrom"], ["6281234567890", "*"]
        )

    def test_moves_legacy_exec_restrict_flag(self):
        data = {"tools": {"exec": {"restrictToWorkspace": True, "maxRuntime": 60, "timeout": 30}}}
        out = server.normalize_config(data)
        self.assertIs(out["tools"]["restrictToWorkspace"], True)
        self.assertNotIn("timeout", out["tools"]["exec"])

    def test_drops_whatsapp_bridge_keys(self):
        data = {"channels": {"whatsapp": {"bridgeUrl": "http://x", "bridgeToken": "t"}}}
        out = server.normalize_config(data)
        self.assertEqual(out["channels"]["whatsapp"], {})


class AllowlistTests(unittest.TestCase):
    def test_whatsapp_normalisation(self):
        self.assertEqual(
            server.clean_allow_from(
                ["+62 812-3456-7890", "081234567890", "1203630@g.us", "*", " "],
                digits_only=True,
            ),
            ["6281234567890", "1203630@g.us", "*"],
        )

    def test_telegram_normalisation(self):
        self.assertEqual(
            server.clean_allow_from(["@budi", "123456789", "", None, 5]),
            ["budi", "123456789"],
        )


class WebSocketValidationTests(unittest.TestCase):
    def test_loopback_without_secret_is_allowed(self):
        server.validate_websocket_config(
            {"channels": {"websocket": {"enabled": True, "host": "127.0.0.1"}}}
        )

    def test_public_host_without_secret_is_rejected(self):
        with self.assertRaises(ValueError):
            server.validate_websocket_config(
                {"channels": {"websocket": {"enabled": True, "host": "0.0.0.0"}}}
            )

    def test_public_host_with_secret_passes(self):
        server.validate_websocket_config(
            {
                "channels": {
                    "websocket": {
                        "enabled": True,
                        "host": "0.0.0.0",
                        "tokenIssueSecret": "secret",
                        "websocketRequiresToken": True,
                    }
                }
            }
        )


class KirimdevSettingsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = server.KIRIMDEV_SETTINGS_FILE
        server.KIRIMDEV_SETTINGS_FILE = Path(self._tmp.name) / "kirimdev.json"
        self._env = dict(os.environ)
        for key in (
            "KIRIMDEV_API_KEY",
            "KIRIMDEV_WEBHOOK_SECRET",
            "KIRIMDEV_ALLOWED_NUMBERS",
            "KIRIMDEV_PHONE_NUMBER_ID",
            "KIRIMDEV_BRIDGE_DISABLED",
            "KIRIMDEV_API_BASE",
        ):
            os.environ.pop(key, None)

    def tearDown(self):
        server.KIRIMDEV_SETTINGS_FILE = self._old
        self._tmp.cleanup()
        os.environ.clear()
        os.environ.update(self._env)

    def test_fresh_install_is_disabled(self):
        settings = server.load_kirimdev_settings()
        self.assertFalse(settings["enabled"])
        self.assertEqual(settings["apiKey"], "")

    def test_env_defaults_are_used(self):
        os.environ["KIRIMDEV_API_KEY"] = "kdv_env"
        os.environ["KIRIMDEV_WEBHOOK_SECRET"] = "whsec_env"
        settings = server.load_kirimdev_settings()
        self.assertTrue(settings["enabled"])
        self.assertEqual(settings["apiKey"], "kdv_env")

    def test_saved_values_win_over_env(self):
        os.environ["KIRIMDEV_API_KEY"] = "kdv_env"
        os.environ["KIRIMDEV_WEBHOOK_SECRET"] = "whsec_env"
        settings = server.load_kirimdev_settings()
        settings["apiKey"] = "kdv_saved"
        server.save_kirimdev_settings(settings)
        self.assertEqual(server.load_kirimdev_settings()["apiKey"], "kdv_saved")

    def test_secret_file_is_private(self):
        server.save_kirimdev_settings(server.load_kirimdev_settings())
        mode = server.KIRIMDEV_SETTINGS_FILE.stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_keep_secret_helper(self):
        self.assertEqual(server._keep_secret("", "real"), "real")
        self.assertEqual(server._keep_secret("kdv_ab***", "real"), "real")
        self.assertEqual(server._keep_secret(None, "real"), "real")
        self.assertEqual(server._keep_secret("new-value", "real"), "new-value")


class StorageTests(unittest.TestCase):
    def setUp(self):
        self._old_home = server.DATA_HOME
        self._tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        server.DATA_HOME = self._old_home
        self._tmp.cleanup()

    def test_plain_directory_is_not_persistent(self):
        server.DATA_HOME = Path(self._tmp.name)
        self.assertFalse(server.storage_is_persistent())

    def test_root_mount_is_persistent(self):
        server.DATA_HOME = Path("/")
        self.assertTrue(server.storage_is_persistent())

    def test_admin_password_is_stored_and_reused(self):
        server.DATA_HOME = Path(self._tmp.name)
        first, generated = server.load_or_create_admin_password()
        self.assertTrue(generated)
        second, regenerated = server.load_or_create_admin_password()
        self.assertEqual(first, second)
        self.assertFalse(regenerated)
        path = Path(self._tmp.name) / ".nanobot" / "admin_password"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
