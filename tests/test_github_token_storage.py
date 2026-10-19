"""Exercise the storage/request boundary without loading a user's Qt settings."""

import ast
import logging
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet, InvalidToken

from app.utils.crypto import CryptoManager


ROOT = Path(__file__).resolve().parents[1]


def load_methods(relative_path, names, namespace):
    source = ast.parse((ROOT / relative_path).read_text(encoding="utf-8"))
    selected = [
        node
        for owner in source.body
        if isinstance(owner, ast.ClassDef)
        for node in owner.body
        if isinstance(node, ast.FunctionDef) and node.name in names
    ]
    if {node.name for node in selected} != set(names):
        raise AssertionError("Production method was not found")
    module = ast.Module(body=selected, type_ignores=[])
    exec(compile(module, str(ROOT / relative_path), "exec"), namespace)
    return SimpleNamespace(**{name: namespace[name] for name in names})


class GithubTokenStorageTest(unittest.TestCase):
    def setUp(self):
        self.crypto = CryptoManager()
        self.crypto._fernet = Fernet(Fernet.generate_key())
        self.values = {"github_api_key": ""}
        self.cfg = SimpleNamespace(
            github_api_key="github_api_key",
            get=lambda key: self.values[key],
            set=lambda key, value: self.values.__setitem__(key, value),
        )
        self.signal = Mock()
        namespace = {
            "cfg": self.cfg,
            "crypto_manager": self.crypto,
            "signalBus": SimpleNamespace(info_bar_requested=self.signal),
            "logger": logging.getLogger(__name__),
        }
        self.settings = load_methods(
            "app/view/setting_interface/setting_interface.py",
            {"_get_github_api_key_text", "_on_github_api_key_change"},
            namespace,
        )
        self.request = load_methods(
            "app/utils/update.py", {"_github_request_headers"}, namespace
        )
        self.view = SimpleNamespace(tr=lambda text: text)

    def test_saved_token_is_encrypted_and_request_receives_plaintext(self):
        self.settings._on_github_api_key_change(self.view, "  github_pat_example  ")
        stored = self.values["github_api_key"]
        self.assertNotIn("github_pat_example", stored)
        self.assertTrue(self.crypto.is_encrypted_text(stored))
        self.assertEqual(
            self.settings._get_github_api_key_text(self.view), "github_pat_example"
        )
        self.assertEqual(
            self.request._github_request_headers(None)["Authorization"],
            "token github_pat_example",
        )
        self.assertEqual(self.values["github_api_key"], stored)

    def test_legacy_plaintext_is_usable_then_migrated_on_settings_read(self):
        self.values["github_api_key"] = " ghp_legacy "
        self.assertEqual(
            self.request._github_request_headers(None)["Authorization"],
            "token ghp_legacy",
        )
        self.assertEqual(self.settings._get_github_api_key_text(self.view), "ghp_legacy")
        self.assertEqual(
            self.crypto.decrypt_text(self.values["github_api_key"]), "ghp_legacy"
        )

    def test_clearing_token_removes_authentication(self):
        self.settings._on_github_api_key_change(self.view, "ghp_example")
        self.settings._on_github_api_key_change(self.view, " \t ")
        self.assertEqual(self.values["github_api_key"], "")
        self.assertIsNone(self.request._github_request_headers(None))

    def test_failed_encryption_preserves_previous_value_and_reports_error(self):
        self.values["github_api_key"] = "previous"
        with patch.object(self.crypto, "encrypt_text", side_effect=OSError("key unavailable")):
            self.settings._on_github_api_key_change(self.view, "ghp_new")
        self.assertEqual(self.values["github_api_key"], "previous")
        self.assertEqual(self.signal.emit.call_args.args[0], "error")

    def test_failed_decryption_omits_authentication_and_reports_read_error(self):
        self.values["github_api_key"] = "stored"
        with patch.object(self.crypto, "decrypt_text", side_effect=OSError("key unavailable")):
            self.assertIsNone(self.request._github_request_headers(None))
            self.assertEqual(self.settings._get_github_api_key_text(self.view), "")
        self.assertEqual(self.signal.emit.call_args.args[0], "warning")

    def test_plaintext_fallback_requires_explicit_opt_in(self):
        with self.assertRaises(InvalidToken):
            self.crypto.decrypt_text("legacy")
        self.assertEqual(
            self.crypto.decrypt_text(b"legacy", fallback_to_plaintext=True), "legacy"
        )
        self.assertFalse(self.crypto.is_encrypted_text("legacy"))
        with self.assertRaises(TypeError):
            self.crypto.encrypt_payload(123)


if __name__ == "__main__":
    unittest.main()
