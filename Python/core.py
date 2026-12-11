"""Core backend services: encryption, currency conversion, SQLite database, and Google Drive sync."""

import base64
import datetime
import gc
import hashlib
import importlib.util
import io
import json
import os
import shutil
import socket
import sqlite3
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


def encrypt_bytes(data: bytes, key: bytes) -> bytes:
    nonce = os.urandom(_NONCE_LEN)
    ct = AESGCM(key).encrypt(nonce, data, None)
    return nonce + ct


def decrypt_bytes(blob: bytes, key: bytes) -> bytes:
    nonce, ct = blob[:_NONCE_LEN], blob[_NONCE_LEN:]
    return AESGCM(key).decrypt(nonce, ct, None)


def encrypt_file(src_path: str, dst_path: str, key: bytes):
    with open(src_path, "rb") as f:
        data = f.read()
    blob = encrypt_bytes(data, key)
    with open(dst_path, "wb") as f:
        f.write(blob)


def decrypt_file(src_path: str, dst_path: str, key: bytes):
    with open(src_path, "rb") as f:
        blob = f.read()
    data = decrypt_bytes(blob, key)
    with open(dst_path, "wb") as f:
        f.write(data)


def make_verifier(key: bytes) -> str:
    blob = encrypt_bytes(_VERIFIER_PLAINTEXT, key)
    return base64.b64encode(blob).decode("ascii")


def check_verifier(key: bytes, verifier_b64: str) -> bool:
    try:
        blob = base64.b64decode(verifier_b64)
        return decrypt_bytes(blob, key) == _VERIFIER_PLAINTEXT
    except Exception:
        return False


def meta_path(db_path: str) -> str:
    return db_path + ".meta"


def load_meta(db_path: str) -> dict:
    p = meta_path(db_path)
    if not os.path.exists(p):
        return {"encryption": False}
    try:
        with open(p, "r", encoding="utf-8") as f:
            meta = json.load(f)
        meta.setdefault("encryption", False)
        return meta
    except Exception:
        return {"encryption": False}


def save_meta(db_path: str, meta: dict):
    with open(meta_path(db_path), "w", encoding="utf-8") as f:
        json.dump(meta, f)


def enc_path(db_path: str) -> str:
    return db_path + ".enc"


def secure_delete(path: str, retries: int = 6):
    # Force GC so Windows SQLite connections release OS file locks before shred/delete.
    gc.collect()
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
                f.write(os.urandom(size))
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


def plaintext_md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def device_name() -> str:
    try:
        return socket.gethostname() or "PC"
    except Exception:
        return "PC"


def update_meta_sync_info(meta: dict, *, updated_at: str = None,
                          device: str = None, plaintext_data: bytes = None) -> dict:
    """Augment a meta dict with lightweight sync/audit fields."""
    meta = dict(meta)
    meta["schema_version"] = SCHEMA_VERSION
    meta["updated_at"] = updated_at if updated_at is not None else utc_now_iso()
    if device is not None:
        meta["device_name"] = device
    if plaintext_data is not None:
        meta["db_md5"] = plaintext_md5(plaintext_data)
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
        """Fetch rates only for the given currencies against the base currency."""
        for cur in set(currencies):
            if cur != base_currency:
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
    def __init__(self, db_path: str = "finance.db"):
        self.db_path = db_path
        self.crypto_key = None
        self.converter = CurrencyConverter()
        self.init_db()
        self._settings_cache = {}

    def get_setting(self, key: str, default=None) -> str:
        if key in self._settings_cache:
            return self._settings_cache[key]
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT value FROM settings WHERE key=?", (key,))
            row = cursor.fetchone()
            value = row[0] if row else default
            self._settings_cache[key] = value
            return value

    def set_setting(self, key: str, value: str):
        with sqlite3.connect(self.db_path) as conn:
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
        with sqlite3.connect(self.db_path) as conn:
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
        with sqlite3.connect(self.db_path) as conn:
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
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO earmarked_funds (name, amount, categories) VALUES (?, ?, ?)",
                (name, amount, ",".join(str(c) for c in category_ids))
            )
            conn.commit()
            return cur.lastrowid

    def update_fund(self, fid, name, amount, category_ids):
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE earmarked_funds SET name=?, amount=?, categories=? WHERE id=?",
                (name, amount, ",".join(str(c) for c in category_ids), fid)
            )
            conn.commit()

    def delete_fund(self, fid):
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM earmarked_funds WHERE id=?", (fid,))
            conn.commit()

    # ----- Budget: manual forecast overrides -----
    def get_forecast(self):
        with sqlite3.connect(self.db_path) as conn:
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
        with sqlite3.connect(self.db_path) as conn:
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
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM budget_forecast WHERE month=?", (month,))
            conn.commit()

    # ----- Notes -----
    def get_notes(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute("SELECT * FROM notes ORDER BY updated_at DESC")
            return [dict(row) for row in cur.fetchall()]

    def add_note(self, content: str) -> int:
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("INSERT INTO notes (content) VALUES (?)", (content,))
            conn.commit()
            return cur.lastrowid

    def update_note(self, note_id: int, content: str):
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE notes SET content=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (content, note_id)
            )
            conn.commit()

    def delete_note(self, note_id: int):
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM notes WHERE id=?", (note_id,))
            conn.commit()

    # ----- Net Worth History -----
    def upsert_net_worth(self, date_str: str, assets: float, liabilities: float):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT OR REPLACE INTO net_worth_history (date, assets, liabilities) VALUES (?, ?, ?)",
                (date_str, assets, liabilities)
            )
            conn.commit()

    def upsert_net_worth_if_missing(self, date_str: str, assets: float, liabilities: float):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM net_worth_history WHERE date=?", (date_str,))
            if cursor.fetchone() is None:
                cursor.execute(
                    "INSERT INTO net_worth_history (date, assets, liabilities) VALUES (?, ?, ?)",
                    (date_str, assets, liabilities)
                )
                conn.commit()

    def get_net_worth_history(self) -> List[Dict]:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM net_worth_history ORDER BY date")
            return [dict(row) for row in cursor.fetchall()]

    def get_latest_net_worth_before(self, date_str: str) -> Optional[Dict]:
        with sqlite3.connect(self.db_path) as conn:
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
        with sqlite3.connect(self.db_path) as conn:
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
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM accounts ORDER BY created_at DESC")
            return [Account(**dict(row)) for row in cursor.fetchall()]

    def add_account(self, account: Account) -> int:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO accounts (name, currency, balance, account_type, notes) VALUES (?, ?, ?, ?, ?)",
                (account.name, account.currency, account.balance, account.account_type, account.notes)
            )
            conn.commit()
            return cursor.lastrowid

    def update_account(self, account: Account):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE accounts SET name=?, currency=?, balance=?, account_type=?, notes=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (account.name, account.currency, account.balance, account.account_type, account.notes, account.id)
            )
            conn.commit()

    def transfer_between_accounts(self, from_id: int, to_id: int, amount: float):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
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
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM accounts WHERE id=?", (account_id,))
            conn.commit()

    # ----- Categories -----
    def get_categories(self, type_filter: str = None) -> List[Category]:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            if type_filter:
                cursor.execute("SELECT * FROM categories WHERE type=? ORDER BY id", (type_filter,))
            else:
                cursor.execute("SELECT * FROM categories ORDER BY type, id")
            return [Category(**dict(row)) for row in cursor.fetchall()]

    def get_category_by_id(self, category_id: int) -> Optional[Category]:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM categories WHERE id=?", (category_id,))
            row = cursor.fetchone()
            return Category(**dict(row)) if row else None

    def add_category(self, category: Category) -> int:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO categories (name, type, icon, color) VALUES (?, ?, ?, ?)",
                (category.name, category.type, category.icon, category.color)
            )
            conn.commit()
            return cursor.lastrowid

    def delete_category(self, category_id: int):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM categories WHERE id=?", (category_id,))
            conn.commit()

    def update_category(self, category: Category):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE categories SET name=?, type=?, icon=?, color=? WHERE id=?",
                (category.name, category.type, category.icon, category.color, category.id)
            )
            conn.commit()

    # ----- Transactions -----
    def get_transaction_years(self) -> List[int]:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT DISTINCT substr(date, 1, 4) FROM transactions WHERE date IS NOT NULL AND date != ''")
            years = [int(r[0]) for r in cursor.fetchall() if r[0] and r[0].isdigit()]
            if not years:
                years = [datetime.datetime.now().year]
            return sorted(years)

    def get_transactions(self, account_id: int = None, start_date: str = None, end_date: str = None) -> List[Dict]:
        with sqlite3.connect(self.db_path) as conn:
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

    def add_transaction(self, transaction: Transaction) -> int:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            acc_cur = self.get_base_currency()
            if transaction.account_id:
                cursor.execute("SELECT currency FROM accounts WHERE id=?", (transaction.account_id,))
                r = cursor.fetchone()
                if r:
                    acc_cur = r[0]
            cur = transaction.currency or acc_cur
            rate = transaction.exchange_rate or self.converter.get_rate(cur, self.get_base_currency())
            delta = self.converter.convert(transaction.amount, cur, acc_cur)
            cursor.execute(
                """INSERT INTO transactions (account_id, category_id, amount, type, description, date, currency, exchange_rate)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (transaction.account_id, transaction.category_id, transaction.amount,
                 transaction.type, transaction.description, transaction.date, cur, rate)
            )
            account_cursor = conn.cursor()
            if transaction.account_id:
                op = "+" if transaction.type == "income" else "-"
                account_cursor.execute(
                    f"UPDATE accounts SET balance = balance {op} ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (delta, transaction.account_id)
                )
            conn.commit()
            return cursor.lastrowid

    def update_transaction(self, transaction: Transaction):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cur = transaction.currency or self.get_base_currency()
            rate = transaction.exchange_rate or self.converter.get_rate(cur, self.get_base_currency())
            cursor.execute(
                """UPDATE transactions SET account_id=?, category_id=?, amount=?, type=?, description=?, date=?, currency=?, exchange_rate=?
                   WHERE id=?""",
                (transaction.account_id, transaction.category_id, transaction.amount,
                 transaction.type, transaction.description, transaction.date, cur, rate, transaction.id)
            )
            conn.commit()

    def delete_transaction(self, transaction_id: int):
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM transactions WHERE id=?", (transaction_id,))
            row = cursor.fetchone()
            if row:
                transaction = dict(row)
                acc_cur = self.get_base_currency()
                if transaction.get("account_id"):
                    cursor.execute("SELECT currency FROM accounts WHERE id=?", (transaction["account_id"],))
                    r = cursor.fetchone()
                    if r:
                        acc_cur = r[0]
                cur = transaction.get("currency") or acc_cur
                delta = self.converter.convert(transaction["amount"], cur, acc_cur)
                op = "-" if transaction["type"] == "income" else "+"
                cursor.execute(
                    f"UPDATE accounts SET balance = balance {op} ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (delta, transaction["account_id"])
                )
                cursor.execute("DELETE FROM transactions WHERE id=?", (transaction_id,))
                conn.commit()

    # ----- Debts -----
    def get_debts(self) -> List[Debt]:
        with sqlite3.connect(self.db_path) as conn:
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
        with sqlite3.connect(self.db_path) as conn:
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
        with sqlite3.connect(self.db_path) as conn:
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
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM debts WHERE id=?", (debt_id,))
            conn.commit()

    # ----- Summaries & Stats -----
    def get_monthly_summary(self, year: int, month: int) -> Dict[str, float]:
        with sqlite3.connect(self.db_path) as conn:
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

    def get_month_transaction_count(self, year: int, month: int) -> int:
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT COUNT(*) FROM transactions WHERE date LIKE ?",
                (f"{year}-{month:02d}%",)
            )
            return int(cur.fetchone()[0])

    def get_category_stats(self, start_date: str, end_date: str, type_filter: str = "expense") -> List[Dict]:
        with sqlite3.connect(self.db_path) as conn:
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
        with sqlite3.connect(self.db_path) as conn:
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
CLIENT_SECRET_PATH = os.path.join(_HERE, "client_secret.json")
TOKEN_PATH = os.path.join(_HERE, "drive_token.json")
STATE_PATH = os.path.join(_HERE, "drive_state.json")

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
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f)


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
    if not _has_google() or not os.path.exists(TOKEN_PATH):
        return False
    try:
        with open(TOKEN_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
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
    if os.path.exists(TOKEN_PATH):
        try:
            os.remove(TOKEN_PATH)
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
        if os.path.exists(TOKEN_PATH):
            creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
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
    with open(TOKEN_PATH, "w", encoding="utf-8") as f:
        f.write(creds.to_json())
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

    if not os.path.exists(TOKEN_PATH):
        authenticate()
    creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception:
            authenticate()
            creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
    if not creds.valid:
        authenticate()
        creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
    _SERVICE = build("drive", "v3", credentials=creds)
    return _SERVICE


def _clean_snapshot(db_path: str, snapshot_path: str):
    """Export a consistent, checkpointed copy of the live database."""
    con = sqlite3.connect(db_path)
    try:
        try:
            con.execute("PRAGMA wal_checkpoint(FULL)")
        except Exception:
            pass
        try:
            con.execute(f"VACUUM INTO '{snapshot_path}'")
            return
        except Exception:
            pass
    finally:
        con.close()
    shutil.copyfile(db_path, snapshot_path)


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
    """Encrypt the current DB and upload both files to Drive. Returns updated_at."""
    if not is_authenticated():
        authenticate()
    service = _get_service()

    db_path = db.db_path
    enc_file = enc_path(db_path)
    meta_file = meta_path(db_path)

    snapshot = STATE_PATH + ".snapshot.tmp"
    try:
        _clean_snapshot(db_path, snapshot)
        with open(snapshot, "rb") as f:
            plaintext = f.read()
        encrypt_file(snapshot, enc_file, db.crypto_key)

        updated_at = utc_now_iso()
        meta = load_meta(db_path)
        meta = update_meta_sync_info(
            meta, updated_at=updated_at,
            device=device or device_name(), plaintext_data=plaintext
        )
        save_meta(db_path, meta)

        state = _load_state()
        state["enc_file_id"] = _upload_file(service, enc_file, ENC_NAME, state.get("enc_file_id"))
        state["meta_file_id"] = _upload_file(service, meta_file, META_NAME, state.get("meta_file_id"))
        state["last_synced_at"] = updated_at
        _save_state(state)
        return updated_at
    finally:
        if os.path.exists(snapshot):
            secure_delete(snapshot)


def download(db) -> dict:
    """Download remote ciphertext, decrypt it over the local DB, return remote meta."""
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

        if not check_verifier(db.crypto_key, meta.get("verifier", "")):
            raise ValueError(
                "Decryption failed: the master password on this device does not "
                "match the one used to encrypt the cloud copy (or the file is corrupt)."
            )

        decrypt_file(tmp_enc, db.db_path, db.crypto_key)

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
