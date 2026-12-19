"""Application entrypoint, login dialog, and main window."""

import gc
import os
import sqlite3
import sys
import threading

os.environ["QT_AUTO_SCREEN_SCALE_FACTOR"] = "1"

from PySide6.QtCore import QLocale, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QPushButton, QSizePolicy, QSpacerItem,
    QStackedWidget, QVBoxLayout, QWidget,
)

from core import (
    AAD_VERSION, CurrencyConverter, Database, SCHEMA_VERSION, _build_aad,
    authenticate, check_verifier, decrypt_bytes, derive_key, device_name,
    download as drive_download, enc_path, encrypt_bytes, format_local_time,
    get_last_synced_at, get_used_currencies, is_authenticated, is_available,
    is_client_configured, iso_to_epoch, load_meta, make_verifier, remote_meta,
    save_meta, secure_delete, upload as drive_upload,
)

FONT_FAMILY = '"Segoe UI", "Microsoft JhengHei", "Microsoft YaHei", sans-serif'
_CJK_FONT = QFont(["Segoe UI", "Microsoft JhengHei", "Microsoft YaHei"], 10)

_LOGIN_CARD_STYLE = """
    QFrame {
        background-color: white;
        border-radius: 10px;
        border: none;
    }
"""

_LOGIN_BTN_STYLE = """
    QPushButton {
        color: white;
        background-color: #3498db;
        border: none;
        padding: 10px 20px;
        border-radius: 6px;
        font-size: 14px;
    }
    QPushButton:hover { background-color: #2980b9; }
"""

TAB_ATTRS = {
    0: "charts_tab",
    1: "budget_tab",
    2: "accounts_tab",
    3: "balance_tab",
    4: "transactions_tab",
    5: "debts_tab",
    6: "notes_tab",
    7: "sql_tab",
    8: "report_tab",
    9: "settings_tab",
}


def _set_cjk_font(widget):
    widget.setFont(_CJK_FONT)


# ==========================================================================
# Login / Unlock Dialog
# ==========================================================================

class LoginWindow(QDialog):
    def __init__(self, db_path: str, parent=None):
        super().__init__(parent)
        self.db_path = db_path
        self.key = None
        self.db = None

        self.meta = load_meta(db_path)
        self.meta_error = self.meta.get("_meta_error")
        self.encrypted = bool(self.meta.get("encryption")) or os.path.exists(enc_path(db_path))
        self.salt = None
        self.verifier = None
        if self.encrypted and not self.meta_error:
            try:
                salt_hex = self.meta.get("salt", "")
                self.salt = bytes.fromhex(salt_hex) if salt_hex else None
                self.verifier = self.meta.get("verifier", "")
                if not self.salt or not self.verifier:
                    self.meta_error = "Encryption metadata is missing or corrupt."
            except Exception:
                self.meta_error = "Encryption metadata is missing or corrupt."

        self.setWindowTitle("Personal Finance System")
        self.setMinimumWidth(380)
        self.setMinimumHeight(260)
        self.setStyleSheet("QDialog { background-color: #ecf0f1; }")
        self.setup_ui()

    def setup_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 28, 28, 28)
        root.setSpacing(14)

        card = QFrame()
        card.setStyleSheet(_LOGIN_CARD_STYLE)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(22, 22, 22, 22)
        card_layout.setSpacing(12)

        title = QLabel("Personal Finance System")
        title.setStyleSheet("font-size: 18px; font-weight: bold; color: #2c3e50;")
        title.setAlignment(Qt.AlignCenter)
        _set_cjk_font(title)
        card_layout.addWidget(title)

        if self.encrypted:
            subtitle = QLabel("This database is encrypted (AES-256).\nEnter your password to unlock.")
            self.pw_edit = QLineEdit()
            self.pw_edit.setEchoMode(QLineEdit.EchoMode.Password)
            self.pw_edit.setPlaceholderText("Password")
            self.pw_edit.returnPressed.connect(self._try_open)
            self.pw_edit.setMinimumHeight(34)
        else:
            subtitle = QLabel("Encryption is disabled.\nClick Open to continue.")
            self.pw_edit = QLineEdit()
            self.pw_edit.setVisible(False)

        subtitle.setStyleSheet("font-size: 12px; color: #7f8c8d;")
        subtitle.setAlignment(Qt.AlignCenter)
        _set_cjk_font(subtitle)
        card_layout.addWidget(subtitle)
        card_layout.addWidget(self.pw_edit)

        self.error_label = QLabel("")
        self.error_label.setStyleSheet("font-size: 12px; color: #e74c3c;")
        self.error_label.setAlignment(Qt.AlignCenter)
        self.error_label.setWordWrap(True)
        _set_cjk_font(self.error_label)
        card_layout.addWidget(self.error_label)

        open_btn = QPushButton("Unlock" if self.encrypted else "Open")
        open_btn.setStyleSheet(_LOGIN_BTN_STYLE)
        open_btn.setMinimumHeight(38)
        open_btn.clicked.connect(self._try_open)
        card_layout.addWidget(open_btn)

        root.addWidget(card)
        root.addStretch()

        note = QLabel(
            "Your data stays on this device. Encryption uses AES-256 with a "
            "password-derived key (PBKDF2)."
        )
        note.setStyleSheet("font-size: 10px; color: #95a5a6;")
        note.setAlignment(Qt.AlignCenter)
        note.setWordWrap(True)
        _set_cjk_font(note)
        root.addWidget(note)

        if not self.encrypted:
            self.pw_edit.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def _try_open(self):
        self.error_label.setText("")
        if self.meta_error:
            self.error_label.setText(self.meta_error)
            return
        if self.encrypted:
            password = self.pw_edit.text()
            if not password:
                self.error_label.setText("Please enter your password.")
                return
            if not self.salt or not self.verifier:
                self.error_label.setText("Encryption metadata is missing or corrupt.")
                return
            key = derive_key(password, self.salt)
            aad = (
                _build_aad(self.meta.get("salt", ""), self.meta.get("schema_version", SCHEMA_VERSION))
                if self.meta.get("aad_version") == AAD_VERSION else None
            )
            if not check_verifier(key, self.verifier, aad=aad):
                self.error_label.setText("Incorrect password. Please try again.")
                return
            src = enc_path(self.db_path)
            if not os.path.exists(src):
                self.error_label.setText(
                    "Encrypted data file not found. Cannot unlock the database."
                )
                return
            try:
                with open(src, "rb") as f:
                    blob = f.read()
                plaintext = decrypt_bytes(blob, key, aad=aad)
            except Exception:
                self.error_label.setText("Failed to decrypt the database (file may be tampered or corrupt).")
                return

            # If a stray plaintext finance.db exists from an older version/crash, warn and shred it after unlock.
            if os.path.exists(self.db_path):
                QMessageBox.warning(
                    self, "Stray Plaintext File Detected",
                    "An unencrypted leftover database file was found on disk. "
                    "Your encrypted data has been unlocked in memory only; "
                    "the leftover plaintext file will be securely deleted."
                )
                secure_delete(self.db_path)

            try:
                self.db = Database(
                    self.db_path,
                    crypto_key=key,
                    plaintext_bytes=plaintext,
                    in_memory=True,
                )
                # Transparently upgrade legacy un-AAD'd encrypted DB to AAD-bound format v2
                if self.meta.get("aad_version") != AAD_VERSION:
                    new_meta = dict(self.meta)
                    new_meta["aad_version"] = AAD_VERSION
                    new_meta["schema_version"] = SCHEMA_VERSION
                    new_aad = _build_aad(new_meta.get("salt", ""), SCHEMA_VERSION)
                    new_meta["verifier"] = make_verifier(key, aad=new_aad)
                    self.meta = new_meta
                    save_meta(self.db_path, new_meta)
                    self.db.persist_encrypted()
            except Exception as e:
                self.error_label.setText(f"Failed to open encrypted database in memory: {e}")
                return
            self.key = key
        else:
            try:
                self.db = Database(self.db_path)
            except Exception as e:
                self.error_label.setText(f"Failed to open database: {e}")
                return
        self.accept()


# ==========================================================================
# Hover-Expandable Sidebar & Main Window
# ==========================================================================

class _HoverSidebar(QFrame):
    COLLAPSED_WIDTH = 54
    EXPANDED_WIDTH = 186

    def __init__(self, parent=None):
        super().__init__(parent)
        self._expanded = False
        self._nav_items = []
        self._logo_label = None
        self.setFixedWidth(self.COLLAPSED_WIDTH)
        self.setStyleSheet("""
            QFrame {
                background-color: #2c3e50;
                border-right: 1px solid #1a252f;
            }
        """)

    def bind_items(self, nav_items):
        self._nav_items = nav_items
        self.set_expanded(False)

    def set_expanded(self, expanded: bool):
        self._expanded = expanded
        self.setFixedWidth(self.EXPANDED_WIDTH if expanded else self.COLLAPSED_WIDTH)
        for btn, icon, label in self._nav_items:
            if expanded:
                btn.setText(f"{icon}  {label}")
                btn.setStyleSheet("""
                    QPushButton {
                        color: white;
                        text-align: left;
                        padding: 8px 16px;
                        border: none;
                        font-size: 13px;
                        background-color: transparent;
                    }
                    QPushButton:hover {
                        background-color: #34495e;
                    }
                    QPushButton:checked {
                        background-color: #3498db;
                        border-left: 3px solid #2980b9;
                    }
                """)
            else:
                btn.setText(icon)
                btn.setStyleSheet("""
                    QPushButton {
                        color: white;
                        text-align: center;
                        padding: 8px 0px;
                        border: none;
                        font-size: 16px;
                        background-color: transparent;
                    }
                    QPushButton:hover {
                        background-color: #34495e;
                    }
                    QPushButton:checked {
                        background-color: #3498db;
                        border-left: 3px solid #2980b9;
                    }
                """)

    def enterEvent(self, event):
        self.set_expanded(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.set_expanded(False)
        super().leaveEvent(event)


class MainWindow(QMainWindow):
    def __init__(self, db):
        super().__init__()
        self.db = db
        self._tabs = {}
        self._tab_versions = {}
        app = QApplication.instance()
        if app is not None and not getattr(app, "_wheel_filter_installed", False):
            from ui import WheelScrollPassthrough
            self._wheel_filter = WheelScrollPassthrough(app)
            app.installEventFilter(self._wheel_filter)
            app._wheel_filter_installed = True
        self.setWindowTitle("Personal Finance Manager")
        screen = QApplication.primaryScreen().availableGeometry()
        w = int(screen.width() * 0.80)
        h = int(screen.height() * 0.90)
        self.resize(w, h)
        self.move((screen.width() - w) // 2, (screen.height() - h) // 2)
        self.setMinimumSize(1024, 680)
        # Non-blocking background exchange-rate prefetch
        used_curs = get_used_currencies(self.db)
        base_cur = self.db.get_base_currency()
        threading.Thread(
            target=CurrencyConverter().prefetch_rates,
            args=(used_curs, base_cur),
            daemon=True,
        ).start()
        self.setup_ui()

    def setup_ui(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        root_layout = QVBoxLayout(central_widget)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self._build_sync_toolbar()
        root_layout.addWidget(self.sync_bar)

        main_layout = QHBoxLayout()
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        root_layout.addLayout(main_layout)

        self.sidebar = _HoverSidebar()
        sidebar_layout = QVBoxLayout(self.sidebar)
        sidebar_layout.setContentsMargins(0, 0, 0, 0)
        sidebar_layout.setSpacing(0)

        nav_defs = [
            ("\U0001F4CA", "Dashboard", 0),
            ("\U0001F4C8", "Budget", 1),
            ("\U0001F4B3", "Accounts", 2),
            ("\u2696\uFE0F", "Balance", 3),
            ("\U0001F4DD", "Transactions", 4),
            ("\U0001F3E6", "Debts", 5),
            ("\U0001F4DD", "Notes", 6),
            ("\U0001F4BB", "SQL", 7),
            ("\U0001F4C4", "Report", 8),
            ("\u2699\uFE0F", "Settings", 9),
        ]

        self.nav_buttons = []
        nav_items = []
        for icon, label, index in nav_defs:
            btn = QPushButton(icon)
            btn.setCheckable(True)
            btn.setMinimumHeight(42)
            _set_cjk_font(btn)
            btn.clicked.connect(lambda checked, idx=index: self.switch_tab(idx))
            sidebar_layout.addWidget(btn)
            self.nav_buttons.append(btn)
            nav_items.append((btn, icon, label))

        self.sidebar.bind_items(nav_items)

        sidebar_layout.addSpacerItem(QSpacerItem(
            20, 40, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding
        ))
        main_layout.addWidget(self.sidebar)

        self.stack = QStackedWidget()
        self.stack.setStyleSheet("background-color: #ecf0f1;")
        main_layout.addWidget(self.stack)

        self.nav_buttons[0].setChecked(True)
        self.switch_tab(0)
        self.update_total_balance()

    def _create_tab(self, index: int):
        """Lazy-load tab modules only when first visited."""
        if index == 0:
            from tabs_overview import ChartsTab
            tab = ChartsTab(self.db)
        elif index == 1:
            from tabs_overview import BudgetTab
            tab = BudgetTab(self.db)
        elif index == 2:
            from tabs_manage import AccountsTab
            tab = AccountsTab(self.db)
        elif index == 3:
            from tabs_overview import BalanceTab
            tab = BalanceTab(self.db)
        elif index == 4:
            from tabs_manage import TransactionsTab
            tab = TransactionsTab(self.db)
        elif index == 5:
            from tabs_manage import DebtsTab
            tab = DebtsTab(self.db)
        elif index == 6:
            from tabs_manage import NotesTab
            tab = NotesTab(self.db)
        elif index == 7:
            from tabs_manage import SQLTab
            tab = SQLTab(self.db)
        elif index == 8:
            from tabs_overview import ReportTab
            tab = ReportTab(self.db)
        elif index == 9:
            from tabs_manage import SettingsTab
            tab = SettingsTab(self.db)
            tab.base_currency_changed.connect(self.on_base_currency_changed)
        else:
            raise IndexError(f"Unknown tab index: {index}")
        setattr(self, TAB_ATTRS[index], tab)
        return tab

    def get_tab(self, index: int):
        tab = self._tabs.get(index)
        if tab is None:
            tab = self._create_tab(index)
            self._tabs[index] = tab
            self.stack.addWidget(tab)
        return tab

    def on_base_currency_changed(self, currency: str):
        used_curs = get_used_currencies(self.db)
        threading.Thread(
            target=CurrencyConverter().prefetch_rates,
            args=(used_curs, currency),
            daemon=True,
        ).start()
        self.db.data_version += 1
        self.refresh_all_tabs()

    def refresh_all_tabs(self):
        # Mark all tabs dirty; only refresh the currently visible tab immediately.
        self._tab_versions.clear()
        cur_widget = self.stack.currentWidget()
        for index, tab in self._tabs.items():
            if tab is cur_widget and callable(getattr(tab, "refresh", None)):
                tab.refresh()
                self._tab_versions[index] = self.db.data_version
        self.update_total_balance()

    def switch_tab(self, index: int):
        tab = self.get_tab(index)
        self.stack.setCurrentWidget(tab)
        for i, btn in enumerate(self.nav_buttons):
            btn.setChecked(i == index)
        refresh = getattr(tab, "refresh", None)
        cur_ver = getattr(self.db, "data_version", 0)
        if callable(refresh) and self._tab_versions.get(index) != cur_ver:
            refresh()
            self._tab_versions[index] = getattr(self.db, "data_version", cur_ver)
        self.update_total_balance()

    def update_total_balance(self):
        pass

    # ----- Google Drive sync -----
    def _build_sync_toolbar(self):
        self.sync_bar = QFrame()
        self.sync_bar.setFixedHeight(44)
        self.sync_bar.setStyleSheet("QFrame { background-color: #1a252f; }")
        bar = QHBoxLayout(self.sync_bar)
        bar.setContentsMargins(12, 4, 12, 4)
        bar.setSpacing(8)

        title = QLabel("\u2601 Drive Sync")
        title.setStyleSheet("color: #ecf0f1; font-weight: bold; font-size: 13px;")
        bar.addWidget(title)

        self.btn_login = QPushButton("Login Google")
        self.btn_upload = QPushButton("\u2191 Upload")
        self.btn_download = QPushButton("\u2193 Download")
        for b in (self.btn_login, self.btn_upload, self.btn_download):
            b.setStyleSheet("""
                QPushButton { background-color: #3498db; color: white; border: none;
                              padding: 6px 14px; border-radius: 5px; font-size: 12px; }
                QPushButton:hover { background-color: #2980b9; }
                QPushButton:disabled { background-color: #566573; color: #aaa; }
            """)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_login.clicked.connect(self.on_login)
        self.btn_upload.clicked.connect(self.on_upload)
        self.btn_download.clicked.connect(self.on_download)
        bar.addWidget(self.btn_login)
        bar.addWidget(self.btn_upload)
        bar.addWidget(self.btn_download)

        bar.addSpacerItem(QSpacerItem(
            20, 10, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
        ))

        self.sync_status = QLabel("")
        self.sync_status.setStyleSheet("color: #bdc3c7; font-size: 12px;")
        bar.addWidget(self.sync_status)

        self.refresh_sync_status()

    def refresh_sync_status(self):
        if not is_available():
            self.sync_status.setText("缺少 Google 库 (pip install -r requirements.txt)")
            self.btn_upload.setEnabled(False)
            self.btn_download.setEnabled(False)
            return
        if not is_client_configured():
            self.sync_status.setText("未配置 client_secret.json")
            self.btn_upload.setEnabled(False)
            self.btn_download.setEnabled(False)
            return
        if not is_authenticated():
            self.sync_status.setText("未登录 Google")
            self.btn_upload.setEnabled(False)
            self.btn_download.setEnabled(False)
            return
        last = get_last_synced_at()
        if last:
            self.sync_status.setText(f"已登录 · 上次同步: {format_local_time(last)}")
        else:
            self.sync_status.setText("已登录 · 尚未同步")
        self.btn_upload.setEnabled(True)
        self.btn_download.setEnabled(True)

    def on_login(self):
        try:
            authenticate()
            QMessageBox.information(self, "Google Drive", "登录成功，可开始同步。")
        except Exception as e:
            QMessageBox.warning(
                self, "登录失败",
                f"{e}\n\n如需重新授权，请重试登录（将弹出浏览器重新完成认证）。",
            )
        self.refresh_sync_status()

    def on_upload(self):
        try:
            remote = remote_meta()
            last = get_last_synced_at()
            if remote and remote.get("updated_at") and last and remote["updated_at"] > last:
                resp = QMessageBox.warning(
                    self, "云端数据较新",
                    f"云端数据更新于 {format_local_time(remote['updated_at'])}，"
                    f"本地上次同步于 {format_local_time(last)}。\n"
                    "上传将覆盖云端数据，是否继续？",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if resp == QMessageBox.StandardButton.No:
                    return
            updated = drive_upload(self.db, device=device_name())
            self.refresh_sync_status()
            QMessageBox.information(
                self, "上传成功",
                f"已上传至 Google Drive\n更新时间: {format_local_time(updated)}",
            )
        except Exception as e:
            QMessageBox.warning(self, "上传失败", str(e))

    def on_download(self):
        try:
            remote = remote_meta()
            last = get_last_synced_at()
            if remote and remote.get("updated_at") and last and remote["updated_at"] <= last:
                local_mtime = (
                    os.path.getmtime(self.db.db_path)
                    if os.path.exists(self.db.db_path) else 0
                )
                if local_mtime > iso_to_epoch(last):
                    resp = QMessageBox.warning(
                        self, "本地有未同步改动",
                        "本地数据库自上次同步后有改动，下载将覆盖本地数据，是否继续？",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    )
                    if resp == QMessageBox.StandardButton.No:
                        return
            drive_download(self.db)
            self.refresh_all_tabs()
            self.refresh_sync_status()
            QMessageBox.information(
                self, "下载成功", "已从 Google Drive 同步并刷新界面。"
            )
        except Exception as e:
            QMessageBox.warning(self, "下载失败", str(e))


def main():
    app = QApplication(sys.argv)

    db_path = "finance.db"

    # Never open, create, or delete plaintext finance.db before authentication.

    QLocale.setDefault(QLocale(QLocale.English, QLocale.UnitedStates))
    app.setStyle("Fusion")

    font = QFont()
    font.setFamilies(["Segoe UI", "Microsoft JhengHei", "Microsoft YaHei"])
    font.setPointSize(10)
    app.setFont(font)

    app.setStyleSheet(f"""
        QMainWindow {{
            background-color: #ecf0f1;
        }}
        QWidget {{
            font-family: {FONT_FAMILY};
            color: #2c3e50;
        }}
        QLabel {{
            font-family: {FONT_FAMILY};
            color: #2c3e50;
        }}
        QPushButton {{
            font-family: {FONT_FAMILY};
        }}
        QTableWidget {{
            font-family: {FONT_FAMILY};
            color: #2c3e50;
        }}
        QHeaderView::section {{
            font-family: {FONT_FAMILY};
            color: #2c3e50;
        }}
        QScrollBar:vertical {{
            border: none;
            background-color: #f0f0f0;
            width: 10px;
            margin: 0;
        }}
        QScrollBar::handle:vertical {{
            background-color: #c0c0c0;
            min-height: 30px;
            border-radius: 5px;
        }}
        QScrollBar::handle:vertical:hover {{
            background-color: #a0a0a0;
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
            height: 0;
        }}
        QScrollBar:horizontal {{
            border: none;
            background-color: #f0f0f0;
            height: 10px;
            margin: 0;
        }}
        QScrollBar::handle:horizontal {{
            background-color: #c0c0c0;
            min-width: 30px;
            border-radius: 5px;
        }}
        QScrollBar::handle:horizontal:hover {{
            background-color: #a0a0a0;
        }}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
            width: 0;
        }}
    """)

    login = LoginWindow(db_path)
    if not login.exec():
        sys.exit(0)

    db = login.db
    window = MainWindow(db)
    window.show()

    rc = app.exec()

    if getattr(db, "in_memory", False) and db.crypto_key:
        db.persist_encrypted()
        db.close()
        if os.path.exists(db.db_path):
            secure_delete(db.db_path)

    sys.exit(rc)


if __name__ == "__main__":
    main()