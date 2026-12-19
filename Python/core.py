"""Core backend services: encryption, currency conversion, SQLite database, and Google Drive sync."""

import base64
import datetime
import gc
import hashlib
import importlib.util
import io
from contextlib import contextmanager
import json
import math
import os
import shutil
import socket
import sqlite3
import stat
import threading
import time
import urllib.request
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC


# ==========================================================================
# Database Encryption (AES-256-GCM + PBKDF2)
# ==========================================================================

KEY_ITERATIONS = 600000
_NONCE_LEN = 12
_VERIFIER_PLAINTEXT = b"pfm-verifier-ok"
SCHEMA_VERSION = 1


def gen_salt() -> bytes:
    return os.urandom(16)


def derive_key(password: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=KEY_ITERATIONS,
    )
    return kdf.derive(password.encode("utf-8"))


AAD_VERSION = 2
_SHRED_CHUNK_SIZE = 1024 * 1024  # 1 MiB chunked overwrite to prevent OOM


def _build_aad(salt_hex: str = "", schema_version: int = SCHEMA_VERSION) -> bytes:
    """Build Authenticated Associated Data binding ciphertext to metadata."""
    return f"pfm-v{AAD_VERSION}|{salt_hex}|{schema_version}".encode("utf-8")


def _atomic_write_bytes(dst_path: str, data: bytes, restrict_mode: bool = False):
    """Atomically write bytes to dst_path via temp file + fsync + os.replace."""
    parent = os.path.dirname(os.path.abspath(dst_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = dst_path + ".tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    mode = 0o600 if restrict_mode else 0o644
    fd = os.open(tmp_path, flags, mode)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except Exception:
        try:
            os.remove(tmp_path)
        except Exception:
            pass
        raise
    os.replace(tmp_path, dst_path)
    if restrict_mode:
        try:
            os.chmod(dst_path, 0o600)
        except Exception:
            pass


def encrypt_bytes(data: bytes, key: bytes, aad: Optional[bytes] = None) -> bytes:
    nonce = os.urandom(_NONCE_LEN)
    ct = AESGCM(key).encrypt(nonce, data, aad)
    return nonce + ct


def decrypt_bytes(blob: bytes, key: bytes, aad: Optional[bytes] = None) -> bytes:
    nonce, ct = blob[:_NONCE_LEN], blob[_NONCE_LEN:]
    return AESGCM(key).decrypt(nonce, ct, aad)


def encrypt_file(src_path: str, dst_path: str, key: bytes, aad: Optional[bytes] = None):
    with open(src_path, "rb") as f:
        data = f.read()
    blob = encrypt_bytes(data, key, aad=aad)
    _atomic_write_bytes(dst_path, blob, restrict_mode=True)


def decrypt_file(src_path: str, dst_path: str, key: bytes, aad: Optional[bytes] = None):
    with open(src_path, "rb") as f:
        blob = f.read()
    data = decrypt_bytes(blob, key, aad=aad)
    _atomic_write_bytes(dst_path, data, restrict_mode=True)


def make_verifier(key: bytes, aad: Optional[bytes] = None) -> str:
    blob = encrypt_bytes(_VERIFIER_PLAINTEXT, key, aad=aad)
    return base64.b64encode(blob).decode("ascii")


def check_verifier(key: bytes, verifier_b64: str, aad: Optional[bytes] = None) -> bool:
    if not key or not verifier_b64:
        return False
    try:
        blob = base64.b64decode(verifier_b64)
        return decrypt_bytes(blob, key, aad=aad) == _VERIFIER_PLAINTEXT
    except Exception:
        return False


def meta_path(db_path: str) -> str:
    return db_path + ".meta"


def load_meta(db_path: str) -> dict:
    """Load metadata JSON. Fails closed if an encrypted file exists with missing/corrupt meta."""
    p = meta_path(db_path)
    has_enc = os.path.exists(enc_path(db_path))
    if not os.path.exists(p):
        if has_enc:
            return {"encryption": True, "_meta_error": "Encryption metadata file is missing."}
        return {"encryption": False}
    try:
        with open(p, "r", encoding="utf-8") as f:
            meta = json.load(f)
        if not isinstance(meta, dict):
            raise ValueError("Metadata must be a JSON object.")
        if has_enc and not meta.get("encryption"):
            return {"encryption": True, "_meta_error": "Encrypted database exists but metadata indicates encryption is disabled."}
        meta.setdefault("encryption", False)
        return meta
    except Exception as e:
        if has_enc:
            return {"encryption": True, "_meta_error": f"Encryption metadata is corrupt: {e}"}
        return {"encryption": False}


def save_meta(db_path: str, meta: dict):
    clean = {k: v for k, v in meta.items() if not k.startswith("_")}
    payload = json.dumps(clean, ensure_ascii=False).encode("utf-8")
    _atomic_write_bytes(meta_path(db_path), payload, restrict_mode=True)


def enc_path(db_path: str) -> str:
    return db_path + ".enc"


def _shred_single_file(path: str, retries: int = 6):
    if not os.path.exists(path):
        return
    shred = path + ".shred"
    try:
        if os.path.exists(shred):
            os.remove(shred)
        os.rename(path, shred)
    except Exception:
        shred = path
    try:
        size = os.path.getsize(shred)
        with open(shred, "r+b") as f:
            for _ in range(3):
                f.seek(0)
                remaining = size
                while remaining > 0:
                    chunk = min(remaining, _SHRED_CHUNK_SIZE)
                    f.write(os.urandom(chunk))
                    remaining -= chunk
                f.flush()
                os.fsync(f.fileno())
    except Exception:
        pass
    last_err = None
    for _ in range(retries):
        try:
            os.remove(shred)
            return
        except Exception as e:
            last_err = e
            time.sleep(0.2)
    if shred != path and last_err is not None:
        try:
            os.remove(path)
        except Exception:
            pass


def secure_delete(path: str, retries: int = 6):
    # Force GC so Windows SQLite connections release OS file locks before shred/delete.
    gc.collect()
    _shred_single_file(path, retries=retries)
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = path + suffix
        if os.path.exists(sidecar):
            _shred_single_file(sidecar, retries=retries)


def ciphertext_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def device_name() -> str:
    try:
        return socket.gethostname() or "PC"
    except Exception:
        return "PC"


def update_meta_sync_info(meta: dict, *, updated_at: str = None,
                          device: str = None, ciphertext_data: bytes = None) -> dict:
    """Augment a meta dict with lightweight sync/audit fields without exposing plaintext hashes."""
    meta = {k: v for k, v in meta.items() if k != "db_md5" and not k.startswith("_")}
    meta["schema_version"] = SCHEMA_VERSION
    meta["updated_at"] = updated_at if updated_at is not None else utc_now_iso()
    if device is not None:
        meta["device_name"] = device
    if ciphertext_data is not None:
        meta["enc_sha256"] = ciphertext_sha256(ciphertext_data)
    return meta


# ==========================================================================
# Currency Conversion
# ==========================================================================

class CurrencyConverter:
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._rates = {}
                cls._instance._last_update = 0
                cls._instance._updating = False
                cls._instance._rate_times = {}
            return cls._instance

    def __init__(self):
        pass

    def get_rate(self, from_currency: str, to_currency: str) -> float:
        if from_currency == to_currency:
            return 1.0

        key = (from_currency, to_currency)
        if key in self._rates:
            return self._rates[key]

        rate = self._fetch_rate(from_currency, to_currency)
        if rate is None:
            rate = 1.0
        self._rates[key] = rate
        self._rate_times[key] = datetime.datetime.now()
        return rate

    def get_rate_time(self, from_currency: str, to_currency: str):
        return self._rate_times.get((from_currency, to_currency))

    def get_all_rates(self, base_currency: str, currencies):
        rows = []
        for code in currencies:
            if code == base_currency:
                rows.append((code, 1.0, None))
                continue
            try:
                rate = self.get_rate(base_currency, code)
            except Exception:
                rate = 1.0
            t = self._rate_times.get((base_currency, code))
            rows.append((code, rate, t))
        return rows

    def _fetch_rate(self, from_currency: str, to_currency: str) -> Optional[float]:
        try:
            url = f"https://open.er-api.com/v6/latest/{from_currency}"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if data.get("result") == "success" and "rates" in data:
                rates = data["rates"]
                if to_currency in rates:
                    rate = float(rates[to_currency])
                    self._last_update = time.time()
                    return rate
        except Exception as e:
            print(f"Failed to fetch exchange rate: {e}")

        fallback_rates = {
            ("HKD", "CNY"): 0.92,
            ("CNY", "HKD"): 1.087,
            ("USD", "CNY"): 7.25,
            ("CNY", "USD"): 0.138,
            ("USD", "HKD"): 7.82,
            ("HKD", "USD"): 0.128,
            ("EUR", "CNY"): 7.85,
            ("CNY", "EUR"): 0.127,
            ("GBP", "CNY"): 9.15,
            ("CNY", "GBP"): 0.109,
            ("JPY", "CNY"): 0.048,
            ("CNY", "JPY"): 20.83,
        }

        key = (from_currency, to_currency)
        if key in fallback_rates:
            return fallback_rates[key]

        reverse_key = (to_currency, from_currency)
        if reverse_key in fallback_rates:
            return 1.0 / fallback_rates[reverse_key]

        return 1.0

    def convert(self, amount: float, from_currency: str, to_currency: str) -> float:
        return amount * self.get_rate(from_currency, to_currency)

    def refresh_rates(self):
        self._rates.clear()
        self._rate_times.clear()
        self._last_update = 0

    def prefetch_rates(self, currencies, base_currency: str):
        """Fetch all rates in one HTTP request and cache both directions (thread-safe)."""
        needed = {c for c in currencies if c and c != base_currency}
        if not needed:
            return
        try:
            url = f"https://open.er-api.com/v6/latest/{base_currency}"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if data.get("result") == "success" and "rates" in data:
                rates = data["rates"]
                now = datetime.datetime.now()
                with self._lock:
                    for cur in needed:
                        if cur in rates and float(rates[cur]) > 0:
                            r = float(rates[cur])
                            self._rates[(base_currency, cur)] = r
                            self._rate_times[(base_currency, cur)] = now
                            self._rates[(cur, base_currency)] = 1.0 / r
                            self._rate_times[(cur, base_currency)] = now
                    self._last_update = time.time()
                return
        except Exception as e:
            print(f"Failed to prefetch exchange rates: {e}")
        # Fallback individually only for missing entries
        for cur in needed:
            try:
                self.get_rate(cur, base_currency)
            except Exception:
                pass

    def get_supported_currencies(self) -> list:
        return ["CNY", "HKD", "USD", "EUR", "GBP", "JPY", "TWD", "KRW", "SGD", "AUD", "CAD"]

    def validate_currency(self, code: str) -> bool:
        """Return True if `code` is recognized by open.er-api.com (or looks valid offline)."""
        code = (code or "").strip().upper()
        if len(code) != 3 or not code.isalpha():
            return False
        try:
            url = "https://open.er-api.com/v6/latest/USD"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return code in data.get("rates", {})
        except Exception:
            return True


def get_used_currencies(db) -> list:
    """Collect all currencies actually used by accounts and debts."""
    currencies = {db.get_base_currency()}
    for acc in db.get_accounts():
        currencies.add(acc.currency)
    for debt in db.get_debts():
        currencies.add(debt.currency)
    return sorted(currencies)


# ==========================================================================
# Models & SQLite Data Layer
# ==========================================================================

class TransactionType(Enum):
    INCOME = "income"
    EXPENSE = "expense"


class DebtType(Enum):
    LOAN = "loan"
    CREDIT_CARD = "credit_card"
    MORTGAGE = "mortgage"
    OTHER = "other"


@dataclass
class Account:
    id: Optional[int] = None
    name: str = ""
    currency: str = "CNY"
    balance: float = 0.0
    account_type: str = "cash"
    notes: str = ""
    created_at: str = ""
    updated_at: str = ""


@dataclass
class Category:
    id: Optional[int] = None
    name: str = ""
    type: str = "expense"
    icon: str = ""
    color: str = "#4CAF50"


@dataclass
class Transaction:
    id: Optional[int] = None
    account_id: int = 0
    category_id: int = 0
    amount: float = 0.0
    type: str = "expense"
    description: str = ""
    date: str = ""
    currency: str = ""
    exchange_rate: float = 0.0
    created_at: str = ""


@dataclass
class Debt:
    id: Optional[int] = None
    name: str = ""
    total_amount: float = 0.0
    paid_amount: float = 0.0
    interest_rate: float = 0.0
    currency: str = "CNY"
    start_date: str = ""
    due_date: str = ""
    completed: bool = False
    debtor: str = "me"
    note: str = ""
    created_at: str = ""


class Database:
    def __init__(self, db_path: str = "finance.db", *, crypto_key: Optional[bytes] = None,
                 plaintext_bytes: Optional[bytes] = None, in_memory: bool = False):
        self.db_path = db_path
        self.crypto_key = crypto_key
        self.in_memory = in_memory
        self._mem_conn: Optional[sqlite3.Connection] = None
        self._conn_lock = threading.RLock()
        self.converter = CurrencyConverter()
        self._settings_cache = {}
        self.data_version = 0
        if in_memory:
            conn = sqlite3.connect(":memory:", check_same_thread=False)
            if plaintext_bytes:
                conn.deserialize(plaintext_bytes)
            conn.execute("PRAGMA foreign_keys = ON")
            self._mem_conn = conn
        self.init_db()

    @contextmanager
    def _connect(self, *, write: bool = False):
        """Yield a SQLite connection; always closes file connections and persists encrypted in-memory DBs."""
        if self._mem_conn is not None:
            with self._conn_lock:
                conn = self._mem_conn
                before_changes = conn.total_changes
                try:
                    yield conn
                    conn.commit()
                    if write or conn.total_changes != before_changes:
                        self.data_version += 1
                        self.persist_encrypted()
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    raise
                finally:
                    conn.row_factory = None
        else:
            conn = sqlite3.connect(self.db_path)
            before_changes = conn.total_changes
            try:
                conn.execute("PRAGMA foreign_keys = ON")
                yield conn
                conn.commit()
                if write or conn.total_changes != before_changes:
                    self.data_version += 1
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                conn.close()

    def export_bytes(self) -> bytes:
        """Serialize the live database bytes without writing plaintext to disk."""
        if self._mem_conn is not None:
            with self._conn_lock:
                self._mem_conn.commit()
                return self._mem_conn.serialize()
        src = sqlite3.connect(self.db_path)
        tmp_mem = sqlite3.connect(":memory:")
        try:
            src.backup(tmp_mem)
            return tmp_mem.serialize()
        finally:
            tmp_mem.close()
            src.close()

    def _get_aad(self, meta: dict) -> Optional[bytes]:
        if meta.get("aad_version") == AAD_VERSION:
            return _build_aad(meta.get("salt", ""), meta.get("schema_version", SCHEMA_VERSION))
        return None

    def persist_encrypted(self):
        """Atomically encrypt and write the in-memory database to <db_path>.enc."""
        if not self.crypto_key or self._mem_conn is None:
            return
        meta = load_meta(self.db_path)
        if not meta.get("encryption") or meta.get("_meta_error"):
            return
        plaintext = self.export_bytes()
        aad = self._get_aad(meta)
        blob = encrypt_bytes(plaintext, self.crypto_key, aad=aad)
        _atomic_write_bytes(enc_path(self.db_path), blob, restrict_mode=True)

    def load_encrypted_bytes(self, plaintext_bytes: bytes):
        """Replace the live in-memory database content after a cloud download."""
        if self._mem_conn is not None:
            with self._conn_lock:
                try:
                    self._mem_conn.close()
                except Exception:
                    pass
                conn = sqlite3.connect(":memory:", check_same_thread=False)
                conn.deserialize(plaintext_bytes)
                conn.execute("PRAGMA foreign_keys = ON")
                self._mem_conn = conn
                self.in_memory = True
                self._settings_cache.clear()
            self.persist_encrypted()
        else:
            _atomic_write_bytes(self.db_path, plaintext_bytes, restrict_mode=True)
            self._settings_cache.clear()

    def switch_to_memory(self, crypto_key: bytes, plaintext_bytes: bytes):
        """Transition an open file-backed Database to encrypted in-memory mode."""
        with self._conn_lock:
            if self._mem_conn is not None:
                try:
                    self._mem_conn.close()
                except Exception:
                    pass
            conn = sqlite3.connect(":memory:", check_same_thread=False)
            conn.deserialize(plaintext_bytes)
            conn.execute("PRAGMA foreign_keys = ON")
            self._mem_conn = conn
            self.in_memory = True
            self.crypto_key = crypto_key

    def switch_to_file(self, plaintext_bytes: bytes):
        """Transition an encrypted in-memory Database back to an unencrypted file."""
        with self._conn_lock:
            _atomic_write_bytes(self.db_path, plaintext_bytes, restrict_mode=True)
            if self._mem_conn is not None:
                try:
                    self._mem_conn.close()
                except Exception:
                    pass
                self._mem_conn = None
            self.in_memory = False
            self.crypto_key = None

    def close(self):
        with self._conn_lock:
            if self._mem_conn is not None:
                try:
                    self.persist_encrypted()
                except Exception:
                    pass
                try:
                    self._mem_conn.close()
                except Exception:
                    pass
                self._mem_conn = None

    def get_setting(self, key: str, default=None) -> str:
        if key in self._settings_cache:
            return self._settings_cache[key]
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT value FROM settings WHERE key=?", (key,))
            row = cursor.fetchone()
            value = row[0] if row else default
            self._settings_cache[key] = value
            return value

    def set_setting(self, key: str, value: str):
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                (key, value)
            )
            conn.commit()
            self._settings_cache[key] = value

    def get_base_currency(self) -> str:
        return self.get_setting("base_currency", "HKD")

    def set_base_currency(self, currency: str):
        self.set_setting("base_currency", currency)

    def get_currencies(self) -> List[str]:
        raw = self.get_setting("currencies", "")
        if raw:
            curs = [c.strip().upper() for c in raw.split(",") if c.strip()]
            if curs:
                return curs
        defaults = self.converter.get_supported_currencies()
        self.set_setting("currencies", ",".join(defaults))
        return list(defaults)

    def add_currency(self, code: str):
        cur = (code or "").strip().upper()
        if not cur:
            return
        curs = self.get_currencies()
        if cur not in curs:
            curs.append(cur)
            self.set_setting("currencies", ",".join(curs))

    def remove_currency(self, code: str):
        cur = (code or "").strip().upper()
        curs = [c for c in self.get_currencies() if c != cur]
        self.set_setting("currencies", ",".join(curs))

    def clear_all(self):
        """Remove all user data while keeping app settings."""
        with self._connect() as conn:
            cursor = conn.cursor()
            for tbl in ("transactions", "accounts", "debts", "net_worth_history",
                        "earmarked_funds", "budget_forecast", "notes"):
                cursor.execute(f"DELETE FROM {tbl}")
            cursor.execute("DELETE FROM categories")
            conn.commit()
            self._init_default_categories(conn)

    # ----- Budget: available-asset account selection -----
    def get_budget_account_ids(self):
        raw = self.get_setting("budget_account_ids")
        if raw is None:
            return None
        try:
            return set(int(x) for x in raw.split(",") if x.strip())
        except Exception:
            return set()

    def set_budget_account_ids(self, ids):
        self.set_setting("budget_account_ids", ",".join(str(i) for i in ids))

    # ----- Budget: earmarked funds -----
    def get_funds(self):
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute("SELECT * FROM earmarked_funds ORDER BY id")
            out = []
            for r in cur.fetchall():
                cats = [int(x) for x in (r["categories"] or "").split(",") if x.strip()]
                out.append({
                    "id": r["id"], "name": r["name"],
                    "amount": r["amount"], "categories": cats,
                })
            return out

    def add_fund(self, name, amount, category_ids):
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO earmarked_funds (name, amount, categories) VALUES (?, ?, ?)",
                (name, amount, ",".join(str(c) for c in category_ids))
            )
            conn.commit()
            return cur.lastrowid

    def update_fund(self, fid, name, amount, category_ids):
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE earmarked_funds SET name=?, amount=?, categories=? WHERE id=?",
                (name, amount, ",".join(str(c) for c in category_ids), fid)
            )
            conn.commit()

    def delete_fund(self, fid):
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM earmarked_funds WHERE id=?", (fid,))
            conn.commit()

    # ----- Budget: manual forecast overrides -----
    def get_forecast(self):
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute("SELECT * FROM budget_forecast")
            out = {}
            for r in cur.fetchall():
                out[r["month"]] = {
                    "assets": r["assets"], "liabilities": r["liabilities"],
                    "income": r["income"], "expense": r["expense"],
                }
            return out

    def set_forecast_cell(self, month, field, value):
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT assets, liabilities, income, expense FROM budget_forecast WHERE month=?",
                (month,)
            )
            row = cur.fetchone()
            if row is None:
                data = {"assets": None, "liabilities": None, "income": None, "expense": None}
            else:
                data = {"assets": row[0], "liabilities": row[1],
                        "income": row[2], "expense": row[3]}
            data[field] = value
            cur.execute(
                "INSERT OR REPLACE INTO budget_forecast "
                "(month, assets, liabilities, income, expense) VALUES (?, ?, ?, ?, ?)",
                (month, data["assets"], data["liabilities"],
                 data["income"], data["expense"])
            )
            conn.commit()

    def delete_forecast(self, month):
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM budget_forecast WHERE month=?", (month,))
            conn.commit()

    # ----- Notes -----
    def get_notes(self):
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute("SELECT * FROM notes ORDER BY updated_at DESC")
            return [dict(row) for row in cur.fetchall()]

    def add_note(self, content: str) -> int:
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute("INSERT INTO notes (content) VALUES (?)", (content,))
            conn.commit()
            return cur.lastrowid

    def update_note(self, note_id: int, content: str):
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE notes SET content=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (content, note_id)
            )
            conn.commit()

    def delete_note(self, note_id: int):
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM notes WHERE id=?", (note_id,))
            conn.commit()

    # ----- Net Worth History -----
    def upsert_net_worth(self, date_str: str, assets: float, liabilities: float):
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT OR REPLACE INTO net_worth_history (date, assets, liabilities) VALUES (?, ?, ?)",
                (date_str, assets, liabilities)
            )
            conn.commit()

    def upsert_net_worth_if_missing(self, date_str: str, assets: float, liabilities: float):
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM net_worth_history WHERE date=?", (date_str,))
            if cursor.fetchone() is None:
                cursor.execute(
                    "INSERT INTO net_worth_history (date, assets, liabilities) VALUES (?, ?, ?)",
                    (date_str, assets, liabilities)
                )
                conn.commit()

    def get_net_worth_history(self) -> List[Dict]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM net_worth_history ORDER BY date")
            return [dict(row) for row in cursor.fetchall()]

    def get_latest_net_worth_before(self, date_str: str) -> Optional[Dict]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM net_worth_history WHERE date < ? ORDER BY date DESC LIMIT 1",
                (date_str,)
            )
            row = cursor.fetchone()
            return dict(row) if row else None

    # ----- Schema Initialization -----
    def init_db(self):
        with self._connect() as conn:
            cursor = conn.cursor()

            for _t in ("investments", "investment_platforms", "investment_monthly"):
                try:
                    cursor.execute(f"DROP TABLE IF EXISTS {_t}")
                except sqlite3.OperationalError:
                    pass

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    currency TEXT DEFAULT 'CNY',
                    balance REAL DEFAULT 0,
                    account_type TEXT DEFAULT 'cash',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            try:
                cursor.execute("ALTER TABLE accounts ADD COLUMN notes TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS categories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    type TEXT DEFAULT 'expense',
                    icon TEXT DEFAULT '',
                    color TEXT DEFAULT '#4CAF50'
                )
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER,
                    category_id INTEGER,
                    amount REAL DEFAULT 0,
                    type TEXT DEFAULT 'expense',
                    description TEXT DEFAULT '',
                    date DATE DEFAULT CURRENT_DATE,
                    currency TEXT DEFAULT '',
                    exchange_rate REAL DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (account_id) REFERENCES accounts(id),
                    FOREIGN KEY (category_id) REFERENCES categories(id)
                )
            """)
            for alter_sql in (
                "ALTER TABLE transactions ADD COLUMN currency TEXT DEFAULT ''",
                "ALTER TABLE transactions ADD COLUMN exchange_rate REAL DEFAULT 0",
                "ALTER TABLE transactions ADD COLUMN account_delta REAL DEFAULT 0",
            ):
                try:
                    cursor.execute(alter_sql)
                except sqlite3.OperationalError:
                    pass

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS debts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    type TEXT DEFAULT 'loan',
                    total_amount REAL DEFAULT 0,
                    paid_amount REAL DEFAULT 0,
                    interest_rate REAL DEFAULT 0,
                    currency TEXT DEFAULT 'CNY',
                    start_date DATE DEFAULT CURRENT_DATE,
                    due_date DATE DEFAULT CURRENT_DATE,
                    completed INTEGER DEFAULT 0,
                    debtor TEXT DEFAULT 'me',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            for alter_sql in (
                "ALTER TABLE debts ADD COLUMN completed INTEGER DEFAULT 0",
                "ALTER TABLE debts ADD COLUMN debtor TEXT DEFAULT 'me'",
                "ALTER TABLE debts ADD COLUMN note TEXT DEFAULT ''",
            ):
                try:
                    cursor.execute(alter_sql)
                except sqlite3.OperationalError:
                    pass

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS net_worth_history (
                    date TEXT PRIMARY KEY,
                    assets REAL DEFAULT 0,
                    liabilities REAL DEFAULT 0
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS earmarked_funds (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    amount REAL DEFAULT 0,
                    categories TEXT DEFAULT ''
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS budget_forecast (
                    month TEXT PRIMARY KEY,
                    assets REAL,
                    liabilities REAL,
                    income REAL,
                    expense REAL
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    content TEXT DEFAULT '',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            conn.commit()
            self._init_default_categories(conn)
            self._rename_legacy_categories(conn)

    def _rename_legacy_categories(self, conn):
        rename_map = {
            "工资": "Salary",
            "奖金": "Bonus",
            "投资收益": "Investment Income",
            "其他收入": "Other Income",
            "餐饮": "Food & Dining",
            "交通": "Transportation",
            "购物": "Shopping",
            "住房": "Housing",
            "娱乐": "Entertainment",
            "医疗": "Healthcare",
            "教育": "Education",
            "其他支出": "Other Expense",
        }
        cursor = conn.cursor()
        for old_name, new_name in rename_map.items():
            cursor.execute(
                "UPDATE categories SET name = ? WHERE name = ?",
                (new_name, old_name)
            )
        conn.commit()

    def _init_default_categories(self, conn):
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM categories")
        if cursor.fetchone()[0] > 0:
            cursor.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('categories_seeded', '1')"
            )
            conn.commit()
            return
        cursor.execute("SELECT value FROM settings WHERE key='categories_seeded'")
        row = cursor.fetchone()
        if row and row[0] == "1":
            return
        default_categories = [
            ("Salary", "income", "💰", "#4CAF50"),
            ("Bonus", "income", "🎁", "#8BC34A"),
            ("Investment Income", "income", "📈", "#00BCD4"),
            ("Other Income", "income", "💵", "#009688"),
            ("Food & Dining", "expense", "🍜", "#FF5722"),
            ("Transportation", "expense", "🚗", "#FF9800"),
            ("Shopping", "expense", "🛒", "#E91E63"),
            ("Housing", "expense", "🏠", "#9C27B0"),
            ("Entertainment", "expense", "🎮", "#673AB7"),
            ("Healthcare", "expense", "🏥", "#F44336"),
            ("Education", "expense", "📚", "#3F51B5"),
            ("Other Expense", "expense", "💸", "#795548"),
        ]
        cursor.executemany(
            "INSERT INTO categories (name, type, icon, color) VALUES (?, ?, ?, ?)",
            default_categories
        )
        cursor.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('categories_seeded', '1')"
        )
        conn.commit()

    # ----- Accounts -----
    def get_accounts(self) -> List[Account]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM accounts ORDER BY created_at DESC")
            return [Account(**dict(row)) for row in cursor.fetchall()]

    def add_account(self, account: Account) -> int:
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO accounts (name, currency, balance, account_type, notes) VALUES (?, ?, ?, ?, ?)",
                (account.name, account.currency, account.balance, account.account_type, account.notes)
            )
            conn.commit()
            return cursor.lastrowid

    def update_account(self, account: Account):
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE accounts SET name=?, currency=?, balance=?, account_type=?, notes=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (account.name, account.currency, account.balance, account.account_type, account.notes, account.id)
            )
            conn.commit()

    def transfer_between_accounts(self, from_id: int, to_id: int, amount: float):
        if from_id == to_id:
            raise ValueError("Source and destination accounts must be different")
        if not isinstance(amount, (int, float)) or not math.isfinite(amount) or amount <= 0:
            raise ValueError("Transfer amount must be a positive number")
        with self._connect(write=True) as conn:
            cursor = conn.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            cursor.execute(
                "SELECT id, balance, currency FROM accounts WHERE id IN (?, ?)",
                (from_id, to_id)
            )
            rows = {r[0]: r for r in cursor.fetchall()}
            if from_id not in rows or to_id not in rows:
                raise ValueError("Account not found")
            if rows[from_id][2] != rows[to_id][2]:
                raise ValueError("Currency mismatch")
            if rows[from_id][1] < amount:
                raise ValueError("Insufficient funds")
            cursor.execute(
                "UPDATE accounts SET balance = balance - ?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (amount, from_id)
            )
            cursor.execute(
                "UPDATE accounts SET balance = balance + ?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (amount, to_id)
            )
            conn.commit()

    def delete_account(self, account_id: int):
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM accounts WHERE id=?", (account_id,))
            conn.commit()

    # ----- Categories -----
    def get_categories(self, type_filter: str = None) -> List[Category]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            if type_filter:
                cursor.execute("SELECT * FROM categories WHERE type=? ORDER BY id", (type_filter,))
            else:
                cursor.execute("SELECT * FROM categories ORDER BY type, id")
            return [Category(**dict(row)) for row in cursor.fetchall()]

    def get_category_by_id(self, category_id: int) -> Optional[Category]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM categories WHERE id=?", (category_id,))
            row = cursor.fetchone()
            return Category(**dict(row)) if row else None

    def add_category(self, category: Category) -> int:
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO categories (name, type, icon, color) VALUES (?, ?, ?, ?)",
                (category.name, category.type, category.icon, category.color)
            )
            conn.commit()
            return cursor.lastrowid

    def delete_category(self, category_id: int):
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM categories WHERE id=?", (category_id,))
            conn.commit()

    def update_category(self, category: Category):
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE categories SET name=?, type=?, icon=?, color=? WHERE id=?",
                (category.name, category.type, category.icon, category.color, category.id)
            )
            conn.commit()

    # ----- Transactions -----
    def get_transaction_years(self) -> List[int]:
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT DISTINCT substr(date, 1, 4) FROM transactions WHERE date IS NOT NULL AND date != ''")
            years = [int(r[0]) for r in cursor.fetchall() if r[0] and r[0].isdigit()]
            if not years:
                years = [datetime.datetime.now().year]
            return sorted(years)

    def get_transactions(self, account_id: int = None, start_date: str = None, end_date: str = None) -> List[Dict]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            query = """
                SELECT t.*, c.name as category_name, c.icon as category_icon, c.color as category_color,
                       a.name as account_name, a.currency as account_currency
                FROM transactions t
                LEFT JOIN categories c ON t.category_id = c.id
                LEFT JOIN accounts a ON t.account_id = a.id
                WHERE 1=1
            """
            params = []
            if account_id:
                query += " AND t.account_id=?"
                params.append(account_id)
            if start_date:
                query += " AND t.date>=?"
                params.append(start_date)
            if end_date:
                query += " AND t.date<=?"
                params.append(end_date)
            query += " ORDER BY t.date DESC, t.created_at DESC"
            cursor.execute(query, params)
            base = self.get_base_currency()
            rows = []
            for row in cursor.fetchall():
                d = dict(row)
                acc_cur = d.get("account_currency") or base
                cur = d.get("currency") or acc_cur
                d["currency"] = cur
                rate = d.get("exchange_rate")
                if not rate:
                    rate = self.converter.get_rate(cur, base)
                d["exchange_rate"] = rate
                d["base_amount"] = float(d.get("amount") or 0) * float(rate or 1)
                rows.append(d)
            return rows

    def _normalize_fk_id(self, value):
        return value if value else None

    def _compute_account_delta(self, cursor, account_id, amount: float, currency: str) -> float:
        acc_cur = self.get_base_currency()
        if account_id:
            cursor.execute("SELECT currency FROM accounts WHERE id=?", (account_id,))
            r = cursor.fetchone()
            if r:
                acc_cur = r[0]
        return self.converter.convert(amount, currency or acc_cur, acc_cur)

    def _tx_signed_delta(self, tx_type: str, delta: float) -> float:
        return delta if tx_type == "income" else -delta

    def add_transaction(self, transaction: Transaction) -> int:
        with self._connect(write=True) as conn:
            cursor = conn.cursor()
            acc_id = self._normalize_fk_id(transaction.account_id)
            cat_id = self._normalize_fk_id(transaction.category_id)
            acc_cur = self.get_base_currency()
            if acc_id:
                cursor.execute("SELECT currency FROM accounts WHERE id=?", (acc_id,))
                r = cursor.fetchone()
                if r:
                    acc_cur = r[0]
            cur = transaction.currency or acc_cur
            rate = transaction.exchange_rate or self.converter.get_rate(cur, self.get_base_currency())
            delta = self.converter.convert(transaction.amount, cur, acc_cur)
            cursor.execute(
                """INSERT INTO transactions (account_id, category_id, amount, type, description, date, currency, exchange_rate, account_delta)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (acc_id, cat_id, transaction.amount,
                 transaction.type, transaction.description, transaction.date, cur, rate, delta)
            )
            if acc_id:
                signed = self._tx_signed_delta(transaction.type, delta)
                cursor.execute(
                    "UPDATE accounts SET balance = balance + ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (signed, acc_id)
                )
            conn.commit()
            return cursor.lastrowid

    def update_transaction(self, transaction: Transaction):
        with self._connect(write=True) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM transactions WHERE id=?", (transaction.id,))
            old_row = cursor.fetchone()
            if old_row:
                old_tx = dict(old_row)
                old_acc_id = self._normalize_fk_id(old_tx.get("account_id"))
                if old_acc_id:
                    old_delta = old_tx.get("account_delta")
                    if old_delta is None or old_delta == 0:
                        old_delta = self._compute_account_delta(
                            cursor, old_acc_id, old_tx.get("amount", 0), old_tx.get("currency", "")
                        )
                    old_signed = self._tx_signed_delta(old_tx.get("type", "expense"), old_delta)
                    cursor.execute(
                        "UPDATE accounts SET balance = balance - ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (old_signed, old_acc_id)
                    )

            acc_id = self._normalize_fk_id(transaction.account_id)
            cat_id = self._normalize_fk_id(transaction.category_id)
            acc_cur = self.get_base_currency()
            if acc_id:
                cursor.execute("SELECT currency FROM accounts WHERE id=?", (acc_id,))
                r = cursor.fetchone()
                if r:
                    acc_cur = r[0]
            cur = transaction.currency or acc_cur
            rate = transaction.exchange_rate or self.converter.get_rate(cur, self.get_base_currency())
            new_delta = self.converter.convert(transaction.amount, cur, acc_cur)
            cursor.execute(
                """UPDATE transactions SET account_id=?, category_id=?, amount=?, type=?, description=?, date=?, currency=?, exchange_rate=?, account_delta=?
                   WHERE id=?""",
                (acc_id, cat_id, transaction.amount,
                 transaction.type, transaction.description, transaction.date, cur, rate, new_delta, transaction.id)
            )
            if acc_id:
                new_signed = self._tx_signed_delta(transaction.type, new_delta)
                cursor.execute(
                    "UPDATE accounts SET balance = balance + ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (new_signed, acc_id)
                )
            conn.commit()

    def delete_transaction(self, transaction_id: int):
        with self._connect(write=True) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM transactions WHERE id=?", (transaction_id,))
            row = cursor.fetchone()
            if row:
                transaction = dict(row)
                acc_id = self._normalize_fk_id(transaction.get("account_id"))
                if acc_id:
                    delta = transaction.get("account_delta")
                    if delta is None or delta == 0:
                        delta = self._compute_account_delta(
                            cursor, acc_id, transaction.get("amount", 0), transaction.get("currency", "")
                        )
                    signed = self._tx_signed_delta(transaction.get("type", "expense"), delta)
                    cursor.execute(
                        "UPDATE accounts SET balance = balance - ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (signed, acc_id)
                    )
                cursor.execute("DELETE FROM transactions WHERE id=?", (transaction_id,))
                conn.commit()

    # ----- Debts -----
    def get_debts(self) -> List[Debt]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM debts ORDER BY completed ASC, due_date ASC")
            debts = []
            for row in cursor.fetchall():
                data = dict(row)
                data.pop("type", None)
                debts.append(Debt(**data))
            return debts

    def add_debt(self, debt: Debt) -> int:
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """INSERT INTO debts (name, total_amount, paid_amount, interest_rate, currency, start_date, due_date, completed, debtor, note)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (debt.name, debt.total_amount, debt.paid_amount,
                 debt.interest_rate, debt.currency, debt.start_date, debt.due_date,
                 1 if debt.completed else 0, debt.debtor or "me", debt.note or "")
            )
            conn.commit()
            return cursor.lastrowid

    def update_debt(self, debt: Debt):
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """UPDATE debts SET name=?, total_amount=?, paid_amount=?,
                   interest_rate=?, currency=?, start_date=?, due_date=?, completed=?, debtor=?, note=? WHERE id=?""",
                (debt.name, debt.total_amount, debt.paid_amount,
                 debt.interest_rate, debt.currency, debt.start_date, debt.due_date,
                 1 if debt.completed else 0, debt.debtor or "me", debt.note or "", debt.id)
            )
            conn.commit()

    def delete_debt(self, debt_id: int):
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM debts WHERE id=?", (debt_id,))
            conn.commit()

    # ----- Summaries & Stats -----
    def get_monthly_summary(self, year: int, month: int) -> Dict[str, float]:
        with self._connect() as conn:
            cursor = conn.cursor()
            date_pattern = f"{year}-{month:02d}%"
            cursor.execute(
                "SELECT COALESCE(SUM(amount * COALESCE(exchange_rate, 1.0)), 0) FROM transactions WHERE type='income' AND date LIKE ?",
                (date_pattern,)
            )
            income = cursor.fetchone()[0]
            cursor.execute(
                "SELECT COALESCE(SUM(amount * COALESCE(exchange_rate, 1.0)), 0) FROM transactions WHERE type='expense' AND date LIKE ?",
                (date_pattern,)
            )
            expense = cursor.fetchone()[0]
            return {"income": income, "expense": expense, "net": income - expense}

    def get_monthly_summary_map(self, start_date: str, end_date: str) -> Dict[str, Dict[str, Any]]:
        """Fetch monthly income, expense, and row counts in a single SQL query."""
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                """SELECT substr(date, 1, 7) AS ym,
                          SUM(CASE WHEN type='income' THEN amount * COALESCE(exchange_rate, 1.0) ELSE 0 END) AS inc,
                          SUM(CASE WHEN type='expense' THEN amount * COALESCE(exchange_rate, 1.0) ELSE 0 END) AS exp,
                          COUNT(*) AS cnt
                   FROM transactions
                   WHERE date BETWEEN ? AND ?
                   GROUP BY ym""",
                (start_date, end_date),
            )
            out: Dict[str, Dict[str, Any]] = {}
            for ym, inc, exp, cnt in cur.fetchall():
                if ym:
                    out[ym] = {
                        "income": float(inc or 0.0),
                        "expense": float(exp or 0.0),
                        "count": int(cnt or 0),
                    }
            return out

    def get_month_transaction_count(self, year: int, month: int) -> int:
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT COUNT(*) FROM transactions WHERE date LIKE ?",
                (f"{year}-{month:02d}%",)
            )
            return int(cur.fetchone()[0])

    def get_category_stats(self, start_date: str, end_date: str, type_filter: str = "expense") -> List[Dict]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                """SELECT c.name, c.color, c.icon, SUM(t.amount * COALESCE(t.exchange_rate, 1.0)) as total
                   FROM transactions t
                   JOIN categories c ON t.category_id = c.id
                   WHERE t.date BETWEEN ? AND ? AND t.type = ?
                   GROUP BY c.id
                   ORDER BY total DESC""",
                (start_date, end_date, type_filter)
            )
            return [dict(row) for row in cursor.fetchall()]

    def get_total_balance(self) -> Dict[str, float]:
        with self._connect() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COALESCE(SUM(balance), 0) FROM accounts")
            total = cursor.fetchone()[0]
            return {"total": total}


# ==========================================================================
# Google Drive Sync (Encrypted DB Only)
# ==========================================================================

SCOPES = ["https://www.googleapis.com/auth/drive.file"]
ENC_NAME = "finance.db.enc"
META_NAME = "finance.db.meta"

_HERE = os.path.dirname(os.path.abspath(__file__))


def _app_data_dir() -> str:
    """Return a user-private application data directory for OAuth tokens and sync state."""
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        path = os.path.join(base, "PersonalFinanceManager")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
        path = os.path.join(base, "personal-finance-manager")
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
        return path
    except Exception:
        return _HERE


_DATA_DIR = _app_data_dir()
CLIENT_SECRET_PATH = (
    os.path.join(_DATA_DIR, "client_secret.json")
    if os.path.exists(os.path.join(_DATA_DIR, "client_secret.json"))
    else os.path.join(_HERE, "client_secret.json")
)
TOKEN_PATH = os.path.join(_DATA_DIR, "drive_token.json")
STATE_PATH = os.path.join(_DATA_DIR, "drive_state.json")
_KEYRING_SERVICE = "PersonalFinanceManager"
_KEYRING_USER = "google_drive_oauth_token"


def _has_keyring() -> bool:
    return importlib.util.find_spec("keyring") is not None


def _write_token_json(token_json: str):
    if _has_keyring():
        try:
            import keyring
            keyring.set_password(_KEYRING_SERVICE, _KEYRING_USER, token_json)
            if os.path.exists(TOKEN_PATH):
                secure_delete(TOKEN_PATH)
            return
        except Exception:
            pass
    _atomic_write_bytes(TOKEN_PATH, token_json.encode("utf-8"), restrict_mode=True)


def _read_token_json() -> Optional[str]:
    if _has_keyring():
        try:
            import keyring
            val = keyring.get_password(_KEYRING_SERVICE, _KEYRING_USER)
            if val:
                return val
        except Exception:
            pass
    if os.path.exists(TOKEN_PATH):
        try:
            with open(TOKEN_PATH, "r", encoding="utf-8") as f:
                return f.read()
        except Exception:
            return None
    return None

_GOOGLE_PACKAGES = ("googleapiclient", "google_auth_oauthlib", "google.auth")
_HAS_GOOGLE = None
_SERVICE = None


def _has_google() -> bool:
    global _HAS_GOOGLE
    if _HAS_GOOGLE is None:
        _HAS_GOOGLE = all(
            importlib.util.find_spec(pkg) is not None
            for pkg in _GOOGLE_PACKAGES
        )
    return _HAS_GOOGLE


def _load_state() -> dict:
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def _save_state(state: dict):
    _atomic_write_bytes(STATE_PATH, json.dumps(state).encode("utf-8"), restrict_mode=True)


def get_last_synced_at() -> str | None:
    return _load_state().get("last_synced_at")


def set_last_synced_at(iso: str | None):
    state = _load_state()
    state["last_synced_at"] = iso
    _save_state(state)


def _parse_iso_utc(iso: str) -> datetime.datetime:
    s = str(iso).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def iso_to_epoch(iso: str | None) -> float:
    if not iso:
        return 0.0
    try:
        return _parse_iso_utc(iso).timestamp()
    except Exception:
        return 0.0


def format_local_time(iso: str | None) -> str:
    """Convert an ISO UTC timestamp to the local system timezone for display."""
    if not iso:
        return ""
    try:
        local_dt = _parse_iso_utc(iso).astimezone()
        offset = local_dt.utcoffset()
        if offset is not None:
            total_min = int(offset.total_seconds() // 60)
            sign = "+" if total_min >= 0 else "-"
            hh, mm = divmod(abs(total_min), 60)
            tz_str = f"UTC{sign}{hh}" if mm == 0 else f"UTC{sign}{hh}:{mm:02d}"
            return f"{local_dt.strftime('%Y-%m-%d %H:%M:%S')} ({tz_str})"
        return local_dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(iso)


def is_client_configured() -> bool:
    return os.path.exists(CLIENT_SECRET_PATH)


def is_available() -> bool:
    """True if the Google API libraries are importable."""
    return _has_google()


def is_authenticated() -> bool:
    if not _has_google():
        return False
    raw = _read_token_json()
    if not raw:
        return False
    try:
        data = json.loads(raw)
    except Exception:
        return False
    if not data.get("token") and not data.get("refresh_token"):
        return False
    if data.get("refresh_token"):
        return True
    expiry = data.get("expiry")
    if not expiry:
        return True
    try:
        exp = _parse_iso_utc(str(expiry))
        return exp > datetime.datetime.now(datetime.timezone.utc)
    except Exception:
        return False


def _clear_token():
    global _SERVICE
    _SERVICE = None
    if _has_keyring():
        try:
            import keyring
            keyring.delete_password(_KEYRING_SERVICE, _KEYRING_USER)
        except Exception:
            pass
    if os.path.exists(TOKEN_PATH):
        try:
            secure_delete(TOKEN_PATH)
        except Exception:
            pass


def authenticate() -> bool:
    """Ensure a valid OAuth credential, refreshing or re-consenting if expired."""
    if not _has_google():
        raise RuntimeError(
            "Google API libraries are not installed. Run: pip install "
            "google-api-python-client google-auth-httplib2 google-auth-oauthlib"
        )
    if not is_client_configured():
        raise RuntimeError(
            "client_secret.json not found in the application directory. "
            "Create a Desktop OAuth client in Google Cloud and save it there."
        )

    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from google_auth_oauthlib.flow import InstalledAppFlow

    global _SERVICE
    _SERVICE = None

    creds = None
    try:
        raw = _read_token_json()
        if raw:
            creds = Credentials.from_authorized_user_info(json.loads(raw), SCOPES)
    except Exception:
        creds = None

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception:
            creds = None

    if creds is not None and not creds.valid:
        creds = None

    if creds is None:
        flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRET_PATH, SCOPES)
        creds = flow.run_local_server(port=0)
    _write_token_json(creds.to_json())
    return True


def _get_service():
    global _SERVICE
    if _SERVICE is not None:
        return _SERVICE
    if not _has_google():
        raise RuntimeError("Google API libraries are not installed.")

    from googleapiclient.discovery import build
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request

    raw = _read_token_json()
    if not raw:
        authenticate()
        raw = _read_token_json()
    creds = Credentials.from_authorized_user_info(json.loads(raw), SCOPES)
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _write_token_json(creds.to_json())
        except Exception:
            authenticate()
            raw = _read_token_json()
            creds = Credentials.from_authorized_user_info(json.loads(raw), SCOPES)
    if not creds.valid:
        authenticate()
        raw = _read_token_json()
        creds = Credentials.from_authorized_user_info(json.loads(raw), SCOPES)
    _SERVICE = build("drive", "v3", credentials=creds)
    return _SERVICE


def _clean_snapshot(db_path: str, snapshot_path: str):
    """Export a consistent copy of the database using SQLite's safe backup API."""
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(snapshot_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _upload_file(service, local_path: str, name: str, file_id: str | None) -> str:
    from googleapiclient.http import MediaFileUpload

    media = MediaFileUpload(local_path, mimetype="application/octet-stream")
    if file_id:
        service.files().update(fileId=file_id, media_body=media).execute()
        return file_id
    file = service.files().create(
        body={"name": name}, media_body=media, fields="id"
    ).execute()
    return file.get("id")


def _download_file(service, file_id: str, local_path: str):
    from googleapiclient.http import MediaIoBaseDownload

    request = service.files().get_media(fileId=file_id)
    with io.FileIO(local_path, "wb") as fh:
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()


def remote_meta() -> dict | None:
    """Download and parse the remote ``finance.db.meta``. Returns None if absent."""
    state = _load_state()
    meta_id = state.get("meta_file_id")
    if not meta_id:
        service = _get_service()
        resp = service.files().list(
            q=f"name='{META_NAME}' and trashed=false",
            spaces="drive", fields="files(id)", pageSize=1
        ).execute()
        files = resp.get("files", [])
        if not files:
            return None
        meta_id = files[0]["id"]
        state["meta_file_id"] = meta_id
        _save_state(state)

    tmp = STATE_PATH + ".meta.tmp"
    try:
        _download_file(_get_service(), meta_id, tmp)
        with open(tmp, "r", encoding="utf-8") as f:
            return json.load(f)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass


def upload(db, device: str | None = None) -> str:
    """Encrypt the current DB in memory (no plaintext temp file) and upload both files to Drive."""
    if not db.crypto_key:
        raise RuntimeError("Please enable database encryption in Settings before uploading to Google Drive.")
    if not is_authenticated():
        authenticate()
    service = _get_service()

    db_path = db.db_path
    enc_file = enc_path(db_path)
    meta_file = meta_path(db_path)

    plaintext = db.export_bytes()
    meta = load_meta(db_path)
    if meta.get("_meta_error"):
        raise RuntimeError(meta["_meta_error"])
    aad = db._get_aad(meta) if hasattr(db, "_get_aad") else None
    blob = encrypt_bytes(plaintext, db.crypto_key, aad=aad)
    _atomic_write_bytes(enc_file, blob, restrict_mode=True)

    updated_at = utc_now_iso()
    meta = update_meta_sync_info(
        meta, updated_at=updated_at,
        device=device or device_name(), ciphertext_data=blob
    )
    save_meta(db_path, meta)

    state = _load_state()
    state["enc_file_id"] = _upload_file(service, enc_file, ENC_NAME, state.get("enc_file_id"))
    state["meta_file_id"] = _upload_file(service, meta_file, META_NAME, state.get("meta_file_id"))
    state["last_synced_at"] = updated_at
    _save_state(state)
    return updated_at


def download(db) -> dict:
    """Download remote ciphertext, decrypt in memory, verify integrity, and load into DB."""
    if not db.crypto_key:
        raise RuntimeError("Please enable database encryption in Settings before downloading from Google Drive.")
    if not is_authenticated():
        authenticate()
    service = _get_service()

    state = _load_state()
    enc_id = state.get("enc_file_id")
    meta_id = state.get("meta_file_id")
    if not enc_id or not meta_id:
        for name, key in ((ENC_NAME, "enc_file_id"), (META_NAME, "meta_file_id")):
            resp = service.files().list(
                q=f"name='{name}' and trashed=false",
                spaces="drive", fields="files(id)", pageSize=1
            ).execute()
            files = resp.get("files", [])
            if files:
                state[key] = files[0]["id"]
        _save_state(state)
        enc_id = state.get("enc_file_id")
        meta_id = state.get("meta_file_id")
    if not enc_id or not meta_id:
        raise RuntimeError("No synced database found on Google Drive yet. Upload first.")

    tmp_enc = STATE_PATH + ".enc.tmp"
    tmp_meta = STATE_PATH + ".meta.dl.tmp"
    try:
        _download_file(service, enc_id, tmp_enc)
        _download_file(service, meta_id, tmp_meta)
        with open(tmp_meta, "r", encoding="utf-8") as f:
            meta = json.load(f)

        aad = _build_aad(meta.get("salt", ""), meta.get("schema_version", SCHEMA_VERSION)) if meta.get("aad_version") == AAD_VERSION else None
        if not check_verifier(db.crypto_key, meta.get("verifier", ""), aad=aad):
            raise ValueError(
                "Decryption failed: the master password on this device does not "
                "match the one used to encrypt the cloud copy (or the file is corrupt)."
            )

        with open(tmp_enc, "rb") as f:
            blob = f.read()
        expected_sha = meta.get("enc_sha256")
        if expected_sha and ciphertext_sha256(blob) != expected_sha:
            raise ValueError("Cloud backup integrity check failed (SHA-256 mismatch).")

        plaintext = decrypt_bytes(blob, db.crypto_key, aad=aad)
        save_meta(db.db_path, meta)
        db.load_encrypted_bytes(plaintext)

        state = _load_state()
        state["last_synced_at"] = meta.get("updated_at")
        _save_state(state)
        return meta
    finally:
        if os.path.exists(tmp_enc):
            secure_delete(tmp_enc)
        if os.path.exists(tmp_meta):
            try:
                os.remove(tmp_meta)
            except Exception:
                pass