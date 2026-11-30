"""Load / save host configuration (config.json lives next to the app)."""
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import unicodedata


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def resource_dir():
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


CONFIG_PATH = os.path.join(app_dir(), "config.json")
PBKDF2_ITER = 200_000


def _norm(pw: str) -> bytes:
    # strip surrounding whitespace + normalize Unicode (IMEs can produce different composed characters)
    return unicodedata.normalize("NFC", pw.strip()).encode("utf-8")

DEFAULTS = {
    "host": "0.0.0.0",
    "port": 8765,
    "max_clients": 1,
    "password_salt": "",
    "password_hash": "",
    # Viewer permissions
    "perm_mouse": True,
    "perm_keyboard": True,
    "perm_text": True,           # send a text string (type accented text, paste)
    "perm_switch_source": False,  # let the viewer switch monitor/window themselves
    # Display source: {"type": "monitor", "index": 1} or {"type": "window", "hwnd": 123, "title": "..."}
    "source": {"type": "monitor", "index": 1},
    "fps": 10,
    "quality": 60,
    "max_width": 1600,  # 0 = keep native resolution
    "auto_tunnel": True,   # starting the server auto-creates an internet link (Cloudflare)
    "auto_start": False,   # opening the app auto-starts the server
}


class Settings:
    def __init__(self):
        self._lock = threading.Lock()
        self.data = dict(DEFAULTS)
        self.load()

    def load(self):
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    self.data.update(json.load(f))
            except Exception:
                pass

    def save(self):
        with self._lock:
            tmp = CONFIG_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, CONFIG_PATH)

    def get(self, key):
        return self.data.get(key, DEFAULTS.get(key))

    def set(self, key, value, save=True):
        self.data[key] = value
        if save:
            self.save()

    # ---- password (only the PBKDF2 hash is stored, never plaintext) ----
    def has_password(self):
        return bool(self.data.get("password_hash"))

    def set_password(self, pw: str):
        salt = secrets.token_bytes(16)
        h = hashlib.pbkdf2_hmac("sha256", _norm(pw), salt, PBKDF2_ITER)
        self.data["password_salt"] = salt.hex()
        self.data["password_hash"] = h.hex()
        self.save()

    def check_password(self, pw: str) -> bool:
        if not self.has_password():
            return False
        salt = bytes.fromhex(self.data["password_salt"])
        h = hashlib.pbkdf2_hmac("sha256", _norm(pw), salt, PBKDF2_ITER)
        return hmac.compare_digest(h.hex(), self.data["password_hash"])
