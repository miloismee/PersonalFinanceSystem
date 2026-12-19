"""Management tabs: Accounts, Transactions, Debts, Notes, SQL Console, and Settings."""

import csv
import os
import sqlite3
from datetime import datetime

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDateEdit, QDialog,
    QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QGroupBox, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QProgressBar, QPushButton, QScrollArea, QSizePolicy, QTableWidget,
    QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
)

from matplotlib.figure import Figure
import matplotlib.colors as mcolors
import matplotlib.patheffects as pe

import re
from core import (
    AAD_VERSION, Account, Category, CurrencyConverter, Debt, SCHEMA_VERSION,
    Transaction, _atomic_write_bytes, _build_aad, check_verifier, derive_key,
    enc_path, encrypt_bytes, gen_salt, load_meta, make_verifier, save_meta,
    secure_delete,
)
from PySide6.QtWidgets import QInputDialog
from ui import (
    CARD_STYLE, DIALOG_STYLE, MplCanvas, currency_symbol, enable_pie_hover,
    enable_sort_filter, set_cjk_font as _set_cjk_font,
)


# ==========================================================================
# Accounts Tab
# ==========================================================================

ACC_COLOR_ASSETS = "#1f3a93"
ACC_COLOR_DEBT = "#8b0000"
ACC_COLOR_NET = "#16a0de"

BUCKETS = [
    ("Cash", "cash", "#1f4e79"),
    ("Invest", "invest", "#5f2a7a"),
    ("Fixed", "fixed", "#9c5600"),
]
BUCKET_BASE_COLOR = {key: color for _, key, color in BUCKETS}
TYPE_TO_BUCKET = {"cash": "cash", "invest": "invest", "fixed": "fixed"}
LABEL_MIN_PCT = 5.0


def _text_color_for(hex_color):
    rgb = mcolors.to_rgb(hex_color)
    lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
    return "white" if lum < 0.55 else "black"


def _gradient_colors(base, n):
    if n <= 0:
        return []
    base_rgb = mcolors.to_rgb(base)
    dark = tuple(c * 0.55 for c in base_rgb)
    light = tuple(min(1.0, c + (1.0 - c) * 0.78) for c in base_rgb)
    if n == 1:
        return [mcolors.to_hex(base_rgb)]
    return [
        mcolors.to_hex(tuple(dark[i] + (light[i] - dark[i]) * (k / (n - 1)) for i in range(3)))
        for k in range(n)
    ]


class AccountDialog(QDialog):
    def __init__(self, parent=None, account: Account = None, db=None):
        super().__init__(parent)
        self.account = account
        self.db = db
        self.converter = CurrencyConverter()
        self.setWindowTitle("Edit Account" if account else "Add Account")
        self.setMinimumWidth(420)
        self.setStyleSheet(DIALOG_STYLE)
        self.setup_ui()

    def setup_ui(self):
        layout = QFormLayout(self)
        layout.setSpacing(6)
        layout.setContentsMargins(10, 8, 10, 8)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Enter account name")
        layout.addRow("Name:", self.name_edit)

        self.currency_combo = QComboBox()
        self.currency_combo.addItems(self.db.get_currencies())
        bi = self.currency_combo.findText(self.db.get_base_currency())
        if bi >= 0:
            self.currency_combo.setCurrentIndex(bi)
        layout.addRow("Currency:", self.currency_combo)

        self.balance_spin = QDoubleSpinBox()
        self.balance_spin.setRange(-999999999, 999999999)
        self.balance_spin.setDecimals(2)
        layout.addRow("Balance:", self.balance_spin)

        self.type_combo = QComboBox()
        self.type_combo.addItem("Cash", "cash")
        self.type_combo.addItem("Invest", "invest")
        self.type_combo.addItem("Fixed", "fixed")
        layout.addRow("Type:", self.type_combo)

        self.notes_edit = QLineEdit()
        self.notes_edit.setPlaceholderText("Optional notes")
        layout.addRow("Notes:", self.notes_edit)

        self.keep_book_cb = QCheckBox("Keep Book (record transactions)")
        self.keep_book_cb.stateChanged.connect(self._toggle_book_fields)
        layout.addRow("", self.keep_book_cb)

        self._book_widget = QWidget()
        book_layout = QFormLayout(self._book_widget)
        book_layout.setContentsMargins(0, 0, 0, 0)
        book_layout.setSpacing(4)
        self._book_date = QDateEdit()
        self._book_date.setCalendarPopup(True)
        self._book_date.setDate(QDate.currentDate())
        self._book_date.setDisplayFormat("yyyy-MM-dd")
        book_layout.addRow("Date:", self._book_date)
        self._book_amount = QDoubleSpinBox()
        self._book_amount.setRange(-999999999, 999999999)
        self._book_amount.setDecimals(2)
        book_layout.addRow("Amount:", self._book_amount)
        self._book_type = QComboBox()
        self._book_type.addItem("Income", "income")
        self._book_type.addItem("Expense", "expense")
        book_layout.addRow("Type:", self._book_type)
        self._book_desc = QLineEdit()
        self._book_desc.setPlaceholderText("Optional description")
        book_layout.addRow("Desc:", self._book_desc)
        self._book_widget.setVisible(False)
        layout.addRow(self._book_widget)

        if self.account:
            self.name_edit.setText(self.account.name)
            idx = self.currency_combo.findText(self.account.currency)
            if idx >= 0:
                self.currency_combo.setCurrentIndex(idx)
            self.balance_spin.setValue(self.account.balance)
            for i in range(self.type_combo.count()):
                if self.type_combo.itemData(i) == self.account.account_type:
                    self.type_combo.setCurrentIndex(i)
                    break
            self.notes_edit.setText(getattr(self.account, "notes", "") or "")

        btn_row = QHBoxLayout()
        save_btn = QPushButton("Save")
        save_btn.clicked.connect(self.accept)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(save_btn)
        btn_row.addWidget(cancel_btn)
        layout.addRow(btn_row)

    def _toggle_book_fields(self, state):
        self._book_widget.setVisible(state == Qt.CheckState.Checked.value)

    def get_account(self) -> Account:
        return Account(
            id=self.account.id if self.account else None,
            name=self.name_edit.text(),
            currency=self.currency_combo.currentText(),
            balance=self.balance_spin.value(),
            account_type=self.type_combo.currentData(),
            notes=self.notes_edit.text().strip(),
        )

    def get_book_transaction(self):
        if not self.keep_book_cb.isChecked():
            return None
        return {
            "date": self._book_date.date().toString("yyyy-MM-dd"),
            "amount": self._book_amount.value(),
            "type": self._book_type.currentData(),
            "description": self._book_desc.text().strip(),
        }


class TransferDialog(QDialog):
    def __init__(self, parent=None, db=None, accounts=None):
        super().__init__(parent)
        self.db = db
        self.accounts = accounts or []
        self.setWindowTitle("Transfer Between Accounts")
        self.setMinimumWidth(400)
        self.setStyleSheet(DIALOG_STYLE)
        self.setup_ui()

    def setup_ui(self):
        layout = QFormLayout(self)
        layout.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.from_combo = QComboBox()
        self.from_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.from_combo.setMinimumWidth(220)
        layout.addRow("From:", self.from_combo)

        self.to_combo = QComboBox()
        self.to_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.to_combo.setMinimumWidth(220)
        layout.addRow("To:", self.to_combo)

        self.currency_label = QLabel("")
        self.currency_label.setStyleSheet("color: #8e44ad; font-weight: bold;")
        layout.addRow("Currency:", self.currency_label)

        self.amount_spin = QDoubleSpinBox()
        self.amount_spin.setRange(0, 1e15)
        self.amount_spin.setDecimals(2)
        self.amount_spin.setSingleStep(100)
        self.amount_spin.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.amount_spin.setMinimumWidth(220)
        layout.addRow("Amount:", self.amount_spin)

        self.from_combo.currentIndexChanged.connect(self._on_from_changed)
        self._populate_from()

        btn_row = QHBoxLayout()
        ok_btn = QPushButton("Transfer")
        ok_btn.setStyleSheet(
            "QPushButton { background-color: #8e44ad; color: white; border: none; padding: 8px 16px; border-radius: 5px; font-size: 13px; }"
            "QPushButton:hover { background-color: #732d91; }"
        )
        ok_btn.clicked.connect(self.accept)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setStyleSheet(
            "QPushButton { background-color: #95a5a6; color: white; border: none; padding: 8px 16px; border-radius: 5px; font-size: 13px; }"
            "QPushButton:hover { background-color: #7f8c8d; }"
        )
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cancel_btn)
        layout.addRow(btn_row)

    def _populate_from(self):
        self.from_combo.blockSignals(True)
        self.from_combo.clear()
        for a in self.accounts:
            if a.get("is_investment"):
                continue
            self.from_combo.addItem(f"{a['name']} ({a['currency']})", a["id"])
        self.from_combo.blockSignals(False)
        self._on_from_changed()

    def _on_from_changed(self):
        from_id = self.from_combo.currentData()
        from_acc = next((a for a in self.accounts if a["id"] == from_id), None)
        cur = from_acc["currency"] if from_acc else ""
        self.currency_label.setText(cur)
        self.to_combo.blockSignals(True)
        self.to_combo.clear()
        for a in self.accounts:
            if a.get("is_investment") or a["id"] == from_id or a["currency"] != cur:
                continue
            self.to_combo.addItem(f"{a['name']} ({a['currency']})", a["id"])
        self.to_combo.blockSignals(False)
        self.amount_spin.setPrefix(currency_symbol(cur))

    def get_transfer(self):
        return {
            "from_id": self.from_combo.currentData(),
            "to_id": self.to_combo.currentData(),
            "amount": self.amount_spin.value(),
        }


class AccountsTab(QWidget):
    def __init__(self, db):
        super().__init__()
        self.db = db
        self.converter = CurrencyConverter()
        self.setup_ui()

    def setup_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        header = QLabel("Account Management")
        _set_cjk_font(header)
        header.setStyleSheet("font-size: 20px; font-weight: bold; color: #2c3e50;")
        layout.addWidget(header)

        top_row = QHBoxLayout()
        top_row.setSpacing(6)

        self.info_card = QFrame()
        self.info_card.setStyleSheet(CARD_STYLE)
        self._build_info_card(self.info_card)
        top_row.addWidget(self.info_card, 1)

        self.alloc_card = self._make_pie_card("Asset Allocation")
        top_row.addWidget(self.alloc_card, 1)

        self.curr_card = self._make_pie_card("Currency Distribution")
        top_row.addWidget(self.curr_card, 1)

        layout.addLayout(top_row)

        sub_row = QHBoxLayout()
        sub_row.setSpacing(6)
        self.sub_figs = {}
        self.sub_canvases = {}
        for label, key, color in BUCKETS:
            card = QFrame()
            card.setStyleSheet(CARD_STYLE)
            v = QVBoxLayout(card)
            v.setContentsMargins(8, 4, 8, 4)
            v.setSpacing(1)
            t = QLabel(label)
            _set_cjk_font(t)
            t.setStyleSheet(f"font-size: 12px; font-weight: bold; color: {color};")
            t.setAlignment(Qt.AlignmentFlag.AlignCenter)
            v.addWidget(t)
            fig = Figure(figsize=(3.2, 2.0), dpi=100)
            fig.set_facecolor("white")
            canvas = MplCanvas(fig)
            canvas.setFixedHeight(200)
            v.addWidget(canvas)
            sub_row.addWidget(card)
            self.sub_figs[key] = fig
            self.sub_canvases[key] = canvas
        layout.addLayout(sub_row)

        btn_layout = QHBoxLayout()
        add_btn = QPushButton("+ Add Account")
        add_btn.setStyleSheet("""
            QPushButton {
                background-color: #3498db; color: white; border: none;
                padding: 7px 16px; border-radius: 5px; font-size: 13px;
            }
            QPushButton:hover { background-color: #2980b9; }
        """)
        add_btn.clicked.connect(self.add_account)
        btn_layout.addWidget(add_btn)

        transfer_btn = QPushButton("⇄ Transfer")
        transfer_btn.setStyleSheet("""
            QPushButton {
                background-color: #8e44ad; color: white; border: none;
                padding: 7px 16px; border-radius: 5px; font-size: 13px;
            }
            QPushButton:hover { background-color: #732d91; }
        """)
        transfer_btn.clicked.connect(self.transfer)
        btn_layout.addWidget(transfer_btn)

        btn_layout.addStretch()
        layout.addLayout(btn_layout)

        self.table = QTableWidget()
        self.table.setColumnCount(7)
        self.table.setHorizontalHeaderLabels(
            ["Name", "Currency", "Balance", "Converted", "Type", "Notes", "Actions"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        # Expand the table to its full row height so the outer QScrollArea scrolls the whole page
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.table.setStyleSheet("""
            QTableWidget {
                background-color: white; border-radius: 8px;
                gridline-color: #ecf0f1;
            }
            QHeaderView::section {
                background-color: #f8f9fa; padding: 6px; border: none; font-weight: bold; font-size: 12px;
            }
        """)
        self._sort_col = None
        self._sort_order = Qt.SortOrder.AscendingOrder
        layout.addWidget(self.table)
        enable_sort_filter(
            self.table, "accounts_table",
            action_col=self.table.columnCount() - 1, layout=layout,
            enable_filter=False, on_sort_change=self._apply_sort,
        )

        layout.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll)

    def _make_pie_card(self, title):
        card = QFrame()
        card.setStyleSheet(CARD_STYLE)
        v = QVBoxLayout(card)
        v.setContentsMargins(8, 4, 8, 4)
        v.setSpacing(1)
        t = QLabel(title)
        _set_cjk_font(t)
        t.setStyleSheet("font-size: 12px; font-weight: bold; color: #2c3e50;")
        v.addWidget(t)
        fig = Figure(figsize=(3.2, 2.2), dpi=100)
        fig.set_facecolor("white")
        canvas = MplCanvas(fig)
        canvas.setFixedHeight(220)
        v.addWidget(canvas)
        if title.startswith("Asset"):
            self.alloc_fig = fig
            self.alloc_canvas = canvas
        else:
            self.curr_fig = fig
            self.curr_canvas = canvas
        return card

    def _build_info_card(self, card):
        v = QVBoxLayout(card)
        v.setContentsMargins(10, 6, 10, 6)
        v.setSpacing(2)

        assets_title = QLabel("Assets")
        _set_cjk_font(assets_title)
        assets_title.setStyleSheet(f"font-size: 11px; font-weight: bold; color: {ACC_COLOR_ASSETS};")
        v.addWidget(assets_title)

        assets_val_row = QHBoxLayout()
        assets_val_row.setSpacing(8)
        self.assets_value = QLabel("--")
        _set_cjk_font(self.assets_value)
        self.assets_value.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {ACC_COLOR_ASSETS};")
        assets_val_row.addWidget(self.assets_value)
        self.yoy_label = QLabel("")
        _set_cjk_font(self.yoy_label)
        self.yoy_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.yoy_label.setStyleSheet("font-size: 10px; font-weight: bold; padding: 1px 5px; border-radius: 6px;")
        assets_val_row.addWidget(self.yoy_label)
        assets_val_row.addStretch()
        v.addLayout(assets_val_row)

        self.last_year_label = QLabel("Last Year: --")
        _set_cjk_font(self.last_year_label)
        self.last_year_label.setStyleSheet("font-size: 10px; color: #95a5a6;")
        v.addWidget(self.last_year_label)

        v.addWidget(self._hline())

        debt_title = QLabel("Debt")
        _set_cjk_font(debt_title)
        debt_title.setStyleSheet(f"font-size: 11px; font-weight: bold; color: {ACC_COLOR_DEBT};")
        v.addWidget(debt_title)

        debt_val_row = QHBoxLayout()
        debt_val_row.setSpacing(8)
        self.debt_value = QLabel("--")
        _set_cjk_font(self.debt_value)
        self.debt_value.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {ACC_COLOR_DEBT};")
        debt_val_row.addWidget(self.debt_value)
        self.debt_ratio_label = QLabel("")
        _set_cjk_font(self.debt_ratio_label)
        self.debt_ratio_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.debt_ratio_label.setStyleSheet(
            "font-size: 10px; font-weight: bold; color: #c0392b; "
            "background: #fdecea; padding: 1px 5px; border-radius: 6px;"
        )
        debt_val_row.addWidget(self.debt_ratio_label)
        debt_val_row.addStretch()
        v.addLayout(debt_val_row)

        v.addWidget(self._hline())

        net_title = QLabel("Net Assets")
        _set_cjk_font(net_title)
        net_title.setStyleSheet(f"font-size: 11px; font-weight: bold; color: {ACC_COLOR_NET};")
        v.addWidget(net_title)

        self.net_value = QLabel("--")
        _set_cjk_font(self.net_value)
        self.net_value.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {ACC_COLOR_NET};")
        v.addWidget(self.net_value)

    @staticmethod
    def _hline():
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet("color: #ecf0f1;")
        line.setFixedHeight(1)
        return line

    def _compute(self):
        base = self.db.get_base_currency()
        accounts = self.db.get_accounts()
        bucket_sums = {"cash": 0.0, "invest": 0.0, "fixed": 0.0}
        bucket_accounts = {"cash": [], "invest": [], "fixed": []}
        currency_sums = {}
        total = 0.0
        display_accounts = []
        for acc in accounts:
            converted = self.converter.convert(acc.balance, acc.currency, base)
            total += converted
            b = TYPE_TO_BUCKET.get(acc.account_type, "cash")
            bucket_sums[b] += converted
            if converted > 0:
                bucket_accounts[b].append((acc.name, converted, acc.currency))
                currency_sums[acc.currency] = currency_sums.get(acc.currency, 0.0) + converted
            display_accounts.append({
                "id": acc.id, "name": acc.name, "currency": acc.currency,
                "balance": acc.balance, "type": acc.account_type,
                "notes": getattr(acc, "notes", "") or "",
                "is_investment": False,
            })

        debt = 0.0
        receivable = 0.0
        for d in self.db.get_debts():
            if getattr(d, "completed", False):
                continue
            amt = self.converter.convert(d.total_amount - d.paid_amount, d.currency, base)
            if getattr(d, "debtor", "me") == "other":
                receivable += amt
            else:
                debt += amt

        if receivable > 0:
            total += receivable
            bucket_sums["cash"] += receivable
            bucket_accounts["cash"].append(("Receivable", receivable, base))
            currency_sums[base] = currency_sums.get(base, 0.0) + receivable
            display_accounts.append({
                "id": None, "name": "Receivable", "currency": base,
                "balance": receivable, "type": "cash",
                "is_investment": True, "is_receivable": True,
            })

        this_year = datetime.now().year
        last = self.db.get_latest_net_worth_before(f"{this_year}-01-01")
        return {
            "base": base, "total": total, "debt": debt, "net": total - debt,
            "bucket_sums": bucket_sums, "bucket_accounts": bucket_accounts,
            "currency_sums": currency_sums,
            "last_year_assets": last["assets"] if last else None,
            "accounts": display_accounts,
        }

    def refresh(self):
        data = self._compute()
        base = data["base"]
        symbol = currency_symbol(base)
        total = data["total"]
        debt = data["debt"]

        self.assets_value.setText(f"{symbol}{total:,.2f}")
        self.debt_value.setText(f"{symbol}{debt:,.2f}")
        self.net_value.setText(f"{symbol}{data['net']:,.2f}")

        last = data["last_year_assets"]
        if last is not None and last != 0:
            pct = (total - last) / abs(last) * 100
            if pct > 0:
                sign, color, bg = "+", "#27ae60", "#eafaf1"
            elif pct < 0:
                sign, color, bg = "", "#c0392b", "#fdecea"
            else:
                sign, color, bg = "", "#95a5a6", "#f4f6f7"
            self.yoy_label.setText(f"{sign}{pct:.1f}% YoY")
            self.yoy_label.setStyleSheet(
                f"font-size: 10px; font-weight: bold; color: {color}; "
                f"background: {bg}; padding: 1px 5px; border-radius: 6px;"
            )
            self.last_year_label.setText(f"Last Year: {symbol}{last:,.2f}")
        else:
            self.yoy_label.setText("N/A")
            self.yoy_label.setStyleSheet(
                "font-size: 10px; font-weight: bold; color: #95a5a6; "
                "background: #f4f6f7; padding: 1px 5px; border-radius: 6px;"
            )
            self.last_year_label.setText("Last Year: --")

        if debt == 0:
            self.debt_ratio_label.hide()
        elif total > 0:
            self.debt_ratio_label.show()
            self.debt_ratio_label.setText(f"{debt / total * 100:.1f}%")
        else:
            self.debt_ratio_label.setText("N/A")
            self.debt_ratio_label.show()

        self._draw_allocation_pie(data)
        self._draw_currency_pie(data)
        for _, key, _ in BUCKETS:
            self._draw_sub_pie(key, data["bucket_accounts"].get(key, []))
        self._fill_table(data)

    def _draw_pie(self, fig, canvas, items, base_color, empty_label="No Data",
                  label_fontsize=7, pct_fontsize=6):
        fig.clear()
        ax = fig.add_subplot(111)
        if not items:
            ax.text(0.5, 0.5, empty_label, ha="center", va="center",
                    fontsize=9, color="gray", transform=ax.transAxes)
            ax.set_xticks([])
            ax.set_yticks([])
        else:
            total = sum(v for _, v in items)
            ordered = sorted(items, key=lambda x: -x[1])
            names = [n for n, _ in ordered]
            values = [v for _, v in ordered]
            colors = _gradient_colors(base_color, len(values))
            sym = currency_symbol(self.db.get_base_currency())
            labels = [
                f"{name}\n{sym}{v:,.2f}" if (total and (v / total * 100) >= LABEL_MIN_PCT) else ""
                for name, v in zip(names, values)
            ]
            wedges, texts, autotexts = ax.pie(
                values, labels=labels, colors=colors,
                autopct=lambda p: f"{p:.1f}%" if p >= LABEL_MIN_PCT else "",
                startangle=90, counterclock=False, pctdistance=0.62,
                wedgeprops=dict(edgecolor="white", linewidth=1.5),
            )
            for t in texts:
                t.set_fontsize(label_fontsize)
                t.set_color("black")
            for at, c in zip(autotexts, colors):
                at.set_fontsize(pct_fontsize)
                at.set_color(_text_color_for(c))
            ax.axis("equal")
            enable_pie_hover(fig, ax, wedges, names, values, total, sym)
        fig.tight_layout()
        canvas.draw_idle()

    def _draw_allocation_pie(self, data):
        items = [
            (label, data["bucket_sums"].get(key, 0))
            for label, key, _ in BUCKETS
            if data["bucket_sums"].get(key, 0) > 0
        ]
        self._draw_pie(self.alloc_fig, self.alloc_canvas, items, "#1f3a93", empty_label="No Assets")

    def _draw_currency_pie(self, data):
        items = [(code, amt) for code, amt in data["currency_sums"].items() if amt > 0]
        self._draw_pie(self.curr_fig, self.curr_canvas, items, "#16a085", empty_label="No Currencies")

    def _draw_sub_pie(self, key, accounts):
        items = [(a[0], a[1]) for a in accounts]
        self._draw_pie(
            self.sub_figs[key], self.sub_canvases[key], items,
            BUCKET_BASE_COLOR.get(key, "#34495e"), empty_label="No data",
        )

    def _sort_accounts(self, accounts, base):
        col = self._sort_col
        if col is None or not accounts:
            return accounts
        if col == 0:
            key = lambda a: a["name"]
        elif col == 1:
            key = lambda a: a["currency"]
        elif col == 2:
            key = lambda a: a["balance"]
        elif col == 3:
            key = lambda a: self.converter.convert(a["balance"], a["currency"], base)
        elif col == 4:
            key = lambda a: a["type"]
        elif col == 5:
            key = lambda a: (a.get("notes") or "").lower()
        else:
            return accounts
        return sorted(accounts, key=key, reverse=(self._sort_order == Qt.SortOrder.DescendingOrder))

    def _apply_sort(self, col, order):
        self._sort_col = col
        self._sort_order = order
        self.refresh()

    def _adjust_table_height(self):
        header_h = max(
            self.table.horizontalHeader().height(),
            self.table.horizontalHeader().sizeHint().height(),
            32,
        )
        rows_h = sum(self.table.rowHeight(r) for r in range(self.table.rowCount()))
        if self.table.rowCount() == 0:
            rows_h = 36
        hsb_h = (
            self.table.horizontalScrollBar().sizeHint().height()
            if self.table.horizontalScrollBar().isVisible() else 0
        )
        self.table.setFixedHeight(header_h + rows_h + hsb_h + 6)

    def _fill_table(self, data):
        accounts = self._sort_accounts(data["accounts"], data["base"])
        base = data["base"]
        self.table.setUpdatesEnabled(False)
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(accounts))

        type_map = {"cash": "Cash", "invest": "Invest", "fixed": "Fixed"}
        base_symbol = currency_symbol(base)
        for i, account in enumerate(accounts):
            self.table.setItem(i, 0, QTableWidgetItem(account["name"]))
            self.table.setItem(i, 1, QTableWidgetItem(account["currency"]))

            symbol = currency_symbol(account["currency"])
            balance_item = QTableWidgetItem(f"{symbol}{account['balance']:,.2f}")
            balance_item.setForeground(QColor("#27ae60") if account["balance"] >= 0 else QColor("#e74c3c"))
            self.table.setItem(i, 2, balance_item)

            converted = self.converter.convert(account["balance"], account["currency"], base)
            converted_item = QTableWidgetItem(f"{base_symbol}{converted:,.2f}")
            converted_item.setForeground(QColor("#3498db"))
            self.table.setItem(i, 3, converted_item)

            self.table.setItem(i, 4, QTableWidgetItem(type_map.get(account["type"], account["type"])))

            notes_item = QTableWidgetItem(account.get("notes") or "")
            notes_item.setToolTip(account.get("notes") or "")
            self.table.setItem(i, 5, notes_item)

            btn_widget = QWidget()
            btn_layout = QHBoxLayout(btn_widget)
            btn_layout.setContentsMargins(4, 2, 4, 2)
            btn_layout.setSpacing(4)
            if account.get("is_receivable") or account.get("is_investment"):
                tag = QLabel("Auto")
                tag.setStyleSheet("color: #95a5a6; font-size: 11px; padding: 3px 8px;")
                btn_layout.addWidget(tag)
            else:
                edit_btn = QPushButton("Edit")
                edit_btn.setStyleSheet("QPushButton { background-color: #f39c12; color: white; border: none; padding: 3px 8px; border-radius: 3px; font-size: 11px; } QPushButton:hover { background-color: #e67e22; }")
                edit_btn.clicked.connect(lambda _, acc=account: self.edit_account(acc))
                btn_layout.addWidget(edit_btn)
                delete_btn = QPushButton("Delete")
                delete_btn.setStyleSheet("QPushButton { background-color: #e74c3c; color: white; border: none; padding: 3px 8px; border-radius: 3px; font-size: 11px; } QPushButton:hover { background-color: #c0392b; }")
                delete_btn.clicked.connect(lambda _, acc_id=account["id"]: self.delete_account(acc_id))
                btn_layout.addWidget(delete_btn)
            self.table.setCellWidget(i, 6, btn_widget)
            self.table.setRowHeight(i, 36)

        self.table.setUpdatesEnabled(True)
        self._adjust_table_height()

    def add_account(self):
        dialog = AccountDialog(self, db=self.db)
        if dialog.exec():
            account = dialog.get_account()
            acc_id = self.db.add_account(account)
            book = dialog.get_book_transaction()
            if book and book["amount"] != 0:
                self.db.add_transaction(Transaction(
                    account_id=acc_id,
                    category_id=0,
                    amount=abs(book["amount"]),
                    type=book["type"],
                    description=book["description"],
                    date=book["date"],
                ))
            self.refresh()

    def get_account_list(self):
        return self._compute()["accounts"]

    def transfer(self):
        dialog = TransferDialog(self, db=self.db, accounts=self.get_account_list())
        if dialog.exec():
            data = dialog.get_transfer()
            if data["from_id"] is None or data["to_id"] is None:
                QMessageBox.warning(self, "Transfer Failed", "Please select both accounts.")
                return
            try:
                self.db.transfer_between_accounts(data["from_id"], data["to_id"], data["amount"])
            except ValueError as e:
                QMessageBox.warning(self, "Transfer Failed", str(e))
                return
            self.refresh()

    def edit_account(self, account):
        if isinstance(account, dict):
            account = Account(
                id=account["id"], name=account["name"], currency=account["currency"],
                balance=account["balance"], account_type=account["type"],
                notes=account.get("notes", ""),
            )
        dialog = AccountDialog(self, account, db=self.db)
        if dialog.exec():
            self.db.update_account(dialog.get_account())
            self.refresh()

    def delete_account(self, account_id: int):
        reply = QMessageBox.question(
            self, "Confirm Delete", "Are you sure you want to delete this account?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.db.delete_account(account_id)
            self.refresh()


# ==========================================================================
# Transactions Tab
# ==========================================================================

class TransactionDialog(QDialog):
    def __init__(self, parent=None, db=None, transaction=None):
        super().__init__(parent)
        self.db = db
        self.transaction = transaction
        self.converter = CurrencyConverter()
        self.setWindowTitle("Edit Record" if transaction else "Add Record")
        self.setMinimumWidth(480)
        self.setStyleSheet(DIALOG_STYLE)
        self.setup_ui()

    def setup_ui(self):
        layout = QFormLayout(self)
        layout.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.type_combo = QComboBox()
        self.type_combo.addItem("Expense", "expense")
        self.type_combo.addItem("Income", "income")
        self.type_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.type_combo.setMinimumWidth(220)
        self.type_combo.currentIndexChanged.connect(self.on_type_changed)
        layout.addRow("Type:", self.type_combo)

        self.account_combo = QComboBox()
        self.account_combo.addItem("None", None)
        for account in self.db.get_accounts():
            self.account_combo.addItem(f"{account.name} ({account.currency})", account.id)
        self.account_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.account_combo.setMinimumWidth(220)
        self.account_combo.currentIndexChanged.connect(self._on_account_changed)
        layout.addRow("Account:", self.account_combo)

        self.currency_combo = QComboBox()
        self.currency_combo.addItems(self.db.get_currencies())
        self.currency_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.currency_combo.setMinimumWidth(220)
        self.currency_combo.currentIndexChanged.connect(self._update_rate)
        layout.addRow("Currency:", self.currency_combo)

        rate_widget = QWidget()
        rate_h = QHBoxLayout(rate_widget)
        rate_h.setContentsMargins(0, 0, 0, 0)
        self.rate_prefix = QLabel("1 " + self.db.get_base_currency() + " =")
        self.rate_prefix.setStyleSheet("font-size: 11px; color: #7f8c8d;")
        self.rate_spin = QDoubleSpinBox()
        self.rate_spin.setRange(0.0001, 999999)
        self.rate_spin.setDecimals(4)
        self.rate_spin.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.rate_spin.setSuffix(" " + self.db.get_base_currency())
        rate_h.addWidget(self.rate_prefix)
        rate_h.addWidget(self.rate_spin)
        rate_h.addStretch()
        layout.addRow("Rate (at entry):", rate_widget)

        self.category_combo = QComboBox()
        self.category_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.category_combo.setMinimumWidth(220)
        self.load_categories("expense")
        layout.addRow("Category:", self.category_combo)

        self.amount_spin = QDoubleSpinBox()
        self.amount_spin.setRange(0, 999999999)
        self.amount_spin.setDecimals(2)
        layout.addRow("Amount:", self.amount_spin)

        self.date_edit = QDateEdit()
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDate(QDate.currentDate())
        layout.addRow("Date:", self.date_edit)

        self.desc_edit = QTextEdit()
        self.desc_edit.setPlaceholderText("Add notes...")
        self.desc_edit.setMaximumHeight(100)
        layout.addRow("Notes:", self.desc_edit)

        if self.transaction:
            index = self.type_combo.findData(self.transaction.type)
            if index >= 0:
                self.type_combo.setCurrentIndex(index)
            acc_id = self.transaction.account_id if self.transaction.account_id else None
            acc_index = self.account_combo.findData(acc_id)
            if acc_index >= 0:
                self.account_combo.setCurrentIndex(acc_index)
            self.load_categories(self.transaction.type)
            cat_index = self.category_combo.findData(self.transaction.category_id)
            if cat_index >= 0:
                self.category_combo.setCurrentIndex(cat_index)
            self.amount_spin.setValue(self.transaction.amount)
            if self.transaction.date:
                self.date_edit.setDate(QDate.fromString(self.transaction.date, "yyyy-MM-dd"))
            self.desc_edit.setText(self.transaction.description)
            if self.transaction.currency:
                ci = self.currency_combo.findText(self.transaction.currency)
                if ci >= 0:
                    self.currency_combo.setCurrentIndex(ci)
        else:
            bi = self.currency_combo.findText(self.db.get_base_currency())
            if bi >= 0:
                self.currency_combo.setCurrentIndex(bi)

        self._update_rate()
        if self.transaction is not None and self.transaction.exchange_rate:
            self.rate_spin.setValue(self.transaction.exchange_rate)
        button_layout = QHBoxLayout()
        save_btn = QPushButton("Save")
        save_btn.clicked.connect(self.accept)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        button_layout.addWidget(save_btn)
        button_layout.addWidget(cancel_btn)
        layout.addRow(button_layout)

    def _on_account_changed(self, _index):
        acc_id = self.account_combo.currentData()
        if acc_id is not None:
            for a in self.db.get_accounts():
                if a.id == acc_id:
                    ci = self.currency_combo.findText(a.currency)
                    if ci >= 0:
                        self.currency_combo.setCurrentIndex(ci)
                    break
        self._update_rate()

    def _update_rate(self):
        cur = self.currency_combo.currentText()
        base = self.db.get_base_currency()
        try:
            rate = self.converter.get_rate(cur, base)
        except Exception:
            rate = 1.0
        if rate <= 0:
            rate = 1.0
        self.rate_prefix.setText(f"1 {base} =")
        self.rate_spin.setSuffix(" " + cur)
        self.rate_spin.setValue(rate)

    def on_type_changed(self, _index):
        self.load_categories(self.type_combo.currentData())

    def load_categories(self, type_filter):
        self.category_combo.clear()
        for cat in self.db.get_categories(type_filter):
            self.category_combo.addItem(f"{cat.icon} {cat.name}", cat.id)

    def get_transaction(self) -> Transaction:
        acc_id = self.account_combo.currentData()
        return Transaction(
            id=self.transaction.id if self.transaction else None,
            account_id=acc_id if acc_id is not None else 0,
            category_id=self.category_combo.currentData(),
            amount=self.amount_spin.value(),
            type=self.type_combo.currentData(),
            description=self.desc_edit.toPlainText(),
            date=self.date_edit.date().toString("yyyy-MM-dd"),
            currency=self.currency_combo.currentText(),
            exchange_rate=self.rate_spin.value(),
        )


class TransactionsTab(QWidget):
    def __init__(self, db):
        super().__init__()
        self.db = db
        self.converter = CurrencyConverter()
        self.setup_ui()

    def setup_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 10, 12, 10)

        header = QLabel("Transactions")
        _set_cjk_font(header)
        header.setStyleSheet("font-size: 20px; font-weight: bold; color: #2c3e50;")
        layout.addWidget(header)

        filter_frame = QFrame()
        filter_frame.setStyleSheet("QFrame { background-color: white; border-radius: 10px; padding: 10px 12px; }")
        filter_layout = QVBoxLayout(filter_frame)
        filter_layout.setContentsMargins(0, 0, 0, 0)
        filter_layout.setSpacing(8)

        filter_top = QHBoxLayout()
        filter_top.setSpacing(8)
        filter_lbl = QLabel("Filters")
        _set_cjk_font(filter_lbl)
        filter_lbl.setStyleSheet("font-size: 13px; font-weight: bold; color: #2c3e50;")
        filter_top.addWidget(filter_lbl)
        filter_top.addStretch()

        add_cond_btn = QPushButton("+ Add Condition")
        add_cond_btn.setStyleSheet(
            "QPushButton { background-color: #3498db; color: white; border: none; padding: 5px 12px; border-radius: 4px; font-size: 12px; }"
            "QPushButton:hover { background-color: #2980b9; }"
        )
        add_cond_btn.clicked.connect(self.add_condition)
        filter_top.addWidget(add_cond_btn)

        self.clear_cond_btn = QPushButton("Clear")
        self.clear_cond_btn.setStyleSheet(
            "QPushButton { background-color: #95a5a6; color: white; border: none; padding: 5px 12px; border-radius: 4px; font-size: 12px; }"
            "QPushButton:hover { background-color: #7f8c8d; }"
        )
        self.clear_cond_btn.clicked.connect(self.clear_conditions)
        filter_top.addWidget(self.clear_cond_btn)
        filter_layout.addLayout(filter_top)

        self.chips_layout = QHBoxLayout()
        self.chips_layout.setSpacing(6)
        self.chips_layout.setContentsMargins(0, 0, 0, 0)
        self.chips_layout.addStretch()
        filter_layout.addLayout(self.chips_layout)
        self.conditions = []
        self._render_chips()
        layout.addWidget(filter_frame)

        stats_frame = QFrame()
        stats_frame.setStyleSheet("QFrame { background-color: white; border-radius: 10px; padding: 8px 12px; }")
        stats_layout = QHBoxLayout(stats_frame)
        stats_layout.setContentsMargins(0, 0, 0, 0)
        stats_layout.setSpacing(6)

        def make_stat(label_text, value_color):
            container = QVBoxLayout()
            container.setSpacing(1)
            lbl = QLabel(label_text)
            _set_cjk_font(lbl)
            lbl.setStyleSheet("font-size: 12px; color: #7f8c8d;")
            val = QLabel("0")
            _set_cjk_font(val)
            val.setStyleSheet(f"font-size: 18px; font-weight: bold; color: {value_color};")
            container.addWidget(lbl)
            container.addWidget(val)
            stats_layout.addLayout(container)
            return val

        self.records_value = make_stat("Records", "#2c3e50")
        self.income_value = make_stat("Income", "#27ae60")
        self.expense_value = make_stat("Expense", "#e74c3c")
        self.net_value = make_stat("Net", "#3498db")
        layout.addWidget(stats_frame)

        btn_layout = QHBoxLayout()
        add_btn = QPushButton("+ Add Transaction")
        add_btn.setStyleSheet(
            "QPushButton { background-color: #3498db; color: white; border: none; padding: 7px 16px; border-radius: 5px; font-size: 13px; }"
            "QPushButton:hover { background-color: #2980b9; }"
        )
        add_btn.clicked.connect(self.add_transaction)
        btn_layout.addWidget(add_btn)
        btn_layout.addStretch()
        layout.addLayout(btn_layout)

        self.table = QTableWidget()
        self.table.setColumnCount(8)
        self.table.setHorizontalHeaderLabels(
            ["Date", "Type", "Category", "Amount", "Converted", "Account", "Notes", "Actions"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setStyleSheet("""
            QTableWidget { background-color: white; border-radius: 10px; gridline-color: #ecf0f1; }
            QHeaderView::section { background-color: #f8f9fa; padding: 10px; border: none; font-weight: bold; }
        """)
        self._sort_col = None
        self._sort_order = Qt.SortOrder.AscendingOrder
        layout.addWidget(self.table)
        enable_sort_filter(
            self.table, "transactions_table",
            action_col=self.table.columnCount() - 1, layout=layout,
            enable_filter=False, on_sort_change=self._apply_sort,
        )

        scroll.setWidget(content)
        outer.addWidget(scroll)

    def _sort_key(self, item):
        trans, converted = item
        c = self._sort_col
        if c == 0:
            return trans.get("date", "")
        if c == 1:
            return trans.get("type", "")
        if c == 2:
            return (trans.get("category_name") or "").lower()
        if c in (3, 4):
            return converted
        if c == 5:
            return (trans.get("account_name") or "").lower()
        if c == 6:
            return (trans.get("description") or "").lower()
        return trans.get("date", "")

    def _apply_sort(self, col, order):
        self._sort_col = col
        self._sort_order = order
        self.refresh()

    def refresh(self):
        raw = self.db.get_transactions()
        raw.sort(key=lambda t: (t.get("date", ""), t.get("id", 0)))
        base_symbol = currency_symbol(self.db.get_base_currency())

        filtered = []
        for trans in raw:
            converted = trans.get("base_amount", trans["amount"])
            ok = True
            for cond in self.conditions:
                f, v = cond["field"], cond["value"]
                if f == "account" and trans.get("account_id") != v:
                    ok = False; break
                elif f == "type" and trans["type"] != v:
                    ok = False; break
                elif f == "category" and trans.get("category_id") != v:
                    ok = False; break
                elif f == "note" and v.lower() not in (trans.get("description") or "").lower():
                    ok = False; break
                elif f == "date_from" and trans.get("date", "") < v:
                    ok = False; break
                elif f == "date_to" and trans.get("date", "") > v:
                    ok = False; break
                elif f == "amount_min" and converted < v:
                    ok = False; break
                elif f == "amount_max" and converted > v:
                    ok = False; break
            if ok:
                filtered.append((trans, converted))

        if self._sort_col is not None:
            filtered.sort(key=self._sort_key, reverse=(self._sort_order == Qt.SortOrder.DescendingOrder))
        else:
            filtered.sort(key=lambda it: (it[0].get("date", ""), it[0].get("id", 0)))

        total_income = 0.0
        total_expense = 0.0
        self.table.setUpdatesEnabled(False)
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(filtered))

        for i, (trans, converted_amount) in enumerate(filtered):
            self.table.setItem(i, 0, QTableWidgetItem(trans.get("date", "")))

            is_inc = trans["type"] == "income"
            fg = QColor("#27ae60") if is_inc else QColor("#e74c3c")

            type_item = QTableWidgetItem("Income" if is_inc else "Expense")
            type_item.setForeground(fg)
            self.table.setItem(i, 1, type_item)

            self.table.setItem(i, 2, QTableWidgetItem(
                f"{trans.get('category_icon', '')} {trans.get('category_name', '')}"
            ))

            amount_item = QTableWidgetItem(f"{trans['amount']:,.2f} {trans['currency']}")
            amount_item.setForeground(fg)
            if is_inc:
                total_income += converted_amount
            else:
                total_expense += converted_amount
            self.table.setItem(i, 3, amount_item)

            converted_item = QTableWidgetItem(f"{base_symbol}{converted_amount:,.2f}")
            converted_item.setToolTip(f"= {trans['amount']:,.2f} {trans['currency']} × rate-at-entry")
            converted_item.setForeground(fg)
            self.table.setItem(i, 4, converted_item)

            account_name = trans.get("account_name", "") or ""
            self.table.setItem(i, 5, QTableWidgetItem(account_name if account_name else "--"))

            desc_item = QTableWidgetItem(trans.get("description", ""))
            desc_item.setToolTip(trans.get("description", ""))
            self.table.setItem(i, 6, desc_item)

            btn_widget = QWidget()
            btn_layout = QHBoxLayout(btn_widget)
            btn_layout.setContentsMargins(5, 5, 5, 5)
            edit_btn = QPushButton("Edit")
            edit_btn.setStyleSheet("QPushButton { background-color: #f39c12; color: white; border: none; padding: 5px 10px; border-radius: 3px; } QPushButton:hover { background-color: #e67e22; }")
            edit_btn.clicked.connect(lambda _, t=trans: self.edit_transaction(t))
            btn_layout.addWidget(edit_btn)
            delete_btn = QPushButton("Delete")
            delete_btn.setStyleSheet("QPushButton { background-color: #e74c3c; color: white; border: none; padding: 5px 10px; border-radius: 3px; } QPushButton:hover { background-color: #c0392b; }")
            delete_btn.clicked.connect(lambda _, t_id=trans["id"]: self.delete_transaction(t_id))
            btn_layout.addWidget(delete_btn)
            self.table.setCellWidget(i, 7, btn_widget)
            self.table.setRowHeight(i, 40)

        self.table.setUpdatesEnabled(True)
        self.records_value.setText(str(len(filtered)))
        self.income_value.setText(f"{base_symbol}{total_income:,.2f}")
        self.expense_value.setText(f"{base_symbol}{total_expense:,.2f}")
        self.net_value.setText(f"{base_symbol}{total_income - total_expense:,.2f}")

    def add_condition(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Add Filter Condition")
        dlg.setMinimumWidth(340)
        dlg.setStyleSheet(DIALOG_STYLE)
        layout = QFormLayout(dlg)
        layout.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        field_combo = QComboBox()
        for label, key in (
            ("Account", "account"), ("Type", "type"), ("Category", "category"),
            ("Note contains", "note"), ("Date from", "date_from"), ("Date to", "date_to"),
            ("Amount min", "amount_min"), ("Amount max", "amount_max"),
        ):
            field_combo.addItem(label, key)
        layout.addRow("Field:", field_combo)

        holder = QWidget()
        hlayout = QHBoxLayout(holder)
        hlayout.setContentsMargins(0, 0, 0, 0)
        value_ref = {}

        def build_value(field):
            while hlayout.count():
                w = hlayout.takeAt(0).widget()
                if w is not None:
                    w.deleteLater()
            if field == "account":
                w = QComboBox()
                for a in self.db.get_accounts():
                    w.addItem(f"{a.name} ({a.currency})", a.id)
            elif field == "type":
                w = QComboBox()
                w.addItem("Income", "income")
                w.addItem("Expense", "expense")
            elif field == "category":
                w = QComboBox()
                for c in self.db.get_categories("expense") + self.db.get_categories("income"):
                    w.addItem(f"{c.icon} {c.name}", c.id)
            elif field == "note":
                w = QLineEdit()
                w.setPlaceholderText("text to match...")
            elif field in ("date_from", "date_to"):
                w = QDateEdit()
                w.setCalendarPopup(True)
                w.setDate(QDate.currentDate())
            else:
                w = QDoubleSpinBox()
                w.setRange(0, 999999999)
                w.setDecimals(2)
            w.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            hlayout.addWidget(w)
            value_ref["widget"] = w
            value_ref["field"] = field

        field_combo.currentIndexChanged.connect(lambda _i: build_value(field_combo.currentData()))
        build_value(field_combo.currentData())
        layout.addRow("Value:", holder)

        btns = QHBoxLayout()
        ok = QPushButton("Add")
        ok.clicked.connect(dlg.accept)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(dlg.reject)
        btns.addWidget(ok)
        btns.addWidget(cancel)
        layout.addRow(btns)

        if not dlg.exec():
            return
        f = field_combo.currentData()
        w = value_ref["widget"]
        if f == "account":
            val = w.currentData()
            if val is None:
                return
            display = f"Account = {w.currentText()}"
        elif f == "type":
            val = w.currentData()
            display = f"Type = {w.currentText()}"
        elif f == "category":
            val = w.currentData()
            if val is None:
                return
            display = f"Category = {w.currentText()}"
        elif f == "note":
            val = w.text().strip()
            if not val:
                return
            display = f"Note ~ {val}"
        elif f in ("date_from", "date_to"):
            val = w.date().toString("yyyy-MM-dd")
            display = f"Date {'≥' if f == 'date_from' else '≤'} {val}"
        else:
            val = w.value()
            display = f"Amount {'≥' if f == 'amount_min' else '≤'} {val:,.2f}"

        self.conditions.append({"field": f, "value": val, "display": display})
        self._render_chips()
        self.refresh()

    def _render_chips(self):
        while self.chips_layout.count():
            w = self.chips_layout.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        if not self.conditions:
            empty = QLabel("No filters applied")
            _set_cjk_font(empty)
            empty.setStyleSheet("font-size: 11px; color: #bdc3c7;")
            self.chips_layout.addWidget(empty)
            return
        for idx, cond in enumerate(self.conditions):
            chip = QWidget()
            cl = QHBoxLayout(chip)
            cl.setContentsMargins(8, 3, 8, 3)
            cl.setSpacing(4)
            chip.setStyleSheet("background-color: #ecf0f1; border-radius: 10px;")
            lbl = QLabel(cond["display"])
            _set_cjk_font(lbl)
            lbl.setStyleSheet("font-size: 11px; color: #2c3e50;")
            cl.addWidget(lbl)
            x = QPushButton("✕")
            x.setFixedSize(16, 16)
            x.setStyleSheet(
                "QPushButton { background-color: #bdc3c7; color: white; border: none; border-radius: 8px; font-size: 10px; }"
                "QPushButton:hover { background-color: #e74c3c; }"
            )
            x.clicked.connect(lambda _, i=idx: self.remove_condition(i))
            cl.addWidget(x)
            self.chips_layout.addWidget(chip)
        self.chips_layout.addStretch()

    def remove_condition(self, index):
        if 0 <= index < len(self.conditions):
            self.conditions.pop(index)
        self._render_chips()
        self.refresh()

    def clear_conditions(self):
        self.conditions = []
        self._render_chips()
        self.refresh()

    def add_transaction(self):
        dialog = TransactionDialog(self, self.db)
        if dialog.exec():
            self.db.add_transaction(dialog.get_transaction())
            self.refresh()

    def edit_transaction(self, transaction):
        if isinstance(transaction, dict):
            transaction = Transaction(
                id=transaction.get("id"),
                account_id=transaction.get("account_id", 0),
                category_id=transaction.get("category_id", 0),
                amount=transaction.get("amount", 0),
                type=transaction.get("type", "expense"),
                description=transaction.get("description", ""),
                date=transaction.get("date", ""),
                currency=transaction.get("currency", ""),
                exchange_rate=transaction.get("exchange_rate"),
            )
        dialog = TransactionDialog(self, self.db, transaction)
        if dialog.exec():
            self.db.update_transaction(dialog.get_transaction())
            self.refresh()

    def delete_transaction(self, transaction_id):
        reply = QMessageBox.question(
            self, "Confirm Delete", "Are you sure you want to delete this record?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.db.delete_transaction(transaction_id)
            self.refresh()


# ==========================================================================
# Debts & Credits Tab
# ==========================================================================

class DebtDialog(QDialog):
    def __init__(self, parent=None, debt: Debt = None, party: str = None):
        super().__init__(parent)
        self.debt = debt
        self.db = parent.db if parent is not None else None
        if debt is not None:
            self._party = debt.debtor or "me"
        elif party in ("me", "other"):
            self._party = party
        else:
            self._party = "me"
        self.converter = CurrencyConverter()
        verb = "Edit " if debt is not None else "Add "
        self.setWindowTitle(verb + ("Credit" if self._party == "other" else "Debt"))
        self.setMinimumWidth(450)
        self.setStyleSheet(DIALOG_STYLE)
        self.setup_ui()

    def setup_ui(self):
        layout = QFormLayout(self)

        name_label = "Creditor:" if self._party == "me" else "Debtor:"
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(
            "e.g. Bank, Friend" if self._party == "me" else "e.g. John, Company"
        )
        layout.addRow(name_label, self.name_edit)

        party_note = (
            "You are the debtor (I owe this)." if self._party == "me"
            else "You are the creditor (owed to you)."
        )
        party_label = QLabel(party_note)
        party_label.setStyleSheet("font-size: 11px; color: #7f8c8d;")
        layout.addRow(party_label)

        self.total_amount_spin = QDoubleSpinBox()
        self.total_amount_spin.setRange(0, 999999999)
        self.total_amount_spin.setDecimals(2)
        layout.addRow("Total Amount:", self.total_amount_spin)

        self.paid_amount_spin = QDoubleSpinBox()
        self.paid_amount_spin.setRange(0, 999999999)
        self.paid_amount_spin.setDecimals(2)
        layout.addRow("Paid Amount:", self.paid_amount_spin)

        self.interest_rate_spin = QDoubleSpinBox()
        self.interest_rate_spin.setRange(0, 100)
        self.interest_rate_spin.setDecimals(2)
        self.interest_rate_spin.setSuffix("%")
        layout.addRow("Interest Rate:", self.interest_rate_spin)

        self.currency_combo = QComboBox()
        self.currency_combo.addItems(self.db.get_currencies())
        bi = self.currency_combo.findText(self.db.get_base_currency())
        if bi >= 0:
            self.currency_combo.setCurrentIndex(bi)
        layout.addRow("Currency:", self.currency_combo)

        self.start_date_edit = QDateEdit()
        self.start_date_edit.setCalendarPopup(True)
        self.start_date_edit.setDate(QDate.currentDate())
        layout.addRow("Start Date:", self.start_date_edit)

        self.due_check = QCheckBox("Set due date")
        self.due_check.setStyleSheet("font-size: 12px;")
        layout.addRow(self.due_check)
        self.due_date_edit = QDateEdit()
        self.due_date_edit.setCalendarPopup(True)
        self.due_date_edit.setDate(QDate.currentDate().addYears(1))
        self.due_date_edit.setEnabled(False)
        self.due_check.toggled.connect(lambda on: self.due_date_edit.setEnabled(on))
        layout.addRow("Due Date:", self.due_date_edit)

        self.completed_check = QCheckBox("Completed (excluded from totals)")
        layout.addRow(self.completed_check)

        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText("optional note...")
        layout.addRow("Note:", self.note_edit)

        if self.debt:
            self.name_edit.setText(self.debt.name)
            self.total_amount_spin.setValue(self.debt.total_amount)
            self.paid_amount_spin.setValue(self.debt.paid_amount)
            self.interest_rate_spin.setValue(self.debt.interest_rate)
            curr_index = self.currency_combo.findText(self.debt.currency)
            if curr_index >= 0:
                self.currency_combo.setCurrentIndex(curr_index)
            if self.debt.start_date:
                self.start_date_edit.setDate(QDate.fromString(self.debt.start_date, "yyyy-MM-dd"))
            if self.debt.due_date:
                self.due_check.setChecked(True)
                self.due_date_edit.setEnabled(True)
                self.due_date_edit.setDate(QDate.fromString(self.debt.due_date, "yyyy-MM-dd"))
            else:
                self.due_check.setChecked(False)
                self.due_date_edit.setEnabled(False)
            self.completed_check.setChecked(bool(self.debt.completed))
            self.note_edit.setText(self.debt.note or "")

        button_layout = QHBoxLayout()
        save_btn = QPushButton("Save")
        save_btn.clicked.connect(self.accept)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        button_layout.addWidget(save_btn)
        button_layout.addWidget(cancel_btn)
        layout.addRow(button_layout)

    def get_debt(self) -> Debt:
        due_date = self.due_date_edit.date().toString("yyyy-MM-dd") if self.due_check.isChecked() else ""
        return Debt(
            id=self.debt.id if self.debt else None,
            name=self.name_edit.text(),
            total_amount=self.total_amount_spin.value(),
            paid_amount=self.paid_amount_spin.value(),
            interest_rate=self.interest_rate_spin.value(),
            currency=self.currency_combo.currentText(),
            start_date=self.start_date_edit.date().toString("yyyy-MM-dd"),
            due_date=due_date,
            completed=self.completed_check.isChecked(),
            debtor=self._party,
            note=self.note_edit.text().strip(),
        )


class DebtsTab(QWidget):
    def __init__(self, db):
        super().__init__()
        self.db = db
        self.converter = CurrencyConverter()
        self.setup_ui()

    def setup_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 10, 12, 10)

        header = QLabel("Debts & Credits")
        _set_cjk_font(header)
        header.setStyleSheet("font-size: 20px; font-weight: bold; color: #2c3e50;")
        layout.addWidget(header)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)

        stats_frame = QFrame()
        stats_frame.setObjectName("debts_stats_frame")
        stats_frame.setStyleSheet("#debts_stats_frame { background-color: white; border-radius: 10px; }")
        stats_frame.setMinimumHeight(230)
        stats_layout = QVBoxLayout(stats_frame)
        stats_layout.setContentsMargins(16, 14, 16, 14)
        stats_layout.setSpacing(12)

        def make_stat(title, color):
            c = QVBoxLayout()
            c.setSpacing(2)
            lbl = QLabel(title)
            _set_cjk_font(lbl)
            lbl.setStyleSheet("font-size: 11px; color: #7f8c8d; background: transparent; padding: 0px;")
            val = QLabel("HK$ 0.00")
            _set_cjk_font(val)
            val.setStyleSheet(f"font-size: 18px; font-weight: bold; color: {color}; background: transparent; padding: 2px 0px;")
            val.setMinimumHeight(30)
            val.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            c.addWidget(lbl)
            c.addWidget(val)
            stats_layout.addLayout(c)
            return val

        self.total_debt_value = make_stat("Debt (I owe)", "#e74c3c")
        self.remaining_value = make_stat("Remaining (I owe)", "#f39c12")
        self.receivable_value = make_stat("Receivable (owed to me)", "#27ae60")
        top_row.addWidget(stats_frame, 1)

        def make_pie_card(title):
            card = QFrame()
            card.setStyleSheet("QFrame { background-color: white; border-radius: 10px; padding: 4px; }")
            card.setFixedHeight(230)
            vl = QVBoxLayout(card)
            vl.setContentsMargins(0, 0, 0, 0)
            vl.setSpacing(2)
            t = QLabel(title)
            _set_cjk_font(t)
            t.setStyleSheet("font-size: 12px; font-weight: bold; color: #2c3e50;")
            vl.addWidget(t)
            canvas = MplCanvas(Figure(figsize=(3.2, 2.2)))
            canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            vl.addWidget(canvas, 1)
            return card, canvas

        owed_card, self.owed_canvas = make_pie_card("Debt Composition")
        owing_card, self.owing_canvas = make_pie_card("Credit Composition")
        top_row.addWidget(owed_card, 1)
        top_row.addWidget(owing_card, 1)
        layout.addLayout(top_row)

        btn_layout = QHBoxLayout()
        add_debt_btn = QPushButton("+ Add Debt")
        add_debt_btn.setStyleSheet("QPushButton { background-color: #3498db; color: white; border: none; padding: 7px 16px; border-radius: 5px; font-size: 13px; } QPushButton:hover { background-color: #2980b9; }")
        add_debt_btn.clicked.connect(lambda: self.add_debt("me"))
        btn_layout.addWidget(add_debt_btn)

        add_credit_btn = QPushButton("+ Add Credit")
        add_credit_btn.setStyleSheet("QPushButton { background-color: #27ae60; color: white; border: none; padding: 7px 16px; border-radius: 5px; font-size: 13px; } QPushButton:hover { background-color: #1e8449; }")
        add_credit_btn.clicked.connect(lambda: self.add_debt("other"))
        btn_layout.addWidget(add_credit_btn)
        btn_layout.addStretch()
        layout.addLayout(btn_layout)

        self.table = QTableWidget()
        self.table.setColumnCount(10)
        self.table.setHorizontalHeaderLabels([
            "Name", "Total", "Paid", "Remaining", "Remaining (Base)",
            "Rate", "Due Date", "Note", "Progress", "Actions",
        ])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setStyleSheet("""
            QTableWidget { background-color: white; border-radius: 10px; gridline-color: #ecf0f1; }
            QHeaderView::section { background-color: #f8f9fa; padding: 10px; border: none; font-weight: bold; }
        """)
        self._sort_col = None
        self._sort_order = Qt.SortOrder.AscendingOrder
        layout.addWidget(self.table)
        enable_sort_filter(
            self.table, "debts_table",
            action_col=self.table.columnCount() - 1, layout=layout,
            enable_filter=False, on_sort_change=self._apply_sort,
        )

        scroll.setWidget(content)
        outer.addWidget(scroll)

    def _sort_debts(self, debts, base_currency):
        if not debts:
            return debts
        done = [d for d in debts if getattr(d, "completed", False)]
        active = [d for d in debts if not getattr(d, "completed", False)]
        col = self._sort_col
        if col is None:
            return active + done
        if col == 0:
            key = lambda d: d.name
        elif col == 1:
            key = lambda d: d.total_amount
        elif col == 2:
            key = lambda d: d.paid_amount
        elif col == 3:
            key = lambda d: d.total_amount - d.paid_amount
        elif col == 4:
            key = lambda d: self.converter.convert(d.total_amount - d.paid_amount, d.currency, base_currency)
        elif col == 5:
            key = lambda d: d.interest_rate
        elif col == 6:
            key = lambda d: d.due_date or ""
        elif col == 7:
            key = lambda d: d.note or ""
        else:
            return active + done
        reverse = (self._sort_order == Qt.SortOrder.DescendingOrder)
        return sorted(active, key=key, reverse=reverse) + sorted(done, key=key, reverse=reverse)

    def _apply_sort(self, col, order):
        self._sort_col = col
        self._sort_order = order
        self.refresh()

    def refresh(self):
        base_currency = self.db.get_base_currency()
        base_symbol = currency_symbol(base_currency)

        debts = self._sort_debts(self.db.get_debts(), base_currency)
        self.table.setUpdatesEnabled(False)
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(debts))

        me_debt = 0.0
        me_paid = 0.0
        other_receivable = 0.0
        me_owed = []
        other_owed = []
        today = QDate.currentDate()

        for i, debt in enumerate(debts):
            done = bool(getattr(debt, "completed", False))
            gray = QColor("#bdc3c7") if done else None
            party = getattr(debt, "debtor", "me")

            self.table.setItem(i, 0, QTableWidgetItem(("✓ " + debt.name) if done else debt.name))

            debt_symbol = currency_symbol(debt.currency)
            self.table.setItem(i, 1, QTableWidgetItem(f"{debt_symbol}{debt.total_amount:,.2f}"))
            self.table.setItem(i, 2, QTableWidgetItem(f"{debt_symbol}{debt.paid_amount:,.2f}"))

            remaining = debt.total_amount - debt.paid_amount
            remaining_item = QTableWidgetItem(f"{debt_symbol}{remaining:,.2f}")
            if not done:
                remaining_item.setForeground(QColor("#e74c3c" if party == "me" else "#27ae60"))
            self.table.setItem(i, 3, remaining_item)

            converted_remaining = self.converter.convert(remaining, debt.currency, base_currency)
            conv_item = QTableWidgetItem(f"{base_symbol}{converted_remaining:,.2f}")
            if not done:
                conv_item.setForeground(QColor("#e74c3c" if party == "me" else "#27ae60"))
            self.table.setItem(i, 4, conv_item)

            self.table.setItem(i, 5, QTableWidgetItem(f"{debt.interest_rate:.2f}%"))

            due_item = QTableWidgetItem(debt.due_date or "--")
            if not done and debt.due_date:
                try:
                    if QDate.fromString(debt.due_date, "yyyy-MM-dd") < today:
                        due_item.setForeground(QColor("#e74c3c"))
                except Exception:
                    pass
            self.table.setItem(i, 6, due_item)

            note_item = QTableWidgetItem(debt.note or "")
            note_item.setToolTip(debt.note or "")
            self.table.setItem(i, 7, note_item)

            progress_widget = QWidget()
            progress_layout = QVBoxLayout(progress_widget)
            progress_layout.setContentsMargins(10, 5, 10, 5)
            progress_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

            progress_bar = QProgressBar()
            progress_bar.setRange(0, 100)
            if done:
                progress = 100
            elif debt.total_amount > 0:
                progress = int((debt.paid_amount / debt.total_amount) * 100)
            else:
                progress = 0
            progress_bar.setValue(progress)
            progress_bar.setTextVisible(True)
            progress_bar.setFormat(f"{progress}%")
            chunk = "#bdc3c7" if done else ("#27ae60" if progress >= 100 else "#3498db")
            progress_bar.setStyleSheet(f"""
                QProgressBar {{ border: none; background-color: #ecf0f1; border-radius: 8px; height: 16px; text-align: center; }}
                QProgressBar::chunk {{ background-color: {chunk}; border-radius: 8px; }}
            """)
            progress_layout.addWidget(progress_bar)
            self.table.setCellWidget(i, 8, progress_widget)

            btn_widget = QWidget()
            btn_layout = QHBoxLayout(btn_widget)
            btn_layout.setContentsMargins(5, 5, 5, 5)
            edit_btn = QPushButton("Edit")
            edit_btn.setStyleSheet("QPushButton { background-color: #f39c12; color: white; border: none; padding: 5px 10px; border-radius: 3px; } QPushButton:hover { background-color: #e67e22; }")
            edit_btn.clicked.connect(lambda _, d=debt: self.edit_debt(d))
            btn_layout.addWidget(edit_btn)
            delete_btn = QPushButton("Delete")
            delete_btn.setStyleSheet("QPushButton { background-color: #e74c3c; color: white; border: none; padding: 5px 10px; border-radius: 3px; } QPushButton:hover { background-color: #c0392b; }")
            delete_btn.clicked.connect(lambda _, d_id=debt.id: self.delete_debt(d_id))
            btn_layout.addWidget(delete_btn)
            self.table.setCellWidget(i, 9, btn_widget)
            self.table.setRowHeight(i, 44)

            if gray is not None:
                for c in range(self.table.columnCount()):
                    item = self.table.item(i, c)
                    if item is not None:
                        item.setForeground(gray)

            if not done:
                converted = self.converter.convert(remaining, debt.currency, base_currency)
                if party == "other":
                    other_receivable += converted
                    other_owed.append((debt.name, converted))
                else:
                    me_debt += self.converter.convert(debt.total_amount, debt.currency, base_currency)
                    me_paid += self.converter.convert(debt.paid_amount, debt.currency, base_currency)
                    me_owed.append((debt.name, converted))

        self.table.setUpdatesEnabled(True)
        self.total_debt_value.setText(f"{base_symbol}{me_debt:,.2f}")
        self.receivable_value.setText(f"{base_symbol}{other_receivable:,.2f}")
        self.remaining_value.setText(f"{base_symbol}{me_debt - me_paid:,.2f}")

        def _agg(entries):
            merged = {}
            for nm, amt in entries:
                merged[nm] = merged.get(nm, 0.0) + amt
            return list(merged.items())

        me_owed = _agg(me_owed)
        other_owed = _agg(other_owed)
        self._draw_composition_pie(
            self.owed_canvas, me_owed, sum(a for _, a in me_owed),
            ["#e74c3c", "#f39c12", "#3498db", "#9b59b6", "#1abc9c", "#95a5a6"],
            unit=base_symbol,
        )
        self._draw_composition_pie(
            self.owing_canvas, other_owed, sum(a for _, a in other_owed),
            ["#27ae60", "#16a085", "#2980b9", "#8e44ad", "#d35400", "#7f8c8d"],
            unit=base_symbol,
        )

    def _draw_composition_pie(self, canvas, entries, total, palette, unit=""):
        canvas.figure.clear()
        ax = canvas.figure.add_subplot(111)
        ax.set_axis_off()
        if not entries or total <= 0:
            ax.text(0.5, 0.5, "No data", ha="center", va="center", fontsize=11, color="#bdc3c7")
            canvas.draw()
            return
        ranked = sorted(entries, key=lambda x: -x[1])
        top = ranked[:5]
        rest = sum(a for _, a in ranked[5:])
        names = [n for n, _ in top]
        sizes = [a for _, a in top]
        if rest > 0:
            names.append("Other")
            sizes.append(rest)
        wedge_labels = [
            f"{nm}  {unit}{a:,.0f}" if (total and (a / total * 100) >= 5.0) else ""
            for nm, a in zip(names, sizes)
        ]
        colors = palette[:len(sizes)]
        wedges, _, autotexts = ax.pie(
            sizes, colors=colors, startangle=90, radius=0.82,
            labels=wedge_labels, labeldistance=1.04,
            autopct=lambda p: f"{p:.1f}%" if p >= 5.0 else "", pctdistance=0.52,
            textprops={"fontsize": 8, "color": "#2c3e50"},
            wedgeprops={"linewidth": 0.5, "edgecolor": "white"},
        )
        for t in autotexts:
            t.set_color("white")
            t.set_fontsize(8)
            t.set_path_effects([pe.withStroke(linewidth=2, foreground="#2c3e50")])
        ax.set_aspect("equal")
        ax.set_position([0.0, 0.0, 1.0, 1.0])
        enable_pie_hover(canvas.figure, ax, wedges, names, sizes, total, unit)
        canvas.draw()

    def add_debt(self, party="me"):
        dialog = DebtDialog(self, party=party)
        if dialog.exec():
            self.db.add_debt(dialog.get_debt())
            self.refresh()

    def edit_debt(self, debt: Debt):
        dialog = DebtDialog(self, debt)
        if dialog.exec():
            self.db.update_debt(dialog.get_debt())
            self.refresh()

    def delete_debt(self, debt_id: int):
        reply = QMessageBox.question(
            self, "Confirm Delete", "Are you sure you want to delete this debt?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.db.delete_debt(debt_id)
            self.refresh()


# ==========================================================================
# Notes Tab
# ==========================================================================

class NotesTab(QWidget):
    def __init__(self, db):
        super().__init__()
        self.db = db
        self.setup_ui()
        self.refresh()

    def setup_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(8)

        header_row = QHBoxLayout()
        header = QLabel("Notes")
        _set_cjk_font(header)
        header.setStyleSheet("font-size: 20px; font-weight: bold; color: #2c3e50;")
        header_row.addWidget(header)
        header_row.addStretch()
        add_btn = QPushButton("+ Add Note")
        add_btn.setStyleSheet(
            "QPushButton { background-color: #27ae60; color: white; border: none; padding: 7px 18px; border-radius: 5px; font-size: 13px; }"
            "QPushButton:hover { background-color: #1e8449; }"
        )
        add_btn.clicked.connect(self._add_note)
        header_row.addWidget(add_btn)
        outer.addLayout(header_row)

        self.note_list = QListWidget()
        self.note_list.setStyleSheet("""
            QListWidget { background-color: white; border: 1px solid #ecf0f1; border-radius: 8px; padding: 4px; }
            QListWidget::item { padding: 8px; border-bottom: 1px solid #f1f2f6; }
            QListWidget::item:selected { background-color: #eaf4fc; color: #2c3e50; }
        """)
        self.note_list.itemDoubleClicked.connect(lambda _: self._edit_note())
        outer.addWidget(self.note_list, 1)

        btn_row = QHBoxLayout()
        edit_btn = QPushButton("Edit")
        edit_btn.setStyleSheet("QPushButton { background-color: #f39c12; color: white; border: none; padding: 6px 20px; border-radius: 5px; font-size: 13px; } QPushButton:hover { background-color: #e67e22; }")
        edit_btn.clicked.connect(self._edit_note)
        del_btn = QPushButton("Delete")
        del_btn.setStyleSheet("QPushButton { background-color: #e74c3c; color: white; border: none; padding: 6px 20px; border-radius: 5px; font-size: 13px; } QPushButton:hover { background-color: #c0392b; }")
        del_btn.clicked.connect(self._delete_note)
        btn_row.addStretch()
        btn_row.addWidget(edit_btn)
        btn_row.addWidget(del_btn)
        outer.addLayout(btn_row)

    @staticmethod
    def _preview(content):
        first = (content or "").strip().splitlines()
        if not first:
            return "(empty note)"
        line = first[0]
        return line if len(line) <= 60 else line[:60] + "…"

    def refresh(self):
        self.note_list.clear()
        for n in self.db.get_notes():
            item = QListWidgetItem(self._preview(n["content"]))
            item.setData(Qt.ItemDataRole.UserRole, n["id"])
            self.note_list.addItem(item)

    def _selected_id(self):
        item = self.note_list.currentItem()
        return None if item is None else item.data(Qt.ItemDataRole.UserRole)

    def _note_dialog(self, content=""):
        dlg = QDialog(self)
        dlg.setWindowTitle("Note" if content else "New Note")
        dlg.setMinimumWidth(420)
        dlg.setMinimumHeight(260)
        layout = QVBoxLayout(dlg)
        editor = QTextEdit()
        editor.setAcceptRichText(False)
        editor.setPlainText(content)
        _set_cjk_font(editor)
        editor.setStyleSheet(
            "QTextEdit { background-color: white; border: 1px solid #ecf0f1; border-radius: 8px; font-size: 13px; padding: 10px; }"
        )
        layout.addWidget(editor)
        btns = QHBoxLayout()
        save = QPushButton("Save")
        save.setStyleSheet("QPushButton { background-color: #3498db; color: white; border: none; padding: 7px 20px; border-radius: 5px; font-size: 13px; } QPushButton:hover { background-color: #2980b9; }")
        save.clicked.connect(dlg.accept)
        cancel = QPushButton("Cancel")
        cancel.setStyleSheet("QPushButton { background-color: #95a5a6; color: white; border: none; padding: 7px 20px; border-radius: 5px; font-size: 13px; } QPushButton:hover { background-color: #7f8c8d; }")
        cancel.clicked.connect(dlg.reject)
        btns.addStretch()
        btns.addWidget(save)
        btns.addWidget(cancel)
        layout.addLayout(btns)
        return editor.toPlainText() if dlg.exec() else None

    def _add_note(self):
        text = self._note_dialog("")
        if text is not None and text.strip():
            self.db.add_note(text)
            self.refresh()

    def _edit_note(self):
        nid = self._selected_id()
        if nid is None:
            return
        notes = [n for n in self.db.get_notes() if n["id"] == nid]
        if not notes:
            return
        text = self._note_dialog(notes[0]["content"])
        if text is not None:
            self.db.update_note(nid, text)
            self.refresh()

    def _delete_note(self):
        nid = self._selected_id()
        if nid is None:
            return
        if QMessageBox.question(
            self, "Confirm", "Delete this note?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self.db.delete_note(nid)
            self.refresh()


# ==========================================================================
# SQL Console Tab
# ==========================================================================

class SQLTab(QWidget):
    def __init__(self, db):
        super().__init__()
        self.db = db
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        header = QLabel("SQL Console")
        _set_cjk_font(header)
        header.setStyleSheet("font-size: 20px; font-weight: bold; color: #2c3e50;")
        layout.addWidget(header)

        hint = QLabel(
            "Run arbitrary SQL against the local database. SELECT queries show results; "
            "other statements show the affected row count."
        )
        _set_cjk_font(hint)
        hint.setStyleSheet("font-size: 12px; color: #7f8c8d;")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.editor = QTextEdit()
        _set_cjk_font(self.editor)
        self.editor.setPlaceholderText("SELECT * FROM accounts;")
        self.editor.setStyleSheet(
            "QTextEdit { background-color: white; border: 1px solid #ddd; border-radius: 8px; "
            "padding: 8px; font-family: Consolas, monospace; font-size: 13px; color: #2c3e50; }"
        )
        self.editor.setMinimumHeight(120)
        layout.addWidget(self.editor)

        btn_row = QHBoxLayout()
        run_btn = QPushButton("Execute")
        run_btn.setStyleSheet("QPushButton { background-color: #3498db; color: white; border: none; padding: 8px 20px; border-radius: 5px; font-size: 13px; } QPushButton:hover { background-color: #2980b9; }")
        run_btn.clicked.connect(self.run_sql)
        clear_btn = QPushButton("Clear")
        clear_btn.setStyleSheet("QPushButton { background-color: #95a5a6; color: white; border: none; padding: 8px 20px; border-radius: 5px; font-size: 13px; } QPushButton:hover { background-color: #7f8c8d; }")
        clear_btn.clicked.connect(lambda: self.editor.clear())
        btn_row.addWidget(run_btn)
        btn_row.addWidget(clear_btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        self.status_label = QLabel("")
        _set_cjk_font(self.status_label)
        self.status_label.setStyleSheet("font-size: 12px; color: #7f8c8d;")
        layout.addWidget(self.status_label)

        self.result_table = QTableWidget()
        self.result_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.result_table.verticalHeader().setVisible(False)
        self.result_table.setStyleSheet("""
            QTableWidget { background-color: white; border-radius: 8px; gridline-color: #ecf0f1; }
            QHeaderView::section { background-color: #f8f9fa; padding: 6px; border: none; font-weight: bold; }
        """)
        layout.addWidget(self.result_table, 1)

    def run_sql(self):
        sql = self.editor.toPlainText().strip()
        if not sql:
            return
        try:
            with self.db._connect() as conn:
                conn.row_factory = sqlite3.Row
                cur = conn.cursor()
                cur.execute(sql)
                is_query = cur.description is not None
                if is_query:
                    rows = cur.fetchall()
                    self._show_rows(rows)
                    self.status_label.setText(f"{len(rows)} row(s) returned.")
                else:
                    conn.commit()
                    if getattr(self.db, "in_memory", False):
                        self.db.persist_encrypted()
                    self.status_label.setText(f"Executed. {cur.rowcount} row(s) affected.")
                    self.result_table.setRowCount(0)
                    self.result_table.setColumnCount(0)
                    self._refresh_other_tabs()
        except Exception as e:
            self.result_table.setRowCount(0)
            self.result_table.setColumnCount(0)
            self.status_label.setText("Error: " + str(e))
            QMessageBox.warning(self, "SQL Error", str(e))

    def _show_rows(self, rows):
        if not rows:
            self.result_table.setRowCount(0)
            self.result_table.setColumnCount(0)
            return
        cols = rows[0].keys()
        self.result_table.setColumnCount(len(cols))
        self.result_table.setHorizontalHeaderLabels(cols)
        self.result_table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for j, col in enumerate(cols):
                val = row[col]
                item = QTableWidgetItem("" if val is None else str(val))
                item.setForeground(QColor("#2c3e50"))
                self.result_table.setItem(i, j, item)
        self.result_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)

    def _refresh_other_tabs(self):
        win = self.window()
        if hasattr(win, "refresh_all_tabs"):
            win.refresh_all_tabs()

    def refresh(self):
        pass


# ==========================================================================
# Settings Tab
# ==========================================================================

_BTN_STYLE = """
    QPushButton {
        color: white;
        border: none;
        padding: 8px 16px;
        border-radius: 5px;
        font-size: 13px;
    }
"""

_GROUP_STYLE = """
    QGroupBox {
        font-size: 13px; font-weight: bold; color: #2c3e50;
        background-color: white;
        border-radius: 8px; margin-top: 8px; padding-top: 18px;
    }
    QGroupBox::title { subcontrol-origin: margin; left: 15px; padding: 0 5px; }
"""


class CategoryDialog(QDialog):
    def __init__(self, parent=None, category: Category = None):
        super().__init__(parent)
        self.category = category
        self.setWindowTitle("Edit Category" if category else "Add Category")
        self.setMinimumWidth(360)
        self.setStyleSheet(DIALOG_STYLE)
        self.setup_ui()

    def setup_ui(self):
        layout = QFormLayout(self)

        self.name_edit = QLineEdit()
        layout.addRow("Name:", self.name_edit)

        self.type_combo = QComboBox()
        self.type_combo.addItem("Expense", "expense")
        self.type_combo.addItem("Income", "income")
        layout.addRow("Type:", self.type_combo)

        self.icon_edit = QLineEdit()
        self.icon_edit.setPlaceholderText("Emoji e.g. 🍜")
        self.icon_edit.setMaxLength(4)
        layout.addRow("Icon:", self.icon_edit)

        if self.category:
            self.name_edit.setText(self.category.name)
            idx = self.type_combo.findData(self.category.type)
            if idx >= 0:
                self.type_combo.setCurrentIndex(idx)
            self.icon_edit.setText(self.category.icon)

        btn_row = QHBoxLayout()
        save_btn = QPushButton("Save")
        save_btn.setStyleSheet(_BTN_STYLE + "QPushButton { background-color: #3498db; }")
        save_btn.clicked.connect(self.accept)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setStyleSheet(_BTN_STYLE + "QPushButton { background-color: #95a5a6; }")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(save_btn)
        btn_row.addWidget(cancel_btn)
        layout.addRow(btn_row)

    def get_category(self) -> Category:
        cat_type = self.type_combo.currentData()
        color = "#27ae60" if cat_type == "income" else "#e74c3c"
        return Category(
            id=self.category.id if self.category else None,
            name=self.name_edit.text().strip(),
            type=cat_type,
            icon=self.icon_edit.text().strip(),
            color=color,
        )


class ExportDialog(QDialog):
    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Export Database to CSV")
        self.setMinimumWidth(440)
        self.setStyleSheet(DIALOG_STYLE)
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        hint = QLabel(
            "Choose which tables to export. Each selected table is written "
            "to <table>.csv in the chosen folder (UTF-8, Excel-friendly)."
        )
        _set_cjk_font(hint)
        hint.setWordWrap(True)
        hint.setStyleSheet("font-size: 12px; color: #7f8c8d;")
        layout.addWidget(hint)

        self.table_list = QListWidget()
        self.table_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table_list.setStyleSheet("""
            QListWidget { border: 1px solid #ecf0f1; border-radius: 6px; padding: 4px; }
            QListWidget::item { padding: 4px; }
        """)
        for name in self._tables():
            it = QListWidgetItem(name)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked)
            self.table_list.addItem(it)
        layout.addWidget(self.table_list)

        dir_row = QHBoxLayout()
        self.dir_edit = QLineEdit()
        self.dir_edit.setPlaceholderText("Output folder…")
        _set_cjk_font(self.dir_edit)
        dir_row.addWidget(self.dir_edit)
        browse_btn = QPushButton("Browse")
        browse_btn.setStyleSheet(_BTN_STYLE + "QPushButton { background-color: #3498db; }")
        browse_btn.clicked.connect(self._browse)
        dir_row.addWidget(browse_btn)
        layout.addLayout(dir_row)

        self.status_label = QLabel("")
        _set_cjk_font(self.status_label)
        self.status_label.setStyleSheet("font-size: 12px; color: #7f8c8d;")
        layout.addWidget(self.status_label)

        btns = QHBoxLayout()
        export_btn = QPushButton("Export")
        export_btn.setStyleSheet(_BTN_STYLE + "QPushButton { background-color: #27ae60; }")
        export_btn.clicked.connect(self._export)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setStyleSheet(_BTN_STYLE + "QPushButton { background-color: #95a5a6; }")
        cancel_btn.clicked.connect(self.reject)
        btns.addStretch()
        btns.addWidget(export_btn)
        btns.addWidget(cancel_btn)
        layout.addLayout(btns)

    @staticmethod
    def _sanitize_csv_cell(value):
        if isinstance(value, str):
            stripped = value.lstrip()
            if stripped and stripped[0] in ("=", "+", "-", "@", "\t", "\r"):
                # Leave plain numeric strings like -12.34 untouched
                try:
                    float(stripped)
                except ValueError:
                    return "'" + value
        return value

    @staticmethod
    def _safe_filename(table_name: str) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", table_name).strip("._")
        return cleaned or "table"

    def _tables(self):
        with self.db._connect() as conn:
            cur = conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
            return [r[0] for r in cur.fetchall()]

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Select Output Folder")
        if d:
            self.dir_edit.setText(d)

    def _selected_tables(self):
        return [
            self.table_list.item(r).text()
            for r in range(self.table_list.count())
            if self.table_list.item(r).checkState() == Qt.CheckState.Checked
        ]

    def _export(self):
        tables = self._selected_tables()
        out_dir = self.dir_edit.text().strip()
        if not tables:
            self.status_label.setText("Please select at least one table.")
            return
        if not out_dir or not os.path.isdir(out_dir):
            self.status_label.setText("Please choose a valid output folder.")
            return
        real_out = os.path.realpath(out_dir)
        written = 0
        with self.db._connect() as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            for t in tables:
                try:
                    safe_ident = '"' + t.replace('"', '""') + '"'
                    cur.execute(f"SELECT * FROM {safe_ident}")
                    rows = cur.fetchall()
                    cols = [d[0] for d in cur.description]
                    fname = f"{self._safe_filename(t)}.csv"
                    path = os.path.realpath(os.path.join(real_out, fname))
                    if os.path.commonpath([real_out, path]) != real_out:
                        raise ValueError(f"Invalid output path for table '{t}'.")
                    with open(path, "w", newline="", encoding="utf-8-sig") as f:
                        writer = csv.writer(f)
                        writer.writerow([self._sanitize_csv_cell(c) for c in cols])
                        for row in rows:
                            writer.writerow([self._sanitize_csv_cell(row[c]) for c in cols])
                    written += 1
                except Exception as e:
                    self.status_label.setText(f"Error exporting '{t}': {e}")
                    return
        self.status_label.setText(f"Exported {written} table(s) to {out_dir}")
        self.accept()


class SettingsTab(QWidget):
    base_currency_changed = Signal(str)

    def __init__(self, db):
        super().__init__()
        self.db = db
        self.converter = CurrencyConverter()
        self.setup_ui()

    def setup_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        header = QLabel("Settings")
        _set_cjk_font(header)
        header.setStyleSheet("font-size: 20px; font-weight: bold; color: #2c3e50;")
        layout.addWidget(header)

        currency_group = QGroupBox("Base Currency")
        _set_cjk_font(currency_group)
        currency_group.setStyleSheet(_GROUP_STYLE)
        currency_layout = QFormLayout(currency_group)

        self.base_currency_combo = QComboBox()
        _set_cjk_font(self.base_currency_combo)
        self.base_currency_combo.addItems(self.db.get_currencies())
        idx = self.base_currency_combo.findText(self.db.get_base_currency())
        if idx >= 0:
            self.base_currency_combo.setCurrentIndex(idx)
        currency_layout.addRow("Currency:", self.base_currency_combo)
        layout.addWidget(currency_group)

        cur_mgmt = QGroupBox("Currency Management")
        _set_cjk_font(cur_mgmt)
        cur_mgmt.setStyleSheet(_GROUP_STYLE)
        cm_layout = QVBoxLayout(cur_mgmt)

        self.currency_table = QTableWidget()
        _set_cjk_font(self.currency_table)
        self.currency_table.setColumnCount(3)
        self.currency_table.setHorizontalHeaderLabels(["Currency", "Rate (1 base =)", "Fetched"])
        self.currency_table.verticalHeader().setVisible(False)
        self.currency_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.currency_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.currency_table.setMaximumHeight(200)
        self.currency_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.currency_table.setStyleSheet("""
            QTableWidget { border: 1px solid #eee; border-radius: 5px; gridline-color: #ecf0f1; }
            QHeaderView::section { background-color: #f8f9fa; padding: 4px; border: none; font-weight: bold; font-size: 12px; }
        """)
        enable_sort_filter(self.currency_table, "currency_table", enable_filter=False)
        cm_layout.addWidget(self.currency_table)

        cm_row = QHBoxLayout()
        self.new_currency_edit = QLineEdit()
        self.new_currency_edit.setPlaceholderText("e.g. HKD")
        self.new_currency_edit.setMaximumWidth(140)
        _set_cjk_font(self.new_currency_edit)
        cm_row.addWidget(self.new_currency_edit)
        for text, bg, cb in (
            ("+ Add", "#27ae60", self.add_currency),
            ("Remove", "#e74c3c", self.remove_currency),
            ("Refresh Rates", "#3498db", self.refresh_rates),
        ):
            btn = QPushButton(text)
            btn.setStyleSheet(_BTN_STYLE + f"QPushButton {{ background-color: {bg}; }}")
            btn.clicked.connect(cb)
            cm_row.addWidget(btn)
        cm_row.addStretch()
        cm_layout.addLayout(cm_row)
        layout.addWidget(cur_mgmt)

        cat_group = QGroupBox("Categories (Income / Expense)")
        _set_cjk_font(cat_group)
        cat_group.setStyleSheet(_GROUP_STYLE)
        cat_layout = QVBoxLayout(cat_group)

        btn_row = QHBoxLayout()
        add_cat_btn = QPushButton("+ Add")
        add_cat_btn.setStyleSheet(_BTN_STYLE + "QPushButton { background-color: #27ae60; }")
        add_cat_btn.clicked.connect(self.add_category)
        btn_row.addWidget(add_cat_btn)
        btn_row.addStretch()
        cat_layout.addLayout(btn_row)

        self.cat_table = QTableWidget()
        _set_cjk_font(self.cat_table)
        self.cat_table.setColumnCount(4)
        self.cat_table.setHorizontalHeaderLabels(["Icon", "Name", "Type", "Action"])
        self.cat_table.verticalHeader().setVisible(False)
        self.cat_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.cat_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.cat_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.cat_table.setMaximumHeight(260)
        self.cat_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.cat_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.cat_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.cat_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.cat_table.setStyleSheet("""
            QTableWidget { border: 1px solid #eee; border-radius: 5px; gridline-color: #ecf0f1; }
            QHeaderView::section { background-color: #f8f9fa; padding: 4px; border: none; font-weight: bold; font-size: 12px; }
        """)
        cat_layout.addWidget(self.cat_table)
        self._sort_col = None
        self._sort_order = Qt.SortOrder.AscendingOrder
        enable_sort_filter(
            self.cat_table, "categories_table",
            action_col=self.cat_table.columnCount() - 1,
            enable_filter=False, on_sort_change=self._apply_cat_sort,
        )
        layout.addWidget(cat_group)

        enc_group = QGroupBox("Database Encryption (AES-256)")
        _set_cjk_font(enc_group)
        enc_group.setStyleSheet(_GROUP_STYLE)
        enc_layout = QVBoxLayout(enc_group)

        self.enc_check = QCheckBox("Encrypt this database with a password")
        _set_cjk_font(self.enc_check)
        self.enc_check.setStyleSheet("font-size: 12px;")
        enc_layout.addWidget(self.enc_check)

        enc_form = QFormLayout()
        self.enc_pw = QLineEdit()
        self.enc_pw.setEchoMode(QLineEdit.EchoMode.Password)
        self.enc_pw.setPlaceholderText("Password")
        _set_cjk_font(self.enc_pw)
        self.enc_pw2 = QLineEdit()
        self.enc_pw2.setEchoMode(QLineEdit.EchoMode.Password)
        self.enc_pw2.setPlaceholderText("Confirm password")
        _set_cjk_font(self.enc_pw2)
        enc_form.addRow("Password:", self.enc_pw)
        enc_form.addRow("Confirm:", self.enc_pw2)
        enc_layout.addLayout(enc_form)

        self.enc_status = QLabel("")
        _set_cjk_font(self.enc_status)
        self.enc_status.setStyleSheet("font-size: 12px; color: #7f8c8d;")
        self.enc_status.setWordWrap(True)
        enc_layout.addWidget(self.enc_status)

        apply_enc_btn = QPushButton("Apply Encryption Settings")
        apply_enc_btn.setStyleSheet(_BTN_STYLE + "QPushButton { background-color: #8e44ad; }")
        apply_enc_btn.clicked.connect(self.apply_encryption)
        enc_layout.addWidget(apply_enc_btn)

        enc_hint = QLabel(
            "When enabled, the database file is encrypted at rest with AES-256 "
            "(key derived from your password via PBKDF2). You will be asked for the "
            "password at the login screen. Changing the password re-encrypts the file."
        )
        _set_cjk_font(enc_hint)
        enc_hint.setWordWrap(True)
        enc_hint.setStyleSheet("font-size: 11px; color: #95a5a6;")
        enc_layout.addWidget(enc_hint)
        layout.addWidget(enc_group)

        data_group = QGroupBox("Data Management")
        _set_cjk_font(data_group)
        data_group.setStyleSheet(_GROUP_STYLE)
        data_layout = QVBoxLayout(data_group)
        export_btn = QPushButton("Export to CSV")
        export_btn.setStyleSheet(_BTN_STYLE + "QPushButton { background-color: #16a085; }")
        export_btn.clicked.connect(self.export_data)
        data_layout.addWidget(export_btn)
        clear_btn = QPushButton("Clear All Data")
        clear_btn.setStyleSheet(_BTN_STYLE + "QPushButton { background-color: #c0392b; }")
        clear_btn.clicked.connect(self.clear_all_data)
        data_layout.addWidget(clear_btn)
        layout.addWidget(data_group)

        layout.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll)

        self.base_currency_combo.currentTextChanged.connect(self.on_base_currency_changed)
        self.refresh_categories()
        self.refresh_currencies()
        self._refresh_enc_ui()

    def on_base_currency_changed(self, currency: str):
        self.db.set_base_currency(currency)
        self.base_currency_changed.emit(currency)
        self.refresh_currencies()

    def _refresh_enc_ui(self):
        enabled = bool(load_meta(self.db.db_path).get("encryption"))
        self.enc_check.setChecked(enabled)
        self.enc_status.setText(
            "Encryption is currently ENABLED." if enabled else "Encryption is currently disabled."
        )

    def _verify_current_password(self, meta: dict) -> bool:
        cur_pw, ok = QInputDialog.getText(
            self, "Verify Current Password",
            "Enter your current password to continue:",
            QLineEdit.EchoMode.Password,
        )
        if not ok or not cur_pw:
            return False
        try:
            salt = bytes.fromhex(meta.get("salt", ""))
            cur_key = derive_key(cur_pw, salt)
            aad = (
                _build_aad(meta.get("salt", ""), meta.get("schema_version", SCHEMA_VERSION))
                if meta.get("aad_version") == AAD_VERSION else None
            )
            if not check_verifier(cur_key, meta.get("verifier", ""), aad=aad):
                QMessageBox.warning(self, "Error", "Current password is incorrect.")
                return False
            return True
        except Exception:
            QMessageBox.warning(self, "Error", "Could not verify current password.")
            return False

    def apply_encryption(self):
        current_meta = load_meta(self.db.db_path)
        was_encrypted = bool(current_meta.get("encryption"))

        if self.enc_check.isChecked():
            pw = self.enc_pw.text()
            if not pw:
                QMessageBox.warning(self, "Error", "Please enter a password.")
                return
            if len(pw) < 8:
                QMessageBox.warning(self, "Weak Password", "Please use a password with at least 8 characters.")
                return
            if pw != self.enc_pw2.text():
                QMessageBox.warning(self, "Error", "Passwords do not match.")
                return
            if was_encrypted and not self._verify_current_password(current_meta):
                return

            salt = gen_salt()
            salt_hex = salt.hex()
            key = derive_key(pw, salt)
            aad = _build_aad(salt_hex, SCHEMA_VERSION)
            verifier = make_verifier(key, aad=aad)

            # Encrypt atomically FIRST before updating .meta (prevents lockout on failure)
            plaintext = self.db.export_bytes()
            blob = encrypt_bytes(plaintext, key, aad=aad)
            _atomic_write_bytes(enc_path(self.db.db_path), blob, restrict_mode=True)

            new_meta = {
                "encryption": True,
                "salt": salt_hex,
                "verifier": verifier,
                "aad_version": AAD_VERSION,
                "schema_version": SCHEMA_VERSION,
            }
            save_meta(self.db.db_path, new_meta)

            # Switch live DB into encrypted in-memory mode and securely delete any plaintext disk file
            self.db.switch_to_memory(key, plaintext)
            if os.path.exists(self.db.db_path):
                secure_delete(self.db.db_path)

            self.enc_status.setText("Encryption enabled. The database is now encrypted in memory and at rest (AES-256-GCM).")
            QMessageBox.information(
                self, "Encryption",
                "Encryption enabled. From the next login you will need this password to open the database.",
            )
        else:
            if was_encrypted and not self._verify_current_password(current_meta):
                self._refresh_enc_ui()
                return
            plaintext = self.db.export_bytes()
            self.db.switch_to_file(plaintext)

            meta = dict(current_meta)
            meta["encryption"] = False
            meta.pop("salt", None)
            meta.pop("verifier", None)
            meta.pop("aad_version", None)
            meta.pop("enc_sha256", None)
            meta.pop("db_md5", None)
            save_meta(self.db.db_path, meta)

            ep = enc_path(self.db.db_path)
            if os.path.exists(ep):
                secure_delete(ep)
            self.enc_status.setText("Encryption disabled. The database is stored unencrypted.")
            QMessageBox.information(self, "Encryption", "Encryption disabled. Data is now stored unencrypted.")
        self.enc_pw.clear()
        self.enc_pw2.clear()
        self._refresh_enc_ui()

    def refresh_currencies(self):
        curs = self.db.get_currencies()
        base = self.db.get_base_currency()
        self.currency_table.setSortingEnabled(False)
        self.currency_table.setRowCount(len(curs))
        try:
            rates = {code: (rate, t) for code, rate, t in self.converter.get_all_rates(base, curs)}
        except Exception:
            rates = {}
        for r, code in enumerate(curs):
            self.currency_table.setItem(r, 0, QTableWidgetItem(code))
            if code == base:
                self.currency_table.setItem(r, 1, QTableWidgetItem("Base"))
                self.currency_table.setItem(r, 2, QTableWidgetItem("\u2014"))
            else:
                rate, t = rates.get(code, (1.0, None))
                self.currency_table.setItem(r, 1, QTableWidgetItem(f"{rate:.4f} {code}"))
                self.currency_table.setItem(r, 2, QTableWidgetItem(t.strftime("%Y-%m-%d %H:%M") if t else "\u2014"))
        self.currency_table.setSortingEnabled(True)

        self.base_currency_combo.blockSignals(True)
        self.base_currency_combo.clear()
        self.base_currency_combo.addItems(curs)
        idx = self.base_currency_combo.findText(self.db.get_base_currency())
        if idx >= 0:
            self.base_currency_combo.setCurrentIndex(idx)
        self.base_currency_combo.blockSignals(False)

    def add_currency(self):
        code = self.new_currency_edit.text().strip().upper()
        if not code:
            return
        if code in self.db.get_currencies():
            QMessageBox.information(self, "Info", f"'{code}' is already in the list.")
            return
        if not self.converter.validate_currency(code):
            QMessageBox.warning(
                self, "Invalid Currency",
                f"'{code}' is not a recognized currency (could not verify it via open.er-api.com).",
            )
            return
        self.db.add_currency(code)
        self.new_currency_edit.clear()
        self.refresh_currencies()

    def remove_currency(self):
        row = self.currency_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Info", "Please select a currency to remove.")
            return
        code_item = self.currency_table.item(row, 0)
        if not code_item:
            return
        code = code_item.text()
        if code == self.db.get_base_currency():
            QMessageBox.warning(self, "Error", "Cannot remove the base currency.")
            return
        self.db.remove_currency(code)
        self.refresh_currencies()

    def refresh_rates(self):
        self.converter.refresh_rates()
        self.refresh_currencies()

    def export_data(self):
        ExportDialog(self.db, self).exec()

    def clear_all_data(self):
        reply = QMessageBox.warning(
            self, "Confirm Clear All",
            "This will permanently delete ALL data (accounts, transactions, "
            "investments, debts and history).\nSettings (base currency and "
            "currency list) are kept.\n\nContinue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.db.clear_all()
        self.refresh_currencies()
        self.refresh_categories()
        win = self.window()
        if hasattr(win, "refresh_all_tabs"):
            win.refresh_all_tabs()

    def _sort_categories(self, categories):
        col = self._sort_col
        if col is None or not categories:
            return categories
        if col == 0:
            key = lambda c: (c.icon or "")
        elif col == 1:
            key = lambda c: c.name.lower()
        elif col == 2:
            key = lambda c: c.type
        else:
            return categories
        return sorted(categories, key=key, reverse=(self._sort_order == Qt.SortOrder.DescendingOrder))

    def _apply_cat_sort(self, col, order):
        self._sort_col = col
        self._sort_order = order
        self.refresh_categories()

    def refresh_categories(self):
        categories = self._sort_categories(self.db.get_categories())
        self.cat_table.setRowCount(len(categories))
        for i, cat in enumerate(categories):
            icon_item = QTableWidgetItem(cat.icon)
            icon_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if cat.id is not None:
                icon_item.setData(Qt.ItemDataRole.UserRole, cat.id)
            self.cat_table.setItem(i, 0, icon_item)
            self.cat_table.setItem(i, 1, QTableWidgetItem(cat.name))
            type_item = QTableWidgetItem("Income" if cat.type == "income" else "Expense")
            type_item.setForeground(QColor("#27ae60") if cat.type == "income" else QColor("#e74c3c"))
            self.cat_table.setItem(i, 2, type_item)

            action_widget = QWidget()
            action_layout = QHBoxLayout(action_widget)
            action_layout.setContentsMargins(2, 2, 2, 2)
            action_layout.setSpacing(4)
            cid = cat.id
            edit_btn = QPushButton("Edit")
            edit_btn.setStyleSheet(_BTN_STYLE + "QPushButton { background-color: #f39c12; padding: 3px 8px; font-size: 11px; }")
            del_btn = QPushButton("Delete")
            del_btn.setStyleSheet(_BTN_STYLE + "QPushButton { background-color: #e74c3c; padding: 3px 8px; font-size: 11px; }")
            edit_btn.clicked.connect(lambda checked=False, cid=cid: self._edit_category_by_id(cid))
            del_btn.clicked.connect(lambda checked=False, cid=cid: self._delete_category_by_id(cid))
            action_layout.addWidget(edit_btn)
            action_layout.addWidget(del_btn)
            self.cat_table.setCellWidget(i, 3, action_widget)

    def add_category(self):
        dialog = CategoryDialog(self)
        if dialog.exec():
            cat = dialog.get_category()
            if not cat.name:
                QMessageBox.warning(self, "Error", "Name cannot be empty")
                return
            self.db.add_category(cat)
            self.refresh_categories()

    def _edit_category_by_id(self, category_id):
        cat = self.db.get_category_by_id(category_id)
        if not cat:
            return
        dialog = CategoryDialog(self, cat)
        if dialog.exec():
            updated = dialog.get_category()
            if not updated.name:
                QMessageBox.warning(self, "Error", "Name cannot be empty")
                return
            self.db.update_category(updated)
            self.refresh_categories()

    def _delete_category_by_id(self, category_id):
        cat = self.db.get_category_by_id(category_id)
        if not cat:
            return
        reply = QMessageBox.question(
            self, "Confirm Delete",
            f"Delete category '{cat.name}'?\nExisting transactions will keep a blank category.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.db.delete_category(category_id)
            self.refresh_categories()