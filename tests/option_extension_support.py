"""In-memory crypto used by O1 tests; never loads the installation key."""
import pytest
from cryptography.fernet import Fernet, InvalidToken

from app.core.utils import option_secret


@pytest.fixture
def memory_crypto(monkeypatch):
    class MemoryCrypto:
        def __init__(self):
            self.fernet = Fernet(Fernet.generate_key())

        def encrypt_text(self, value):
            return self.fernet.encrypt(value.encode()).decode()

        def decrypt_text(self, value):
            return self.fernet.decrypt(value.encode()).decode()

        def is_encrypted_text(self, value):
            try:
                self.decrypt_text(value)
                return True
            except (InvalidToken, ValueError, TypeError):
                return False

    manager = MemoryCrypto()
    monkeypatch.setattr(option_secret, "_crypto_manager", lambda: manager)
    return manager


SECRET_OPTION = {
    "type": "input",
    "inputs": [{"name": "password", "password": True, "default": "ignored"},
               {"name": "user", "default": "guest"}],
    "pipeline_override": {"Login": {"text": "{password}", "user": "{user}"}},
}

HOTKEY_OPTION = {
    "type": "hotkey",
    "hotkeys": [{"name": "key", "default": "Ctrl+A"}],
    "pipeline_override": {"Press": {"key": "{key}", "primary": "{key.primary}",
                                    "mod1": "{key.modifier1}", "mod2": "{key}.modifier2"}},
}
