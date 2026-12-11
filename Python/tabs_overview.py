"""Overview and analytics tabs: Dashboard (ChartsTab), Balance Review (BalanceTab with Sankey), and Budget (BudgetTab)."""

from calendar import monthrange
from datetime import date, datetime

from PySide6.QtCore import QDate, QPointF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDateEdit, QDialog, QDoubleSpinBox,
    QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QScrollArea, QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)

from matplotlib.figure import Figure
from matplotlib.patches import FancyBboxPatch, Patch, PathPatch
from matplotlib.path import Path as MplPath
from matplotlib.ticker import FuncFormatter, MaxNLocator

from core import CurrencyConverter
from ui import (
    CARD_STYLE, DIALOG_STYLE, MplCanvas, compute_net_totals, currency_symbol,
    enable_column_memory, enable_line_hover, enable_pie_hover,
    enable_sankey_hover, enable_sort_filter, set_cjk_font as _set_cjk_font,
    strip_emoji,
)

COLOR_ASSETS = "#1f3a93"
COLOR_LIABILITIES = "#d35400"
COLOR_INCOME = "#27ae60"
COLOR_EXPENSE = "#e74c3c"
COLOR_BALANCE = "#8e44ad"

C_INCOME = "#27ae60"
C_EXPENSE = "#e74c3c"
C_BAL_POS = "#aed6f1"
C_BAL_NEG = "#f5b7b1"
C_BALANCE = "#8e44ad"
C_SAVE = "#16a085"

COLOR_BUDGET_BAL_POS = "#a9dfbf"
COLOR_BUDGET_BAL_NEG = "#f5b7b1"

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

_FC_FIELDS = {1: "assets", 2: "liabilities", 3: "income", 4: "expense"}
_ROW_H = 30
RECEIVABLE_ID = -1


def _plain_axis(ax):
    ax.yaxis.set_major_formatter(FuncFormatter(lambda x, pos: f"{x:,.0f}"))


def _simplify_xticks(ax, labels, rotation=30):
    n = len(labels)
    if n <= 1:
        ax.set_xticks([0])
        ax.set_xticklabels(labels, fontsize=8)
        return
    step = 1 if n <= 12 else (n + 11) // 12
    ticks = list(range(0, n, step))
    if (n - 1) not in ticks:
        ticks.append(n - 1)
    ax.set_xticks(ticks)
    ax.set_xticklabels([labels[i] for i in ticks], rotation=rotation, ha="right", fontsize=8)


def _add_months(y, m, delta):
    idx = (m - 1) + delta
    y += idx // 12
    m = idx % 12 + 1
    if y < 0:
        y = 0
    return y, m


# ==========================================================================
# Dashboard Tab
# ==========================================================================

class ChartsTab(QWidget):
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

        header = QLabel("Dashboard")
        _set_cjk_font(header)
        header.setStyleSheet("font-size: 20px; font-weight: bold; color: #2c3e50;")
        layout.addWidget(header)

        filter_frame = QFrame()
        filter_frame.setStyleSheet(CARD_STYLE)
        filter_row = QHBoxLayout(filter_frame)
        filter_row.setContentsMargins(12, 6, 12, 6)
        filter_row.setSpacing(8)

        lbl1 = QLabel("Start:")
        _set_cjk_font(lbl1)
        filter_row.addWidget(lbl1)
        self.start_date = QDateEdit()
        _set_cjk_font(self.start_date)
        self.start_date.setCalendarPopup(True)
        self.start_date.setDisplayFormat("yyyy-MM-dd")
        filter_row.addWidget(self.start_date)

        lbl2 = QLabel("End:")
        _set_cjk_font(lbl2)
        filter_row.addWidget(lbl2)
        self.end_date = QDateEdit()
        _set_cjk_font(self.end_date)
        self.end_date.setCalendarPopup(True)
        self.end_date.setDisplayFormat("yyyy-MM-dd")
        filter_row.addWidget(self.end_date)

        lbl3 = QLabel("Period:")
        _set_cjk_font(lbl3)
        filter_row.addWidget(lbl3)
        self.period_combo = QComboBox()
        _set_cjk_font(self.period_combo)
        self.period_combo.addItem("Month", "month")
        self.period_combo.addItem("Year", "year")
        filter_row.addWidget(self.period_combo)

        filter_row.addStretch()
        layout.addWidget(filter_frame)

        self._load_dates()
        self.start_date.dateChanged.connect(self.on_range_changed)
        self.end_date.dateChanged.connect(self.on_range_changed)
        self.period_combo.currentIndexChanged.connect(self.refresh)

        self.net_fig = Figure(figsize=(8, 3.5), dpi=100)
        self.net_fig.set_facecolor("white")
        self.net_canvas = MplCanvas(self.net_fig)
        self.net_canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.net_canvas.setFixedHeight(350)

        self.ie_fig = Figure(figsize=(8, 3.5), dpi=100)
        self.ie_fig.set_facecolor("white")
        self.ie_canvas = MplCanvas(self.ie_fig)
        self.ie_canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.ie_canvas.setFixedHeight(350)

        self.bal_fig = Figure(figsize=(8, 3.5), dpi=100)
        self.bal_fig.set_facecolor("white")
        self.bal_canvas = MplCanvas(self.bal_fig)
        self.bal_canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.bal_canvas.setFixedHeight(350)

        self._build_debt_info_card()

        grid = QGridLayout()
        grid.setSpacing(8)
        grid.addWidget(self._chart_card("Assets & Liabilities Trend", self.net_canvas), 0, 0)
        grid.addWidget(self.debt_info_card, 0, 1)
        grid.addWidget(self._chart_card("Income vs Expense", self.ie_canvas), 1, 0)
        grid.addWidget(self._chart_card("Balance (Income - Expense)", self.bal_canvas), 1, 1)
        layout.addLayout(grid)

        table_card = QFrame()
        table_card.setStyleSheet(CARD_STYLE)
        tc_layout = QVBoxLayout(table_card)
        tc_layout.setContentsMargins(10, 6, 10, 6)
        tc_layout.setSpacing(2)
        tc_title = QLabel("Period Summary")
        _set_cjk_font(tc_title)
        tc_title.setStyleSheet("font-size: 12px; font-weight: bold; color: #2c3e50;")
        tc_layout.addWidget(tc_title)
        self.summary_table = QTableWidget()
        self.summary_table.setColumnCount(5)
        self.summary_table.setHorizontalHeaderLabels(
            ["Period", "Income", "Expense", "Balance", "Assets / Liabilities"]
        )
        self.summary_table.verticalHeader().setVisible(False)
        self.summary_table.setEditTriggers(QTableWidget.EditTrigger.DoubleClicked)
        self.summary_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.summary_table.setStyleSheet("""
            QTableWidget { border: 1px solid #ecf0f1; border-radius: 5px; gridline-color: #ecf0f1; font-size: 11px; }
            QHeaderView::section { background-color: #f8f9fa; padding: 4px; border: none; font-weight: bold; font-size: 11px; }
        """)
        self._filling = False
        self._manual_dates = {h["date"] for h in self.db.get_net_worth_history()}
        self.summary_table.cellChanged.connect(self._on_summary_cell_changed)
        tc_layout.addWidget(self.summary_table)
        enable_sort_filter(
            self.summary_table, "summary_table", layout=tc_layout,
            enable_filter=False, sortable=False
        )
        layout.addWidget(table_card)

        scroll.setWidget(content)
        outer.addWidget(scroll)

        self.refresh()

    def _chart_card(self, title, canvas):
        card = QFrame()
        card.setStyleSheet(CARD_STYLE)
        v = QVBoxLayout(card)
        v.setContentsMargins(10, 6, 10, 6)
        v.setSpacing(2)
        lbl = QLabel(title)
        _set_cjk_font(lbl)
        lbl.setStyleSheet("font-size: 12px; font-weight: bold; color: #2c3e50;")
        v.addWidget(lbl)
        v.addWidget(canvas)
        return card

    def _build_debt_info_card(self):
        self.debt_info_card = QFrame()
        self.debt_info_card.setStyleSheet(CARD_STYLE)
        di = QVBoxLayout(self.debt_info_card)
        di.setContentsMargins(12, 10, 12, 10)
        di.setSpacing(4)
        di_title = QLabel("Upcoming Debt & Credit Due Dates")
        _set_cjk_font(di_title)
        di_title.setStyleSheet("font-size: 12px; font-weight: bold; color: #7f8c8d;")
        di.addWidget(di_title)
        self.debt_info_list = QLabel("No upcoming due dates")
        _set_cjk_font(self.debt_info_list)
        self.debt_info_list.setStyleSheet("font-size: 12px; color: #2c3e50;")
        self.debt_info_list.setWordWrap(True)
        self.debt_info_list.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        di.addWidget(self.debt_info_list)

    def _refresh_info_cards(self):
        symbol = currency_symbol(self.db.get_base_currency())
        today = datetime.now().strftime("%Y-%m-%d")
        debts = [
            d for d in self.db.get_debts()
            if not getattr(d, "completed", False) and d.due_date
        ]
        debts.sort(key=lambda d: d.due_date)
        if not debts:
            self.debt_info_list.setText("No upcoming due dates")
            return
        lines = []
        for d in debts[:6]:
            party = getattr(d, "debtor", "me")
            overdue = d.due_date < today and party == "me"
            if party == "other":
                color, tag = "#27ae60", " (owed)"
            elif overdue:
                color, tag = "#e74c3c", ""
            else:
                color, tag = "#2c3e50", ""
            remaining = d.total_amount - d.paid_amount
            lines.append(
                f'<font color="{color}">• {d.name}{tag}: {d.due_date}</font>'
                f'  <font color="#95a5a6">({symbol}{remaining:,.0f} left)</font>'
            )
        self.debt_info_list.setText("<br>".join(lines))

    def _load_dates(self):
        saved_start = self.db.get_setting("dash_start_date")
        saved_end = self.db.get_setting("dash_end_date")
        if saved_start:
            d = QDate.fromString(saved_start, "yyyy-MM-dd")
            if d.isValid():
                self.start_date.setDate(d)
        else:
            self.start_date.setDate(QDate.currentDate())
        if saved_end:
            d = QDate.fromString(saved_end, "yyyy-MM-dd")
            if d.isValid():
                self.end_date.setDate(d)
            else:
                d = QDate.currentDate()
                self.end_date.setDate(QDate(d.year(), d.month(), d.daysInMonth()))
        else:
            d = QDate.currentDate()
            self.end_date.setDate(QDate(d.year(), d.month(), d.daysInMonth()))
        now = QDate.currentDate()
        cur_first = QDate(now.year(), now.month(), 1)
        if self.end_date.date() < cur_first:
            self.end_date.setDate(QDate(now.year(), now.month(), now.daysInMonth()))

    def on_range_changed(self):
        self.db.set_setting("dash_start_date", self.start_date.date().toString("yyyy-MM-dd"))
        self.db.set_setting("dash_end_date", self.end_date.date().toString("yyyy-MM-dd"))
        self.refresh()

    @staticmethod
    def _qdate_to_date(qd):
        return date(qd.year(), qd.month(), qd.day())

    def refresh(self):
        now = QDate.currentDate()
        cur_first = QDate(now.year(), now.month(), 1)
        if self.end_date.date() < cur_first:
            self.end_date.setDate(QDate(now.year(), now.month(), now.daysInMonth()))

        self.db.set_setting("dash_start_date", self.start_date.date().toString("yyyy-MM-dd"))
        self.db.set_setting("dash_end_date", self.end_date.date().toString("yyyy-MM-dd"))

        start = self._qdate_to_date(self.start_date.date())
        end = self._qdate_to_date(self.end_date.date())
        period = self.period_combo.currentData() or "month"

        assets, liabilities = compute_net_totals(self.db, self.converter)
        self._refresh_info_cards()
        today = datetime.now().strftime("%Y-%m-%d")
        self.db.upsert_net_worth(today, assets, liabilities)

        self.draw_assets_liabilities(start, end, period, assets, liabilities)
        self.draw_income_expense(start, end, period)
        self.draw_balance(start, end, period)
        self._fill_summary_table(start, end, period)

    def _fill_summary_table(self, start: date, end: date, period: str):
        labels, keys = self._iter_periods(start, end, period)
        incomes, expenses = self._income_expense_for_periods(keys)
        balances = [
            (inc - exp) if (inc is not None and exp is not None) else None
            for inc, exp in zip(incomes, expenses)
        ]

        start_s = start.strftime("%Y-%m-%d")
        end_s = end.strftime("%Y-%m-%d")
        history = [
            h for h in self.db.get_net_worth_history()
            if start_s <= h["date"] <= end_s
        ]

        last_by_period = {}
        for h in history:
            key = h["date"][:4] if period == "year" else h["date"][:7]
            last_by_period[key] = h

        symbol = currency_symbol(self.db.get_base_currency())
        now = datetime.now()
        current_label = str(now.year) if period == "year" else now.strftime("%Y-%m")
        live_assets, live_liabilities = compute_net_totals(self.db, self.converter)
        self._filling = True
        row_height = 32
        self.summary_table.setRowCount(len(labels))

        def _fmt(v):
            return "" if v is None else f"{symbol}{v:,.2f}"

        for i, label in enumerate(labels):
            texts = [label, _fmt(incomes[i]), _fmt(expenses[i]), _fmt(balances[i])]
            for c in range(4):
                it = self.summary_table.item(i, c)
                if it is None:
                    it = QTableWidgetItem()
                    self.summary_table.setItem(i, c, it)
                it.setText(texts[c])
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                if c == 3 and balances[i] is not None:
                    it.setForeground(QColor("#27ae60") if balances[i] >= 0 else QColor("#e74c3c"))

            if label == current_label:
                a_l = f"{symbol}{live_assets:,.2f} / {symbol}{live_liabilities:,.2f}"
                al_item = QTableWidgetItem(a_l)
                al_item.setFlags(al_item.flags() & ~Qt.ItemIsEditable)
            else:
                h = last_by_period.get(label)
                a_l = f"{symbol}{h['assets']:,.2f} / {symbol}{h['liabilities']:,.2f}" if h else "--"
                al_item = QTableWidgetItem(a_l)
                al_item.setFlags(al_item.flags() | Qt.ItemIsEditable)
            self.summary_table.setItem(i, 4, al_item)

        self._filling = False

        for i in range(len(labels)):
            self.summary_table.setRowHeight(i, row_height)
        header_h = self.summary_table.horizontalHeader().height()
        self.summary_table.setMinimumHeight(header_h + len(labels) * row_height + 8)

    def _period_to_date(self, label: str) -> str:
        label = label.strip()
        now = datetime.now()
        if len(label) == 4 and label.isdigit():
            return now.strftime("%Y-%m-%d") if label == str(now.year) else f"{label}-01-01"
        parts = label.split("-")
        if len(parts) >= 2:
            if parts[0] == str(now.year) and parts[1] == f"{now.month:02d}":
                return now.strftime("%Y-%m-%d")
            return f"{parts[0]}-{parts[1]}-01"
        return label

    def _on_summary_cell_changed(self, row: int, col: int):
        if self._filling or col != 4:
            return
        item = self.summary_table.item(row, col)
        if item is None:
            return
        period_label = self.summary_table.item(row, 0).text().strip()
        now = datetime.now()
        current_label = (
            str(now.year) if (self.period_combo.currentData() or "month") == "year"
            else now.strftime("%Y-%m")
        )
        if period_label == current_label:
            self.refresh()
            return
        text = item.text().strip()
        if text == "--" or "/" not in text:
            self.refresh()
            return
        symbol = currency_symbol(self.db.get_base_currency())
        try:
            def parse_money(s):
                s = s.strip()
                if symbol and s.startswith(symbol):
                    s = s[len(symbol):]
                return float(s.replace(",", "").replace(" ", ""))

            a_part, l_part = text.split("/")
            assets = parse_money(a_part)
            liab = parse_money(l_part)
        except Exception:
            self.refresh()
            return
        date_str = self._period_to_date(period_label)
        self.db.upsert_net_worth(date_str, assets, liab)
        self._manual_dates.add(date_str)
        self.refresh()

    def draw_assets_liabilities(self, start: date, end: date, period: str,
                                live_assets: float | None = None,
                                live_liabilities: float | None = None):
        self.net_fig.clear()
        ax = self.net_fig.add_subplot(111)

        labels, _ = self._iter_periods(start, end, period)
        full_history = self.db.get_net_worth_history()
        key_len = 4 if period == "year" else 7
        by_period = {h["date"][:key_len]: h for h in full_history}

        now = datetime.now()
        cur_label = str(now.year) if period == "year" else now.strftime("%Y-%m")
        asset_vals, liab_vals = [], []
        for lab in labels:
            if lab == cur_label and live_assets is not None:
                asset_vals.append(live_assets)
                liab_vals.append(live_liabilities if live_liabilities is not None else 0.0)
            else:
                asset_vals.append(by_period[lab]["assets"] if lab in by_period else None)
                liab_vals.append(by_period[lab]["liabilities"] if lab in by_period else None)

        if not any(v is not None for v in asset_vals + liab_vals):
            ax.text(0.5, 0.5, "No Data", ha="center", va="center",
                    fontsize=11, color="gray", transform=ax.transAxes)
            ax.set_xticks([])
            ax.set_yticks([])
            self.net_fig.tight_layout()
            self.net_canvas.draw()
            return

        x = range(len(labels))
        ax.plot(x, asset_vals, linewidth=1.4, label="Assets", color=COLOR_ASSETS)
        ax.plot(x, liab_vals, linewidth=1.4, label="Liabilities", color=COLOR_LIABILITIES)

        _simplify_xticks(ax, labels, rotation=30)
        ax.set_ylabel(self.db.get_base_currency(), fontsize=9)
        ax.legend(fontsize=9, loc="upper left")
        ax.grid(axis="y", alpha=0.3)
        ax.tick_params(labelsize=8)
        _plain_axis(ax)
        sym = currency_symbol(self.db.get_base_currency())
        enable_line_hover(self.net_canvas, self.net_fig, ax, labels, [
            {"label": "Assets", "values": asset_vals, "color": COLOR_ASSETS},
            {"label": "Liabilities", "values": liab_vals, "color": COLOR_LIABILITIES},
        ], sym)
        self.net_fig.tight_layout()
        self.net_canvas.draw()

    @staticmethod
    def _iter_periods(start: date, end: date, period: str):
        if period == "year":
            years = list(range(start.year, end.year + 1))
            return [str(y) for y in years], [("year", y) for y in years]
        labels, keys = [], []
        y, m = start.year, start.month
        while (y, m) <= (end.year, end.month):
            labels.append(f"{y}-{m:02d}")
            keys.append(("month", y, m))
            m += 1
            if m > 12:
                m = 1
                y += 1
        return labels, keys

    def _income_expense_for_periods(self, keys):
        incomes, expenses = [], []
        for key in keys:
            if key[0] == "year":
                _, y = key
                total_in, total_ex, any_data = 0.0, 0.0, False
                for m in range(1, 13):
                    if self.db.get_month_transaction_count(y, m) > 0:
                        any_data = True
                    s = self.db.get_monthly_summary(y, m)
                    total_in += s["income"]
                    total_ex += s["expense"]
                incomes.append(total_in if any_data else None)
                expenses.append(total_ex if any_data else None)
            else:
                _, y, m = key
                if self.db.get_month_transaction_count(y, m) > 0:
                    s = self.db.get_monthly_summary(y, m)
                    incomes.append(s["income"])
                    expenses.append(s["expense"])
                else:
                    incomes.append(None)
                    expenses.append(None)
        return incomes, expenses

    def draw_income_expense(self, start: date, end: date, period: str):
        self.ie_fig.clear()
        ax = self.ie_fig.add_subplot(111)

        labels, keys = self._iter_periods(start, end, period)
        incomes, expenses = self._income_expense_for_periods(keys)

        if not any(v is not None for v in incomes + expenses):
            ax.text(0.5, 0.5, "No Data", ha="center", va="center",
                    fontsize=11, color="gray", transform=ax.transAxes)
            ax.set_xticks([])
            ax.set_yticks([])
            self.ie_fig.tight_layout()
            self.ie_canvas.draw()
            return

        x = range(len(labels))
        ax.plot(x, incomes, linewidth=1.4, label="Income", color=COLOR_INCOME)
        ax.plot(x, expenses, linewidth=1.4, label="Expense", color=COLOR_EXPENSE)
        if all(v is not None for v in incomes) and all(v is not None for v in expenses):
            ax.fill_between(x, incomes, alpha=0.08, color=COLOR_INCOME)
            ax.fill_between(x, expenses, alpha=0.08, color=COLOR_EXPENSE)

        _simplify_xticks(ax, labels, rotation=30)
        ax.set_ylabel(self.db.get_base_currency(), fontsize=9)
        ax.legend(fontsize=9, loc="upper left")
        ax.grid(axis="y", alpha=0.3)
        ax.tick_params(labelsize=8)
        ax.yaxis.set_major_locator(MaxNLocator(6))
        _plain_axis(ax)
        sym = currency_symbol(self.db.get_base_currency())
        enable_line_hover(self.ie_canvas, self.ie_fig, ax, labels, [
            {"label": "Income", "values": incomes, "color": COLOR_INCOME},
            {"label": "Expense", "values": expenses, "color": COLOR_EXPENSE},
        ], sym)
        self.ie_fig.tight_layout()
        self.ie_canvas.draw()

    def draw_balance(self, start: date, end: date, period: str):
        self.bal_fig.clear()
        ax = self.bal_fig.add_subplot(111)

        labels, keys = self._iter_periods(start, end, period)
        incomes, expenses = self._income_expense_for_periods(keys)
        balances = [
            (inc - exp) if (inc is not None and exp is not None) else None
            for inc, exp in zip(incomes, expenses)
        ]

        if not any(v is not None for v in balances):
            ax.text(0.5, 0.5, "No Data", ha="center", va="center",
                    fontsize=11, color="gray", transform=ax.transAxes)
            ax.set_xticks([])
            ax.set_yticks([])
            self.bal_fig.tight_layout()
            self.bal_canvas.draw()
            return

        x = range(len(labels))
        ax.plot(x, balances, color=COLOR_BALANCE, linewidth=1.6, label="Balance")
        ax.axhline(y=0, color="#7f8c8d", linewidth=0.8, linestyle="--")

        _simplify_xticks(ax, labels, rotation=30)
        ax.set_ylabel(self.db.get_base_currency(), fontsize=9)
        ax.grid(axis="y", alpha=0.3)
        ax.tick_params(labelsize=8)
        ax.yaxis.set_major_locator(MaxNLocator(6))
        ax.legend(fontsize=9, loc="upper left")
        _plain_axis(ax)
        sym = currency_symbol(self.db.get_base_currency())
        enable_line_hover(self.bal_canvas, self.bal_fig, ax, labels, [
            {"label": "Balance", "values": balances, "color": COLOR_BALANCE},
        ], sym)
        self.bal_fig.tight_layout()
        self.bal_canvas.draw()


# ==========================================================================
# Balance Review Tab (with Annual Cash Flow Sankey Diagram)
# ==========================================================================

class BalanceTab(QWidget):
    def __init__(self, db):
        super().__init__()
        self.db = db
        self.converter = CurrencyConverter()
        self._cache = None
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

        header = QLabel("Balance Review")
        _set_cjk_font(header)
        header.setStyleSheet("font-size: 20px; font-weight: bold; color: #2c3e50;")
        layout.addWidget(header)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(8)
        ylbl = QLabel("Year:")
        _set_cjk_font(ylbl)
        ctrl.addWidget(ylbl)
        self.year_combo = QComboBox()
        _set_cjk_font(self.year_combo)
        self._sync_year_combo()
        self.year_combo.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.year_combo.setMinimumWidth(90)
        self.year_combo.currentIndexChanged.connect(self.refresh)
        ctrl.addWidget(self.year_combo)
        ctrl.addStretch()
        layout.addLayout(ctrl)

        charts_row = QHBoxLayout()
        charts_row.setSpacing(8)

        # Left column: combo income / expense / balance chart
        self.comp_fig = Figure(figsize=(4.8, 4.6), dpi=100)
        self.comp_fig.set_facecolor("white")
        self.comp_canvas = MplCanvas(self.comp_fig)
        self.comp_canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.comp_canvas.setMinimumHeight(420)
        charts_row.addWidget(self._chart_card("Monthly Income / Expense / Balance", self.comp_canvas), 3)

        # Middle column: annual cash-flow Sankey diagram
        self.sankey_fig = Figure(figsize=(5.6, 4.6), dpi=100)
        self.sankey_fig.set_facecolor("white")
        self.sankey_canvas = MplCanvas(self.sankey_fig)
        self.sankey_canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.sankey_canvas.setMinimumHeight(420)
        charts_row.addWidget(self._chart_card("Annual Cash Flow (Sankey)", self.sankey_canvas), 4)

        # Right column: income & expense pie charts stacked vertically
        pies_col = QVBoxLayout()
        pies_col.setSpacing(8)

        self.inc_fig = Figure(figsize=(3.2, 2.2), dpi=100)
        self.inc_fig.set_facecolor("white")
        self.inc_canvas = MplCanvas(self.inc_fig)
        self.inc_canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.inc_canvas.setFixedHeight(210)
        pies_col.addWidget(self._chart_card("Income Breakdown", self.inc_canvas))

        self.exp_fig = Figure(figsize=(3.2, 2.2), dpi=100)
        self.exp_fig.set_facecolor("white")
        self.exp_canvas = MplCanvas(self.exp_fig)
        self.exp_canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.exp_canvas.setFixedHeight(210)
        pies_col.addWidget(self._chart_card("Expense Breakdown", self.exp_canvas))

        charts_row.addLayout(pies_col, 2)

        layout.addLayout(charts_row)

        matrix_card = QFrame()
        matrix_card.setStyleSheet(CARD_STYLE)
        mc = QVBoxLayout(matrix_card)
        mc.setContentsMargins(10, 8, 10, 8)
        mc.setSpacing(4)
        mt = QLabel("Monthly Detail by Category")
        _set_cjk_font(mt)
        mt.setStyleSheet("font-size: 13px; font-weight: bold; color: #2c3e50;")
        mc.addWidget(mt)

        self.matrix = QTableWidget()
        self.matrix.setColumnCount(16)
        self.matrix.setHorizontalHeaderLabels(
            ["Category"] + MONTHS + ["Year Total", "Monthly Avg", "Trend"]
        )
        self.matrix.verticalHeader().setVisible(False)
        self.matrix.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.matrix.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.matrix.setStyleSheet("""
            QTableWidget { border: 1px solid #ecf0f1; border-radius: 5px; gridline-color: #ecf0f1; font-size: 11px; }
            QHeaderView::section { background-color: #f8f9fa; padding: 4px; border: none; font-weight: bold; font-size: 10px; }
        """)
        enable_column_memory(
            self.matrix, "balance_matrix", stretch_column=None,
            default_widths=[150] + [72] * 12 + [95, 95, 130]
        )
        mc.addWidget(self.matrix)
        layout.addWidget(matrix_card)

        scroll.setWidget(content)
        outer.addWidget(scroll)

    def _sync_year_combo(self):
        years = self.db.get_transaction_years()
        prev = self.year_combo.currentData()
        self.year_combo.blockSignals(True)
        self.year_combo.clear()
        for y in years:
            self.year_combo.addItem(str(y), y)
        target = prev if prev in years else datetime.now().year
        idx = self.year_combo.findData(target)
        if idx >= 0:
            self.year_combo.setCurrentIndex(idx)
        elif self.year_combo.count() > 0:
            self.year_combo.setCurrentIndex(self.year_combo.count() - 1)
        self.year_combo.blockSignals(False)

    def _chart_card(self, title, canvas):
        card = QFrame()
        card.setStyleSheet(CARD_STYLE)
        v = QVBoxLayout(card)
        v.setContentsMargins(10, 6, 10, 6)
        v.setSpacing(2)
        lbl = QLabel(title)
        _set_cjk_font(lbl)
        lbl.setStyleSheet("font-size: 12px; font-weight: bold; color: #2c3e50;")
        v.addWidget(lbl)
        v.addWidget(canvas)
        return card

    def _symbol(self):
        return currency_symbol(self.db.get_base_currency())

    def refresh(self):
        self._sync_year_combo()
        self._cache = self._compute(int(self.year_combo.currentData()))
        self._draw_composite()
        self._draw_pies()
        self._draw_sankey()
        self._fill_matrix()

    def _compute(self, year):
        now = datetime.now()
        latest = now.month if year == now.year else 12

        cats = self.db.get_categories()
        cat_info = {c.id: c for c in cats}

        txns = self.db.get_transactions(
            start_date=f"{year}-01-01", end_date=f"{year}-12-31"
        )

        inc_month = [0.0] * 13
        exp_month = [0.0] * 13
        txn_month = [0] * 13
        inc_cat = {}
        exp_cat = {}

        for t in txns:
            m = int(t["date"][5:7])
            txn_month[m] += 1
            amt = float(t.get("base_amount", t["amount"]))
            cid = t["category_id"]
            c = cat_info.get(cid)
            name = c.name if c else "Unknown"
            color = c.color if c else "#999999"
            icon = (c.icon + " ") if c and c.icon else ""
            target = inc_cat if t["type"] == "income" else exp_cat
            if t["type"] == "income":
                inc_month[m] += amt
            else:
                exp_month[m] += amt
            d = target.setdefault(cid, {"name": icon + name, "color": color, "by": [0.0] * 13})
            d["by"][m] += amt

        def finalize(store):
            rows = []
            for d in store.values():
                total = sum(d["by"][1:13])
                avg = total / latest if latest else 0
                rows.append({
                    "name": d["name"], "color": d["color"],
                    "by": d["by"], "total": total, "avg": avg,
                })
            rows.sort(key=lambda r: r["total"], reverse=True)
            return rows

        inc_rows = finalize(inc_cat)
        exp_rows = finalize(exp_cat)

        inc_disp = [(inc_month[m] if txn_month[m] > 0 else None) for m in range(13)]
        exp_disp = [(exp_month[m] if txn_month[m] > 0 else None) for m in range(13)]
        balance_month = [
            (inc_disp[m] - exp_disp[m])
            if (inc_disp[m] is not None and exp_disp[m] is not None) else None
            for m in range(13)
        ]

        inc_total_year = sum(inc_month[1:latest + 1])
        exp_total_year = sum(exp_month[1:latest + 1])
        balance_total = inc_total_year - exp_total_year
        saving_month = []
        for m in range(1, 13):
            if txn_month[m] == 0:
                saving_month.append(None)
            else:
                saving_month.append(
                    (balance_month[m] / inc_disp[m] * 100.0)
                    if (inc_disp[m] is not None and inc_disp[m] > 0) else 0.0
                )

        return {
            "year": year,
            "latest": latest,
            "txn_month": txn_month,
            "inc_month": inc_disp,
            "exp_month": exp_disp,
            "inc_rows": inc_rows,
            "exp_rows": exp_rows,
            "balance_month": balance_month,
            "saving_month": saving_month,
            "inc_total_year": inc_total_year,
            "exp_total_year": exp_total_year,
            "balance_total": balance_total,
            "inc_avg": inc_total_year / latest if latest else 0,
            "exp_avg": exp_total_year / latest if latest else 0,
            "balance_avg": balance_total / latest if latest else 0,
            "annual_sr": (balance_total / inc_total_year * 100.0) if inc_total_year > 0 else 0.0,
        }

    def _draw_composite(self):
        d = self._cache
        self.comp_fig.clear()
        ax = self.comp_fig.add_subplot(111)
        x = list(range(12))
        balance = d["balance_month"][1:13]
        income = d["inc_month"][1:13]
        expense = d["exp_month"][1:13]
        ax2 = ax.twinx()
        bal_bars = [0.0 if b is None else b for b in balance]
        bar_colors = [C_BAL_POS if b >= 0 else C_BAL_NEG for b in bal_bars]

        ax2.bar(x, bal_bars, color=bar_colors, alpha=0.55, width=0.62, label="Balance", zorder=1)
        l1, = ax.plot(x, income, color=C_INCOME, linewidth=1.6, marker="o", markersize=3, label="Income", zorder=3)
        l2, = ax.plot(x, expense, color=C_EXPENSE, linewidth=1.6, marker="o", markersize=3, label="Expense", zorder=3)
        ax.axhline(0, color="#999999", linewidth=0.8, zorder=2)
        ax.set_xticks(x)
        ax.set_xticklabels(MONTHS, fontsize=8)
        ax.set_ylabel(f"{self.db.get_base_currency()} (Income / Expense)", fontsize=9)
        ax2.set_ylabel("Balance", fontsize=9)
        ax.grid(axis="y", alpha=0.3)
        ax.tick_params(labelsize=8)
        ax2.tick_params(labelsize=8)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, p: f"{v:,.0f}"))
        ax2.yaxis.set_major_formatter(FuncFormatter(lambda v, p: f"{v:,.0f}"))
        ax.legend([l1, l2], ["Income", "Expense"], fontsize=8, loc="upper left")
        ax2.legend(
            handles=[
                Patch(color=C_BAL_POS, label="Balance (+)"),
                Patch(color=C_BAL_NEG, label="Balance (-)"),
            ],
            fontsize=7, loc="upper right",
        )
        enable_line_hover(self.comp_canvas, self.comp_fig, ax, MONTHS, [
            {"label": "Income", "values": income, "color": C_INCOME},
            {"label": "Expense", "values": expense, "color": C_EXPENSE},
        ], self._symbol())
        self.comp_fig.tight_layout()
        self.comp_canvas.draw()

    def _draw_pies(self):
        self._draw_pie(self.inc_fig, self.inc_canvas, self._cache["inc_rows"])
        self._draw_pie(self.exp_fig, self.exp_canvas, self._cache["exp_rows"])

    def _draw_pie(self, fig, canvas, rows):
        fig.clear()
        ax = fig.add_subplot(111)
        total = sum(r["total"] for r in rows)
        if total <= 0:
            ax.text(0.5, 0.5, "No Data", ha="center", va="center", fontsize=11,
                    color="gray", transform=ax.transAxes)
            ax.set_xticks([])
            ax.set_yticks([])
            fig.tight_layout()
            canvas.draw()
            return
        values = [r["total"] for r in rows]
        names = [strip_emoji(r["name"]) for r in rows]
        labels = [
            f"{name}\n{v:,.2f}" if (total and (v / total * 100) >= 5.0) else ""
            for name, v in zip(names, values)
        ]
        colors = [r["color"] for r in rows] or None
        wedges, _, _ = ax.pie(
            values, labels=labels, colors=colors,
            autopct=lambda p: f"{p:.1f}%" if p >= 5.0 else "",
            textprops={"fontsize": 7}, startangle=90, pctdistance=0.75,
        )
        for w in wedges:
            w.set_linewidth(0.5)
            w.set_edgecolor("white")
        ax.axis("equal")
        enable_pie_hover(fig, ax, wedges, names, values, total, self._symbol())
        fig.tight_layout()
        canvas.draw()

    @staticmethod
    def _resolve_label_positions(centers, min_dy=0.058, y_min=0.05, y_max=0.90):
        """Relax label y-coordinates (descending top-to-bottom) so labels never collide."""
        if not centers:
            return []
        ys = list(centers)
        for i in range(1, len(ys)):
            if ys[i] > ys[i - 1] - min_dy:
                ys[i] = ys[i - 1] - min_dy
        if ys[-1] < y_min:
            ys[-1] = y_min
            for i in range(len(ys) - 2, -1, -1):
                if ys[i] < ys[i + 1] + min_dy:
                    ys[i] = ys[i + 1] + min_dy
        if ys[0] > y_max:
            ys[0] = y_max
            for i in range(1, len(ys)):
                if ys[i] > ys[i - 1] - min_dy:
                    ys[i] = ys[i - 1] - min_dy
        return ys

    @staticmethod
    def _sankey_ribbon(ax, x0, y0_bot, y0_top, x1, y1_bot, y1_top, color, alpha=0.38):
        xm = (x0 + x1) * 0.5
        verts = [
            (x0, y0_bot),
            (xm, y0_bot), (xm, y1_bot), (x1, y1_bot),
            (x1, y1_top),
            (xm, y1_top), (xm, y0_top), (x0, y0_top),
            (x0, y0_bot),
        ]
        codes = [
            MplPath.MOVETO,
            MplPath.CURVE4, MplPath.CURVE4, MplPath.CURVE4,
            MplPath.LINETO,
            MplPath.CURVE4, MplPath.CURVE4, MplPath.CURVE4,
            MplPath.CLOSEPOLY,
        ]
        patch = PathPatch(
            MplPath(verts, codes),
            facecolor=color, edgecolor="none", alpha=alpha, zorder=2,
        )
        ax.add_patch(patch)
        return patch

    def _draw_sankey(self):
        d = self._cache
        inc_items = [
            (strip_emoji(r["name"]) or "Income", float(r["total"]), r["color"] or C_INCOME)
            for r in d["inc_rows"] if r["total"] > 0
        ]
        exp_items = [
            (strip_emoji(r["name"]) or "Expense", float(r["total"]), r["color"] or C_EXPENSE)
            for r in d["exp_rows"] if r["total"] > 0
        ]
        inc_total = sum(v for _, v, _ in inc_items)
        exp_total = sum(v for _, v, _ in exp_items)
        balance = inc_total - exp_total
        sym = self._symbol()

        if inc_total <= 0 and exp_total <= 0:
            self.sankey_fig.clear()
            ax = self.sankey_fig.add_subplot(111)
            ax.text(0.5, 0.5, "No Data", ha="center", va="center",
                    fontsize=11, color="gray", transform=ax.transAxes)
            ax.set_axis_off()
            self.sankey_fig.tight_layout()
            self.sankey_canvas.draw()
            return

        right_items = [(name, val, col, False) for name, val, col in exp_items]
        if balance > 0:
            right_items.append(("Balance", balance, C_BALANCE, True))

        right_total = sum(v for _, v, _, _ in right_items)
        flow_max = max(inc_total, right_total, 1e-9)

        self.sankey_fig.clear()
        ax = self.sankey_fig.add_subplot(111)
        ax.set_xlim(-0.96, 2.96)
        ax.set_ylim(0.0, 1.0)
        ax.set_axis_off()

        x_left, x_hub, x_right = 0.0, 0.97, 1.945
        nw = 0.055
        hub_w = 0.060
        center_y = 0.48
        hub_h = 0.72
        hub_top = center_y + hub_h * 0.5
        hub_bot = center_y - hub_h * 0.5
        avail_h = 0.78

        hover_regions = []

        # Center Hub node
        hub_color = "#2c3e50"
        hub_patch = FancyBboxPatch(
            (x_hub, hub_bot), hub_w, hub_h,
            boxstyle="round,pad=0,rounding_size=0.008",
            facecolor=hub_color, edgecolor="white", linewidth=1.0, zorder=4,
        )
        ax.add_patch(hub_patch)
        hub_title = f"Total Income\n{sym}{inc_total:,.0f}" if inc_total > 0 else f"Total Expense\n{sym}{exp_total:,.0f}"
        ax.text(
            x_hub + hub_w * 0.5, hub_top + 0.025, hub_title,
            ha="center", va="bottom", fontsize=8, fontweight="bold", color="#2c3e50",
        )
        if inc_total > 0:
            bal_sign = "+" if balance > 0 else ("-" if balance < 0 else "")
            sr_pct = (balance / inc_total * 100.0) if inc_total > 0 else 0.0
            bal_clr = C_BALANCE if balance > 0 else C_EXPENSE
            ax.text(
                x_hub + hub_w * 0.5, hub_bot - 0.025,
                f"Balance: {bal_sign}{sym}{abs(balance):,.0f}\n({sr_pct:.1f}%)",
                ha="center", va="top", fontsize=7.5, fontweight="bold", color=bal_clr,
            )
        hub_tip = (
            f"{d['year']} Summary\n"
            f"Income: {sym}{inc_total:,.2f}\n"
            f"Expense: {sym}{exp_total:,.2f}\n"
            f"Balance: {sym}{balance:,.2f}"
        )

        # Left column: Income sources -> Hub
        if inc_items:
            n_l = len(inc_items)
            g_l = min(0.028, 0.22 / max(n_l - 1, 1)) if n_l > 1 else 0.0
            total_bar_l = max(0.04, (avail_h - (n_l - 1) * g_l) * (inc_total / flow_max))
            span_l = total_bar_l + (n_l - 1) * g_l
            cur_y = center_y + span_l * 0.5
            hub_y = hub_top
            min_dy = min(0.085, 0.84 / max(n_l, 1))

            left_rects = []
            for name, val, col in inc_items:
                bh = max(0.004, total_bar_l * (val / inc_total))
                y_top = cur_y
                y_bot = cur_y - bh
                cur_y = y_bot - g_l

                hh = hub_h * (val / flow_max)
                hy_top = hub_y
                hy_bot = hub_y - hh
                hub_y = hy_bot

                node_patch = FancyBboxPatch(
                    (x_left, y_bot), nw, bh,
                    boxstyle="round,pad=0,rounding_size=0.004",
                    facecolor=col, edgecolor="white", linewidth=0.6, zorder=4,
                )
                ax.add_patch(node_patch)
                ribbon_patch = self._sankey_ribbon(
                    ax, x_left + nw, y_bot, y_top, x_hub, hy_bot, hy_top, col, alpha=0.40,
                )
                pct = (val / inc_total * 100.0) if inc_total > 0 else 0.0
                tip = f"{name} → Total Income\n{sym}{val:,.2f}\n{pct:.1f}% of Income"
                hover_regions.append((node_patch, tip))
                hover_regions.append((ribbon_patch, tip))
                left_rects.append((0.5 * (y_top + y_bot), f"{name}\n{sym}{val:,.0f} ({pct:.1f}%)", col))

            label_ys = self._resolve_label_positions([c for c, _, _ in left_rects], min_dy=min_dy)
            for (yc, text, col), ly in zip(left_rects, label_ys):
                if abs(ly - yc) > 0.008:
                    ax.plot([x_left - 0.005, x_left - 0.032], [yc, ly],
                            color="#bdc3c7", linewidth=0.7, zorder=1)
                ax.text(
                    x_left - 0.038, ly, text,
                    ha="right", va="center", fontsize=7.2, color="#2c3e50",
                )

        # Right column: Hub -> Expense categories + positive Balance
        if right_items:
            n_r = len(right_items)
            g_r = min(0.028, 0.22 / max(n_r - 1, 1)) if n_r > 1 else 0.0
            total_bar_r = max(0.04, (avail_h - (n_r - 1) * g_r) * (right_total / flow_max))
            span_r = total_bar_r + (n_r - 1) * g_r
            cur_y = center_y + span_r * 0.5
            hub_y = hub_top
            min_dy = min(0.085, 0.84 / max(n_r, 1))

            right_rects = []
            denom_pct = inc_total if inc_total > 0 else right_total
            for name, val, col, is_bal in right_items:
                bh = max(0.004, total_bar_r * (val / right_total))
                y_top = cur_y
                y_bot = cur_y - bh
                cur_y = y_bot - g_r

                hh = hub_h * (val / flow_max)
                hy_top = hub_y
                hy_bot = hub_y - hh
                hub_y = hy_bot

                node_patch = FancyBboxPatch(
                    (x_right, y_bot), nw, bh,
                    boxstyle="round,pad=0,rounding_size=0.004",
                    facecolor=col, edgecolor="white", linewidth=0.6, zorder=4,
                )
                ax.add_patch(node_patch)
                ribbon_patch = self._sankey_ribbon(
                    ax, x_hub + hub_w, hy_bot, hy_top, x_right, y_bot, y_top,
                    col, alpha=0.52 if is_bal else 0.36,
                )
                pct = (val / denom_pct * 100.0) if denom_pct > 0 else 0.0
                if is_bal:
                    tip = f"Total Income → Balance (Surplus)\n{sym}{val:,.2f}\n{pct:.1f}% Saving Rate"
                    lbl = f"Balance (+)\n{sym}{val:,.0f} ({pct:.1f}%)"
                else:
                    pct_label = "of Income" if inc_total > 0 else "of Expense"
                    tip = f"Total Income → {name}\n{sym}{val:,.2f}\n{pct:.1f}% {pct_label}"
                    lbl = f"{name}\n{sym}{val:,.0f} ({pct:.1f}%)"
                hover_regions.append((node_patch, tip))
                hover_regions.append((ribbon_patch, tip))
                right_rects.append((0.5 * (y_top + y_bot), lbl, is_bal))

            label_ys = self._resolve_label_positions([c for c, _, _ in right_rects], min_dy=min_dy)
            for (yc, text, is_bal), ly in zip(right_rects, label_ys):
                if abs(ly - yc) > 0.008:
                    ax.plot([x_right + nw + 0.005, x_right + nw + 0.032], [yc, ly],
                            color="#bdc3c7", linewidth=0.7, zorder=1)
                ax.text(
                    x_right + nw + 0.038, ly, text,
                    ha="left", va="center", fontsize=7.2,
                    fontweight="bold" if is_bal else "normal",
                    color=C_BALANCE if is_bal else "#2c3e50",
                )

        hover_regions.append((hub_patch, hub_tip))
        enable_sankey_hover(self.sankey_canvas, self.sankey_fig, ax, hover_regions)
        self.sankey_fig.subplots_adjust(left=0.01, right=0.99, top=0.97, bottom=0.03)
        self.sankey_canvas.draw()

    @staticmethod
    def _fmt(v):
        return f"{v:,.2f}"

    @staticmethod
    def _fmt_sr(v):
        return f"{v:.1f}%"

    @staticmethod
    def _sparkline(values, color):
        w, h = 120, 30
        pix = QPixmap(w, h)
        pix.fill(Qt.GlobalColor.transparent)
        lbl = QLabel()
        values = [v for v in values if v is not None]
        if not values or all(v == 0 for v in values):
            lbl.setText("-")
            lbl.setStyleSheet("color: #bbb; font-size: 11px; qproperty-alignment: AlignCenter;")
            return lbl
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(color))
        pen.setWidth(1.5)
        p.setPen(pen)
        mn, mx = min(values), max(values)
        rng = (mx - mn) or 1.0
        n = len(values)
        pad = 3
        pts = [
            QPointF(
                pad + (w - 2 * pad) * (i / (n - 1) if n > 1 else 0.5),
                h - pad - (h - 2 * pad) * ((v - mn) / rng),
            )
            for i, v in enumerate(values)
        ]
        p.drawPolyline(pts)
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(pts[-1], 2.2, 2.2)
        p.end()
        lbl.setPixmap(pix)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        return lbl

    @staticmethod
    def _cell(text, color=None, bold=False, align=Qt.AlignmentFlag.AlignRight):
        item = QTableWidgetItem(text)
        item.setTextAlignment(align | Qt.AlignmentFlag.AlignVCenter)
        if color:
            item.setForeground(QColor(color))
        if bold:
            f = QFont()
            f.setBold(True)
            item.setFont(f)
        return item

    def _fill_matrix(self):
        d = self._cache
        latest = d["latest"]
        m = self.matrix
        m.setUpdatesEnabled(False)

        total_rows = len(d["inc_rows"]) + 1 + len(d["exp_rows"]) + 1 + 2
        m.setRowCount(total_rows)
        r = 0

        def set_row_bg(row, color):
            for c in range(15):
                it = m.item(row, c)
                if it is not None:
                    it.setBackground(QColor(color))
            wgt = m.cellWidget(row, 15)
            if wgt is not None:
                wgt.setStyleSheet(f"background-color: {color};")

        def cat_rows(store, color):
            nonlocal r
            for row in store:
                m.setItem(r, 0, self._cell(row["name"], color=color, align=Qt.AlignmentFlag.AlignLeft))
                for mi in range(12):
                    has = d["txn_month"][mi + 1] > 0
                    m.setItem(r, mi + 1, self._cell("" if not has else self._fmt(row["by"][mi + 1]), color=color))
                m.setItem(r, 13, self._cell(self._fmt(row["total"]), color=color, bold=True))
                m.setItem(r, 14, self._cell(self._fmt(row["avg"]), color=color))
                m.setCellWidget(r, 15, self._sparkline(row["by"][1:latest + 1], color))
                r += 1

        cat_rows(d["inc_rows"], C_INCOME)
        m.setItem(r, 0, self._cell("Total Income", color=C_INCOME, bold=True, align=Qt.AlignmentFlag.AlignLeft))
        for mi in range(12):
            has = d["txn_month"][mi + 1] > 0
            val = d["inc_month"][mi + 1]
            m.setItem(r, mi + 1, self._cell("" if not has else self._fmt(val), color=C_INCOME, bold=True))
        m.setItem(r, 13, self._cell(self._fmt(d["inc_total_year"]), color=C_INCOME, bold=True))
        m.setItem(r, 14, self._cell(self._fmt(d["inc_avg"]), color=C_INCOME, bold=True))
        m.setCellWidget(r, 15, self._sparkline(d["inc_month"][1:latest + 1], C_INCOME))
        set_row_bg(r, "#d5f5e3")
        r += 1

        cat_rows(d["exp_rows"], C_EXPENSE)
        m.setItem(r, 0, self._cell("Total Expense", color=C_EXPENSE, bold=True, align=Qt.AlignmentFlag.AlignLeft))
        for mi in range(12):
            has = d["txn_month"][mi + 1] > 0
            val = d["exp_month"][mi + 1]
            m.setItem(r, mi + 1, self._cell("" if not has else self._fmt(val), color=C_EXPENSE, bold=True))
        m.setItem(r, 13, self._cell(self._fmt(d["exp_total_year"]), color=C_EXPENSE, bold=True))
        m.setItem(r, 14, self._cell(self._fmt(d["exp_avg"]), color=C_EXPENSE, bold=True))
        m.setCellWidget(r, 15, self._sparkline(d["exp_month"][1:latest + 1], C_EXPENSE))
        set_row_bg(r, "#fadbd8")
        r += 1

        m.setItem(r, 0, self._cell("Balance", color=C_BALANCE, bold=True, align=Qt.AlignmentFlag.AlignLeft))
        for mi in range(12):
            has = d["txn_month"][mi + 1] > 0
            bv = d["balance_month"][mi + 1]
            m.setItem(r, mi + 1, self._cell("" if not has else self._fmt(bv), color=C_BALANCE))
        m.setItem(r, 13, self._cell(self._fmt(d["balance_total"]), color=C_BALANCE, bold=True))
        m.setItem(r, 14, self._cell(self._fmt(d["balance_avg"]), color=C_BALANCE, bold=True))
        m.setCellWidget(r, 15, self._sparkline(d["balance_month"][1:latest + 1], C_BALANCE))
        set_row_bg(r, "#e8daef")
        r += 1

        m.setItem(r, 0, self._cell("Saving Rate", color=C_SAVE, bold=True, align=Qt.AlignmentFlag.AlignLeft))
        for mi in range(12):
            sr = d["saving_month"][mi]
            m.setItem(r, mi + 1, self._cell("" if sr is None else self._fmt_sr(sr), color=C_SAVE))
        m.setItem(r, 13, self._cell(self._fmt_sr(d["annual_sr"]), color=C_SAVE, bold=True))
        m.setItem(r, 14, self._cell("-", color="#bbb"))
        m.setItem(r, 15, self._cell("-", color="#bbb"))
        set_row_bg(r, "#d1f2eb")
        r += 1

        m.setRowCount(r)
        m.setUpdatesEnabled(True)
        self._size_matrix()

    def _size_matrix(self):
        m = self.matrix
        for i in range(16):
            m.horizontalHeader().setSectionResizeMode(i, QHeaderView.ResizeMode.Interactive)
        rh = 26
        for i in range(m.rowCount()):
            m.setRowHeight(i, rh)
        m.setMinimumHeight(m.rowCount() * rh + 40)


# ==========================================================================
# Budget & Forecast Tab
# ==========================================================================

class BudgetTab(QWidget):
    def __init__(self, db):
        super().__init__()
        self.db = db
        self.converter = CurrencyConverter()
        self._filling = False
        self._fund_sort_col = None
        self._fund_sort_order = Qt.SortOrder.AscendingOrder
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
        layout.setSpacing(10)

        header = QLabel("Budget")
        _set_cjk_font(header)
        header.setStyleSheet("font-size: 20px; font-weight: bold; color: #2c3e50;")
        layout.addWidget(header)

        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(self._card(self._build_select_accounts()), 1)
        top.addWidget(self._card(self._build_earmarked()), 1)
        layout.addLayout(top)

        layout.addWidget(self._build_summary_section())
        layout.addWidget(self._card(self._build_forecast_section()))

        scroll.setWidget(content)
        outer.addWidget(scroll)
        self.refresh()

    @staticmethod
    def _card(widget):
        card = QFrame()
        card.setStyleSheet("QFrame { background-color: white; border-radius: 10px; border: none; }")
        v = QVBoxLayout(card)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(8)
        v.addWidget(widget)
        return card

    @staticmethod
    def _section_title(text):
        lbl = QLabel(text)
        _set_cjk_font(lbl)
        lbl.setStyleSheet("font-size: 14px; font-weight: bold; color: #2c3e50;")
        return lbl

    @staticmethod
    def _chart_title(text):
        lbl = QLabel(text)
        _set_cjk_font(lbl)
        lbl.setStyleSheet("font-size: 12px; font-weight: bold; color: #2c3e50;")
        return lbl

    def _build_select_accounts(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        v.addWidget(self._section_title("Select Accounts"))
        self.available_list = QListWidget()
        self.available_list.setMinimumHeight(160)
        self.available_list.setStyleSheet("""
            QListWidget { border: 1px solid #ecf0f1; border-radius: 6px; padding: 4px; }
            QListWidget::item { padding: 4px; }
        """)
        self.available_list.itemChanged.connect(self._on_account_toggled)
        v.addWidget(self.available_list)
        return w

    def _on_account_toggled(self, item):
        if self._filling:
            return
        ids = self.db.get_budget_account_ids() or set()
        aid = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            ids.add(aid)
        else:
            ids.discard(aid)
        self.db.set_budget_account_ids(ids)
        self._update_summary()

    def _populate_available(self):
        accounts = self.db.get_accounts()
        selected = self.db.get_budget_account_ids()
        if selected is None:
            selected = {a.id for a in accounts}
            self.db.set_budget_account_ids(selected)
        base = self.db.get_base_currency()
        self._filling = True
        self.available_list.clear()
        for a in accounts:
            converted = self.converter.convert(a.balance, a.currency, base)
            sym = currency_symbol(a.currency)
            item = QListWidgetItem(
                f"{a.name}  [{a.account_type}]  {sym}{a.balance:,.2f}  →  {currency_symbol(base)}{converted:,.2f}"
            )
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if a.id in selected else Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, a.id)
            self.available_list.addItem(item)
        recv = self._total_receivable(base)
        recv_item = QListWidgetItem(f"Receivable (owed to me)   {currency_symbol(base)}{recv:,.2f}")
        recv_item.setFlags(recv_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        recv_item.setCheckState(Qt.CheckState.Checked if RECEIVABLE_ID in selected else Qt.CheckState.Unchecked)
        recv_item.setData(Qt.ItemDataRole.UserRole, RECEIVABLE_ID)
        self.available_list.addItem(recv_item)
        self._filling = False

    def _total_receivable(self, base):
        total = 0.0
        for d in self.db.get_debts():
            if getattr(d, "debtor", "me") == "other" and not getattr(d, "completed", False):
                total += self.converter.convert(d.total_amount - d.paid_amount, d.currency, base)
        return total

    def _build_earmarked(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        row = QHBoxLayout()
        row.addWidget(self._section_title("Earmarked"))
        row.addStretch()
        add_btn = QPushButton("+ Add Fund")
        add_btn.setStyleSheet(
            "QPushButton { background-color: #27ae60; color: white; border: none; padding: 5px 14px; border-radius: 5px; font-size: 12px; }"
            "QPushButton:hover { background-color: #1e8449; }"
        )
        add_btn.clicked.connect(self._add_fund)
        row.addWidget(add_btn)
        v.addLayout(row)

        self.funds_table = QTableWidget()
        self.funds_table.setColumnCount(5)
        self.funds_table.setHorizontalHeaderLabels(
            ["Name", "Amount", "Linked Categories", "Coverage (months)", "Actions"]
        )
        self.funds_table.verticalHeader().setVisible(False)
        self.funds_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.funds_table.setStyleSheet("""
            QTableWidget { border: 1px solid #ecf0f1; border-radius: 6px; gridline-color: #ecf0f1; }
            QHeaderView::section { background-color: #f8f9fa; padding: 6px; border: none; font-weight: bold; }
        """)
        v.addWidget(self.funds_table)
        enable_sort_filter(
            self.funds_table, "funds_table", action_col=4, enable_filter=False,
            on_sort_change=self._apply_fund_sort,
        )
        return w

    def _avg_monthly_expense(self, cat_ids):
        if not cat_ids:
            return 0.0
        today = datetime.now()
        sy, sm = _add_months(today.year, today.month, -11)
        start = f"{sy}-{sm:02d}-01"
        last_day = monthrange(today.year, today.month)[1]
        end = f"{today.year}-{today.month:02d}-{last_day}"
        txs = self.db.get_transactions(start_date=start, end_date=end)
        total = sum(
            float(t.get("base_amount") or 0.0)
            for t in txs
            if t.get("type") == "expense" and t.get("category_id") in cat_ids
        )
        return total / 12.0

    def _populate_funds(self):
        self._funds = self.db.get_funds()
        funds = self._sort_funds(self._funds)
        cats_by_id = {c.id: c for c in self.db.get_categories("expense")}
        self.funds_table.setSortingEnabled(False)
        self.funds_table.setRowCount(len(funds))
        sym = currency_symbol(self.db.get_base_currency())
        for i, f in enumerate(funds):
            self.funds_table.setItem(i, 0, QTableWidgetItem(f["name"]))
            self.funds_table.setItem(i, 1, QTableWidgetItem(f"{sym}{f['amount']:,.2f}"))
            names = [cats_by_id[c].name for c in f["categories"] if c in cats_by_id]
            self.funds_table.setItem(i, 2, QTableWidgetItem(", ".join(names) if names else "—"))
            avg = self._avg_monthly_expense(f["categories"])
            self.funds_table.setItem(i, 3, QTableWidgetItem(f"{f['amount'] / avg:,.1f}" if avg > 0 else "—"))

            widget = QWidget()
            h = QHBoxLayout(widget)
            h.setContentsMargins(4, 2, 4, 2)
            h.setSpacing(4)
            edit_btn = QPushButton("Edit")
            edit_btn.setStyleSheet("QPushButton { background-color: #f39c12; color: white; border: none; padding: 3px 10px; border-radius: 3px; font-size: 11px; } QPushButton:hover { background-color: #e67e22; }")
            edit_btn.clicked.connect(lambda _, fid=f["id"]: self._edit_fund(fid))
            del_btn = QPushButton("Delete")
            del_btn.setStyleSheet("QPushButton { background-color: #e74c3c; color: white; border: none; padding: 3px 10px; border-radius: 3px; font-size: 11px; } QPushButton:hover { background-color: #c0392b; }")
            del_btn.clicked.connect(lambda _, fid=f["id"]: self._delete_fund(fid))
            h.addWidget(edit_btn)
            h.addWidget(del_btn)
            self.funds_table.setCellWidget(i, 4, widget)
            self.funds_table.setRowHeight(i, _ROW_H)
        self.funds_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header_h = self.funds_table.horizontalHeader().height()
        self.funds_table.setMinimumHeight(header_h + max(1, len(funds)) * _ROW_H + 8)

    def _sort_funds(self, funds):
        col = self._fund_sort_col
        if col is None or not funds:
            return funds
        if col == 0:
            key = lambda f: f["name"].lower()
        elif col == 1:
            key = lambda f: f["amount"]
        elif col == 2:
            cats_by_id = {c.id: c.name for c in self.db.get_categories("expense")}
            key = lambda f: ", ".join(cats_by_id.get(c, "") for c in f["categories"])
        elif col == 3:
            key = lambda f: (
                f["amount"] / self._avg_monthly_expense(f["categories"])
                if self._avg_monthly_expense(f["categories"]) > 0 else 0.0
            )
        else:
            return funds
        return sorted(funds, key=key, reverse=(self._fund_sort_order == Qt.SortOrder.DescendingOrder))

    def _apply_fund_sort(self, col, order):
        self._fund_sort_col = col
        self._fund_sort_order = order
        self._populate_funds()

    def _fund_dialog(self, fund=None):
        dlg = QDialog(self)
        dlg.setWindowTitle("Earmarked Fund" if not fund else "Edit Fund")
        dlg.setMinimumWidth(360)
        dlg.setStyleSheet(DIALOG_STYLE)
        layout = QFormLayout(dlg)
        layout.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        name_edit = QLineEdit()
        amount_spin = QDoubleSpinBox()
        amount_spin.setRange(0, 1e15)
        amount_spin.setDecimals(2)
        amount_spin.setSingleStep(100)
        amount_spin.setMaximumWidth(220)

        cat_list = QListWidget()
        cat_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        cats = self.db.get_categories("expense")
        checked = set(fund["categories"]) if fund else set()
        for c in cats:
            it = QListWidgetItem(c.name)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if c.id in checked else Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, c.id)
            cat_list.addItem(it)

        if fund:
            name_edit.setText(fund["name"])
            amount_spin.setValue(fund["amount"])

        layout.addRow("Name:", name_edit)
        layout.addRow("Amount:", amount_spin)
        layout.addRow("Linked Categories:", cat_list)

        btns = QHBoxLayout()
        ok = QPushButton("Save")
        ok.clicked.connect(dlg.accept)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(dlg.reject)
        btns.addWidget(ok)
        btns.addWidget(cancel)
        layout.addRow(btns)

        if dlg.exec():
            selected = [
                cat_list.item(r).data(Qt.ItemDataRole.UserRole)
                for r in range(cat_list.count())
                if cat_list.item(r).checkState() == Qt.CheckState.Checked
            ]
            name = name_edit.text().strip()
            if not name:
                QMessageBox.warning(self, "Invalid", "Name is required.")
                return None
            return name, amount_spin.value(), selected
        return None

    def _add_fund(self):
        res = self._fund_dialog()
        if res:
            self.db.add_fund(*res)
            self.refresh()

    def _edit_fund(self, fid):
        fund = next((f for f in self.db.get_funds() if f["id"] == fid), None)
        if not fund:
            return
        res = self._fund_dialog(fund)
        if res:
            self.db.update_fund(fid, *res)
            self.refresh()

    def _delete_fund(self, fid):
        reply = QMessageBox.question(
            self, "Confirm", "Delete this earmarked fund?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.db.delete_fund(fid)
            self.refresh()

    def _build_summary_section(self):
        self.total_assets_card = self._summary_card("available assets", "#27ae60")
        self.total_earmarked_card = self._summary_card("earmarked", "#e67e22")
        self.available_card = self._summary_card("available", "#2980b9")
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self.total_assets_card)
        row.addWidget(self.total_earmarked_card)
        row.addWidget(self.available_card)
        container = QWidget()
        container.setLayout(row)
        return container

    @staticmethod
    def _summary_card(title, color):
        card = QFrame()
        card.setStyleSheet("QFrame { background-color: white; border-radius: 10px; }")
        v = QVBoxLayout(card)
        v.setContentsMargins(14, 10, 14, 10)
        v.setSpacing(2)
        t = QLabel(title)
        _set_cjk_font(t)
        t.setStyleSheet("font-size: 11px; color: #7f8c8d;")
        val = QLabel("—")
        _set_cjk_font(val)
        val.setObjectName("value")
        val.setStyleSheet(f"font-size: 15px; font-weight: bold; color: {color};")
        v.addWidget(t)
        v.addWidget(val)
        card._value_label = val
        return card

    def _update_summary(self):
        base = self.db.get_base_currency()
        sym = currency_symbol(base)
        ids = self.db.get_budget_account_ids() or set()
        total = sum(
            self.converter.convert(a.balance, a.currency, base)
            for a in self.db.get_accounts() if a.id in ids
        )
        if RECEIVABLE_ID in ids:
            total += self._total_receivable(base)
        earmarked = sum(f["amount"] for f in self.db.get_funds())
        available = total - earmarked
        self.total_assets_card._value_label.setText(f"{sym}{total:,.2f}")
        self.total_earmarked_card._value_label.setText(f"{sym}{earmarked:,.2f}")
        self.available_card._value_label.setText(f"{sym}{available:,.2f}")

    def _build_forecast_section(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        v.addWidget(self._section_title("Future Forecast"))

        charts_row = QHBoxLayout()
        charts_row.setSpacing(10)

        self.line_fig = Figure(figsize=(6, 2.8), dpi=100)
        self.line_fig.set_facecolor("white")
        self.line_canvas = MplCanvas(self.line_fig)
        self.line_canvas.setFixedHeight(260)
        charts_row.addWidget(self._chart_card("Total Assets & Liabilities", self.line_canvas), 1)

        self.bar_fig = Figure(figsize=(6, 2.8), dpi=100)
        self.bar_fig.set_facecolor("white")
        self.bar_canvas = MplCanvas(self.bar_fig)
        self.bar_canvas.setFixedHeight(260)
        charts_row.addWidget(self._chart_card("Balance = Income − Expense", self.bar_canvas), 1)

        v.addLayout(charts_row)

        self.forecast_table = QTableWidget()
        self.forecast_table.setColumnCount(5)
        self.forecast_table.setHorizontalHeaderLabels(["Month", "Assets", "Liabilities", "Income", "Expense"])
        self.forecast_table.verticalHeader().setVisible(False)
        self.forecast_table.setStyleSheet("""
            QTableWidget { border: 1px solid #ecf0f1; border-radius: 6px; gridline-color: #ecf0f1; }
            QHeaderView::section { background-color: #f8f9fa; padding: 6px; border: none; font-weight: bold; }
        """)
        self._filling = False
        self.forecast_table.cellChanged.connect(self._on_forecast_cell_changed)
        v.addWidget(self.forecast_table)
        return w

    def _chart_card(self, title, canvas):
        card = QFrame()
        card.setStyleSheet(CARD_STYLE)
        v = QVBoxLayout(card)
        v.setContentsMargins(10, 6, 10, 6)
        v.setSpacing(2)
        v.addWidget(self._chart_title(title))
        v.addWidget(canvas)
        return card

    @staticmethod
    def _month_series():
        today = datetime.now()
        cur = (today.year, today.month)
        months = [_add_months(cur[0], cur[1], i - 1) for i in range(13)]
        return months, 1

    def _historical_net_worth(self):
        return {
            h["date"][:7]: (h["assets"], h["liabilities"])
            for h in self.db.get_net_worth_history()
        }

    def _compute_series(self):
        all_months, cur_idx = self._month_series()
        hnw = self._historical_net_worth()
        fc = self.db.get_forecast()
        assets, liabilities, incomes, expenses = [], [], [], []
        prev_a = prev_l = None
        for idx, (y, m) in enumerate(all_months):
            label = f"{y}-{m:02d}"
            ov = fc.get(label, {})
            s = self.db.get_monthly_summary(y, m)
            if idx < cur_idx:
                a_def, l_def = hnw[label] if label in hnw else (None, None)
            elif label in hnw:
                a_def, l_def = hnw[label]
            else:
                a_def, l_def = prev_a, prev_l

            if idx <= cur_idx:
                inc = ov.get("income") if ov.get("income") is not None else s["income"]
                exp = ov.get("expense") if ov.get("expense") is not None else s["expense"]
            else:
                inc = ov.get("income") if ov.get("income") is not None else 0.0
                exp = ov.get("expense") if ov.get("expense") is not None else 0.0

            a_ov = ov.get("assets")
            if a_ov is not None:
                a = a_ov
            elif idx < cur_idx:
                a = a_def
            else:
                a = (prev_a + (inc - exp)) if prev_a is not None else (inc - exp)
            l = ov.get("liabilities") if ov.get("liabilities") is not None else (l_def if l_def is not None else prev_l)
            prev_a, prev_l = a, l
            assets.append(a)
            liabilities.append(l)
            incomes.append(inc)
            expenses.append(exp)
        return all_months, cur_idx, assets, liabilities, incomes, expenses

    def _populate_forecast_table(self, series):
        all_months, _, assets, liabilities, incomes, expenses = series
        sym = currency_symbol(self.db.get_base_currency())
        self._filling = True
        self.forecast_table.setRowCount(len(all_months))
        for i, (y, m) in enumerate(all_months):
            label = f"{y}-{m:02d}"
            month_item = QTableWidgetItem(label)
            month_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.forecast_table.setItem(i, 0, month_item)
            a, l, inc, exp = assets[i], liabilities[i], incomes[i], expenses[i]
            cells = [
                "" if a is None else f"{sym}{a:,.2f}",
                "" if l is None else f"{sym}{l:,.2f}",
                f"{sym}{inc:,.2f}",
                f"{sym}{exp:,.2f}",
            ]
            for col, txt in enumerate(cells, start=1):
                item = QTableWidgetItem(txt)
                if i == 0:
                    item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self.forecast_table.setItem(i, col, item)
            self.forecast_table.setRowHeight(i, _ROW_H)
        self._filling = False
        self.forecast_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header_h = self.forecast_table.horizontalHeader().height()
        self.forecast_table.setMinimumHeight(header_h + len(all_months) * _ROW_H + 8)

    def _on_forecast_cell_changed(self, row, col):
        if self._filling or col not in _FC_FIELDS:
            return
        item = self.forecast_table.item(row, col)
        if item is None:
            return
        all_months, _ = self._month_series()
        label = f"{all_months[row][0]}-{all_months[row][1]:02d}"
        text = item.text().strip()
        field = _FC_FIELDS[col]
        if text == "":
            value = None
        else:
            try:
                sym = currency_symbol(self.db.get_base_currency())
                value = float(text.replace(",", "").replace(sym, ""))
            except Exception:
                self._recompute_and_draw()
                return
        self.db.set_forecast_cell(label, field, value)
        self._recompute_and_draw()

    def _recompute_and_draw(self):
        series = self._compute_series()
        self._populate_forecast_table(series)
        self._draw_line(series)
        self._draw_bars(series)

    def _draw_line(self, series):
        all_months, _, assets, liabilities, _, _ = series
        self.line_fig.clear()
        ax = self.line_fig.add_subplot(111)
        x = list(range(len(all_months)))
        if not any(v is not None for v in assets + liabilities):
            ax.text(0.5, 0.5, "No Data", ha="center", va="center", fontsize=11, color="gray", transform=ax.transAxes)
            ax.set_xticks([])
            ax.set_yticks([])
            self.line_fig.tight_layout()
            self.line_canvas.draw()
            return

        ax.plot(x, assets, color=COLOR_ASSETS, linewidth=1.6, linestyle="--", label="Assets")
        ax.plot(x, liabilities, color=COLOR_LIABILITIES, linewidth=1.6, linestyle="--", label="Liabilities")

        labels = [f"{y}-{m:02d}" for y, m in all_months]
        _simplify_xticks(ax, labels, rotation=30)
        _plain_axis(ax)
        ax.set_ylabel(self.db.get_base_currency(), fontsize=9)
        ax.legend(fontsize=9, loc="upper left")
        ax.grid(axis="y", alpha=0.3)
        ax.tick_params(labelsize=8)
        sym = currency_symbol(self.db.get_base_currency())
        enable_line_hover(self.line_canvas, self.line_fig, ax, labels, [
            {"label": "Assets", "values": assets, "color": COLOR_ASSETS},
            {"label": "Liabilities", "values": liabilities, "color": COLOR_LIABILITIES},
        ], sym)
        self.line_fig.tight_layout()
        self.line_canvas.draw()

    def _draw_bars(self, series):
        all_months, _, _, _, incomes, expenses = series
        self.bar_fig.clear()
        ax = self.bar_fig.add_subplot(111)
        balances = [inc - exp for inc, exp in zip(incomes, expenses)]
        x = list(range(len(all_months)))
        ax.bar([x[i] for i, b in enumerate(balances) if b >= 0], [b for b in balances if b >= 0], color=COLOR_BUDGET_BAL_POS)
        ax.bar([x[i] for i, b in enumerate(balances) if b < 0], [b for b in balances if b < 0], color=COLOR_BUDGET_BAL_NEG)
        ax.axhline(y=0, color="#7f8c8d", linewidth=0.8, linestyle="--")

        labels = [f"{y}-{m:02d}" for y, m in all_months]
        _simplify_xticks(ax, labels, rotation=30)
        _plain_axis(ax)
        ax.set_ylabel(self.db.get_base_currency(), fontsize=9)
        ax.legend(handles=[
            Patch(facecolor=COLOR_BUDGET_BAL_POS, label="Surplus"),
            Patch(facecolor=COLOR_BUDGET_BAL_NEG, label="Deficit"),
        ], fontsize=9, loc="upper left")
        ax.grid(axis="y", alpha=0.3)
        ax.tick_params(labelsize=8)
        sym = currency_symbol(self.db.get_base_currency())
        enable_line_hover(self.bar_canvas, self.bar_fig, ax, labels, [
            {"label": "Balance", "values": balances, "color": COLOR_BUDGET_BAL_POS},
        ], sym)
        self.bar_fig.tight_layout()
        self.bar_canvas.draw()

    def _prune_stale_forecasts(self):
        cur = datetime.now().strftime("%Y-%m")
        for month in list(self.db.get_forecast().keys()):
            if month < cur:
                self.db.delete_forecast(month)

    def refresh(self):
        assets, liabilities = compute_net_totals(self.db, self.converter)
        today = datetime.now().strftime("%Y-%m-%d")
        self.db.upsert_net_worth_if_missing(today, assets, liabilities)

        self._prune_stale_forecasts()
        self._populate_available()
        self._populate_funds()
        self._update_summary()
        self._recompute_and_draw()
