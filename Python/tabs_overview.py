"""Overview and analytics tabs: Dashboard (ChartsTab), Balance Review (BalanceTab with Sankey), and Budget (BudgetTab)."""

from calendar import monthrange
from datetime import date, datetime
import base64
import html
import io
import statistics

from PySide6.QtCore import QDate, QPointF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDateEdit, QDialog, QDoubleSpinBox,
    QFileDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QScrollArea, QSizePolicy, QTableWidget, QTableWidgetItem, QTextBrowser,
    QVBoxLayout, QWidget,
)

from matplotlib.backends.backend_agg import FigureCanvasAgg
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

        self.net_fig = Figure(figsize=(8, 3.8), dpi=100)
        self.net_fig.set_facecolor("white")
        self.net_canvas = MplCanvas(self.net_fig)
        self.net_canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.net_canvas.setFixedHeight(380)

        self.ie_bal_fig = Figure(figsize=(8, 3.8), dpi=100)
        self.ie_bal_fig.set_facecolor("white")
        self.ie_bal_canvas = MplCanvas(self.ie_bal_fig)
        self.ie_bal_canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.ie_bal_canvas.setFixedHeight(380)

        charts_row = QHBoxLayout()
        charts_row.setSpacing(8)
        charts_row.addWidget(self._chart_card("Assets & Liabilities Trend", self.net_canvas), 1)
        charts_row.addWidget(self._chart_card("Income vs Expense", self.ie_bal_canvas), 1)
        layout.addLayout(charts_row)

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
        today = datetime.now().strftime("%Y-%m-%d")
        self.db.upsert_net_worth(today, assets, liabilities)

        labels, keys = self._iter_periods(start, end, period)
        incomes, expenses = self._income_expense_for_periods(keys)

        self.draw_assets_liabilities(start, end, period, assets, liabilities, labels=labels)
        self.draw_income_expense_balance(labels, incomes, expenses)
        self._fill_summary_table(start, end, period, labels=labels, incomes=incomes, expenses=expenses,
                                 live_assets=assets, live_liabilities=liabilities)

    def _fill_summary_table(self, start: date, end: date, period: str,
                            labels=None, incomes=None, expenses=None,
                            live_assets=None, live_liabilities=None):
        if labels is None or incomes is None or expenses is None:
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
        if live_assets is None or live_liabilities is None:
            live_assets, live_liabilities = compute_net_totals(self.db, self.converter)
        self._filling = True
        self.summary_table.setUpdatesEnabled(False)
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

        for i in range(len(labels)):
            self.summary_table.setRowHeight(i, row_height)
        self._filling = False
        self.summary_table.setUpdatesEnabled(True)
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
                                live_liabilities: float | None = None,
                                labels=None):
        self.net_fig.clear()
        ax = self.net_fig.add_subplot(111)

        if labels is None:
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
        if not keys:
            return [], []
        if keys[0][0] == "year":
            years = [k[1] for k in keys]
            start_s = f"{min(years)}-01-01"
            end_s = f"{max(years)}-12-31"
        else:
            start_s = f"{keys[0][1]}-{keys[0][2]:02d}-01"
            end_y, end_m = keys[-1][1], keys[-1][2]
            end_s = f"{end_y}-{end_m:02d}-{monthrange(end_y, end_m)[1]:02d}"
        by_ym = self.db.get_monthly_summary_map(start_s, end_s)

        incomes, expenses = [], []
        for key in keys:
            if key[0] == "year":
                _, y = key
                total_in = total_ex = 0.0
                any_data = False
                for m in range(1, 13):
                    entry = by_ym.get(f"{y}-{m:02d}")
                    if entry and entry["count"] > 0:
                        any_data = True
                        total_in += entry["income"]
                        total_ex += entry["expense"]
                incomes.append(total_in if any_data else None)
                expenses.append(total_ex if any_data else None)
            else:
                _, y, m = key
                entry = by_ym.get(f"{y}-{m:02d}")
                if entry and entry["count"] > 0:
                    incomes.append(entry["income"])
                    expenses.append(entry["expense"])
                else:
                    incomes.append(None)
                    expenses.append(None)
        return incomes, expenses

    def draw_income_expense_balance(self, labels, incomes, expenses):
        self.ie_bal_fig.clear()
        ax = self.ie_bal_fig.add_subplot(111)

        if not any(v is not None for v in incomes + expenses):
            ax.text(0.5, 0.5, "No Data", ha="center", va="center",
                    fontsize=11, color="gray", transform=ax.transAxes)
            ax.set_xticks([])
            ax.set_yticks([])
            self.ie_bal_fig.tight_layout()
            self.ie_bal_canvas.draw_idle()
            return

        x = list(range(len(labels)))
        ax.plot(x, incomes, linewidth=1.8,
                label="Income", color=COLOR_INCOME, zorder=3)
        ax.plot(x, expenses, linewidth=1.8,
                label="Expense", color=COLOR_EXPENSE, zorder=3)
        if all(v is not None for v in incomes) and all(v is not None for v in expenses):
            ax.fill_between(x, incomes, alpha=0.08, color=COLOR_INCOME, zorder=2)
            ax.fill_between(x, expenses, alpha=0.08, color=COLOR_EXPENSE, zorder=2)

        _simplify_xticks(ax, labels, rotation=30)
        base = self.db.get_base_currency()
        ax.set_ylabel(base, fontsize=9)
        ax.grid(axis="y", alpha=0.3)
        ax.tick_params(labelsize=8)
        ax.yaxis.set_major_locator(MaxNLocator(6))
        _plain_axis(ax)
        ax.legend(fontsize=8, loc="upper left")

        sym = currency_symbol(base)
        enable_line_hover(self.ie_bal_canvas, self.ie_bal_fig, ax, labels, [
            {"label": "Income", "values": incomes, "color": COLOR_INCOME},
            {"label": "Expense", "values": expenses, "color": COLOR_EXPENSE},
        ], sym)
        self.ie_bal_fig.tight_layout()
        self.ie_bal_canvas.draw_idle()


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
        self._populate_available()
        self._update_summary()

    def _populate_available(self):
        accounts = self.db.get_accounts()
        selected = self.db.get_budget_account_ids()
        if selected is None:
            selected = {a.id for a in accounts}
            self.db.set_budget_account_ids(selected)
        base = self.db.get_base_currency()
        self._filling = True
        self.available_list.setUpdatesEnabled(False)
        self.available_list.clear()
        entries = []
        for a in accounts:
            converted = self.converter.convert(a.balance, a.currency, base)
            sym = currency_symbol(a.currency)
            text = f"{a.name}  [{a.account_type}]  {sym}{a.balance:,.2f}  →  {currency_symbol(base)}{converted:,.2f}"
            entries.append((a.id in selected, text, a.id))
        recv = self._total_receivable(base)
        entries.append((
            RECEIVABLE_ID in selected,
            f"Receivable (owed to me)   {currency_symbol(base)}{recv:,.2f}",
            RECEIVABLE_ID,
        ))
        # Sort selected (checked) accounts to the top, preserving relative order within each group
        entries.sort(key=lambda e: 0 if e[0] else 1)
        for is_checked, text, uid in entries:
            item = QListWidgetItem(text)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if is_checked else Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, uid)
            self.available_list.addItem(item)
        self.available_list.setUpdatesEnabled(True)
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
        self.funds_table.setUpdatesEnabled(False)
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
        self.funds_table.setUpdatesEnabled(True)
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

# ==========================================================================
# Annual Financial Report Tab (Clean Executive Multi-Dimensional Analytics v3)
# ==========================================================================

class ReportTab(QWidget):
    def __init__(self, db):
        super().__init__()
        self.db = db
        self.converter = CurrencyConverter()
        self._last_data = None
        self._last_html_preview = ""
        self._last_charts = {}
        self._last_vp_w = 0
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        header_row = QHBoxLayout()
        header = QLabel("Annual Financial Report")
        _set_cjk_font(header)
        header.setStyleSheet("font-size: 18px; font-weight: bold; color: #0f172a;")
        header_row.addWidget(header)
        header_row.addStretch()
        layout.addLayout(header_row)

        ctrl_card = QFrame()
        ctrl_card.setStyleSheet(CARD_STYLE)
        ctrl = QHBoxLayout(ctrl_card)
        ctrl.setContentsMargins(10, 6, 10, 6)
        ctrl.setSpacing(8)

        ylbl = QLabel("Year:")
        _set_cjk_font(ylbl)
        ctrl.addWidget(ylbl)

        self.year_combo = QComboBox()
        _set_cjk_font(self.year_combo)
        self.year_combo.setMinimumWidth(92)
        self._sync_year_combo()
        self.year_combo.currentIndexChanged.connect(self.refresh)
        ctrl.addWidget(self.year_combo)

        gen_btn = QPushButton("Generate Report")
        gen_btn.setStyleSheet(
            "QPushButton { background-color: #1e3a5f; color: white; border: none; padding: 5px 14px; border-radius: 5px; font-size: 12px; font-weight: bold; }"
            "QPushButton:hover { background-color: #152b47; }"
        )
        gen_btn.clicked.connect(self.refresh)
        ctrl.addWidget(gen_btn)

        export_pdf_btn = QPushButton("Export PDF")
        export_pdf_btn.setStyleSheet(
            "QPushButton { background-color: #0f766e; color: white; border: none; padding: 5px 14px; border-radius: 5px; font-size: 12px; font-weight: bold; }"
            "QPushButton:hover { background-color: #115e59; }"
        )
        export_pdf_btn.clicked.connect(self.export_pdf)
        ctrl.addWidget(export_pdf_btn)

        ctrl.addStretch()
        layout.addWidget(ctrl_card)

        self.preview = QTextBrowser()
        self.preview.setOpenExternalLinks(True)
        self.preview.setStyleSheet(
            "QTextBrowser { background-color: #f8fafc; border: 1px solid #d5dce4; border-radius: 6px; padding: 4px; }"
        )
        layout.addWidget(self.preview, 1)

    def _sync_year_combo(self):
        prev_year = self.year_combo.currentData()
        self.year_combo.blockSignals(True)
        self.year_combo.clear()
        years = sorted(set(self.db.get_transaction_years() or [datetime.now().year]), reverse=True)
        for y in years:
            self.year_combo.addItem(str(y), int(y))
        idx = self.year_combo.findData(prev_year) if prev_year is not None else 0
        self.year_combo.setCurrentIndex(max(0, idx))
        self.year_combo.blockSignals(False)

    # ---- Formatting helpers ----
    def _conv(self, amount, currency, base):
        if currency == base:
            return float(amount)
        try:
            return float(self.converter.convert(float(amount), currency, base))
        except Exception:
            return float(amount)

    @staticmethod
    def _fmt_yoy_badge(cur, prev, invert=False):
        diff = cur - prev
        if abs(prev) > 1e-9:
            pct = diff / abs(prev) * 100.0
            text = f"{pct:+.1f}%"
        elif abs(diff) > 1e-9:
            text = "new"
        else:
            text = "0.0%"
        good = (diff <= 0) if invert else (diff >= 0)
        bg = "#dcfce7" if good else "#fee2e2"
        fg = "#166534" if good else "#991b1b"
        return (
            f'<span style="background-color:{bg};color:{fg};padding:1px 5px;'
            f'font-size:9px;font-weight:bold;">{html.escape(text)}</span>'
        )

    @staticmethod
    def _fmt_yoy_cell(cur, prev, sym, invert=False):
        diff = cur - prev
        sign = "+" if diff >= 0 else "-"
        if abs(prev) > 1e-9:
            pct = diff / abs(prev) * 100.0
            text = f"{sign}{sym}{abs(diff):,.0f} ({pct:+.1f}%)"
        elif abs(diff) > 1e-9:
            text = f"{sign}{sym}{abs(diff):,.0f} (new)"
        else:
            text = "0 (0.0%)"
        good = (diff <= 0) if invert else (diff >= 0)
        color = "#15803d" if good else "#b91c1c"
        return f'<span style="color:{color};font-weight:bold;">{html.escape(text)}</span>'

    # ---- Data computation ----
    def _year_summary(self, year, base):
        txs = self.db.get_transactions(start_date=f"{year}-01-01", end_date=f"{year}-12-31")
        inc = 0.0
        exp = 0.0
        inc_by_cat = {}
        exp_by_cat = {}
        monthly = {m: {"income": 0.0, "expense": 0.0} for m in range(1, 13)}
        fx_tx_volume = {}
        count = 0

        for t in txs:
            amt_raw = float(t["amount"])
            cur_code = t.get("currency") or base
            amt = self._conv(amt_raw, cur_code, base)
            tp = t["type"]
            cat_name = strip_emoji(t.get("category_name") or "Uncategorized") or "Uncategorized"
            try:
                m = int(str(t["date"])[5:7])
            except Exception:
                m = 0
            count += 1
            if cur_code != base:
                fx_tx_volume[cur_code] = fx_tx_volume.get(cur_code, 0.0) + abs(amt_raw)
            if tp == "income":
                inc += amt
                inc_by_cat[cat_name] = inc_by_cat.get(cat_name, 0.0) + amt
                if 1 <= m <= 12:
                    monthly[m]["income"] += amt
            elif tp == "expense":
                exp += amt
                exp_by_cat[cat_name] = exp_by_cat.get(cat_name, 0.0) + amt
                if 1 <= m <= 12:
                    monthly[m]["expense"] += amt

        net = inc - exp
        savings_rate = (net / inc * 100.0) if inc > 0 else 0.0
        expense_ratio = (exp / inc * 100.0) if inc > 0 else (100.0 if exp > 0 else 0.0)

        active_months = [m for m in range(1, 13) if monthly[m]["income"] > 0 or monthly[m]["expense"] > 0]
        n_active = max(1, len(active_months))
        avg_inc = inc / n_active
        avg_exp = exp / n_active

        inc_series = [monthly[m]["income"] for m in active_months] if active_months else [0.0]
        exp_series = [monthly[m]["expense"] for m in active_months] if active_months else [0.0]
        inc_cv = (statistics.pstdev(inc_series) / avg_inc * 100.0) if len(inc_series) >= 2 and avg_inc > 0 else 0.0
        exp_cv = (statistics.pstdev(exp_series) / avg_exp * 100.0) if len(exp_series) >= 2 and avg_exp > 0 else 0.0

        inc_sorted = sorted(inc_by_cat.items(), key=lambda x: x[1], reverse=True)
        exp_sorted = sorted(exp_by_cat.items(), key=lambda x: x[1], reverse=True)
        top1_inc_share = (inc_sorted[0][1] / inc * 100.0) if inc > 0 and inc_sorted else 0.0
        top3_exp_share = (sum(v for _, v in exp_sorted[:3]) / exp * 100.0) if exp > 0 and exp_sorted else 0.0

        best_month = max(active_months, key=lambda m: monthly[m]["income"] - monthly[m]["expense"]) if active_months else None
        worst_month = min(active_months, key=lambda m: monthly[m]["income"] - monthly[m]["expense"]) if active_months else None

        return {
            "year": year,
            "count": count,
            "income": inc,
            "expense": exp,
            "net": net,
            "savings_rate": savings_rate,
            "expense_ratio": expense_ratio,
            "avg_inc": avg_inc,
            "avg_exp": avg_exp,
            "inc_cv": inc_cv,
            "exp_cv": exp_cv,
            "top1_inc_share": top1_inc_share,
            "top3_exp_share": top3_exp_share,
            "best_month": best_month,
            "worst_month": worst_month,
            "active_months": len(active_months),
            "inc_by_cat": inc_by_cat,
            "exp_by_cat": exp_by_cat,
            "monthly": monthly,
            "fx_tx_volume": fx_tx_volume,
        }

    def _compute_report_data(self, year):
        base = self.db.get_base_currency()
        sym = currency_symbol(base)
        cur = self._year_summary(year, base)
        prev = self._year_summary(year - 1, base)
        has_prev = prev["count"] > 0

        # Accounts & asset allocation (aligned with tabs_manage.py TYPE_TO_BUCKET: cash / invest / fixed)
        accounts = self.db.get_accounts()
        alloc = {"Cash": 0.0, "Investment": 0.0, "Fixed": 0.0, "Other": 0.0}
        acct_debt = 0.0
        liquid_cash = 0.0
        fx_asset_exposure = {}

        for a in accounts:
            bal = float(a.balance)
            cur_code = a.currency or base
            val = self._conv(bal, cur_code, base)
            at = (a.account_type or "cash").strip().lower()
            if cur_code != base and val > 0:
                fx_asset_exposure[cur_code] = fx_asset_exposure.get(cur_code, 0.0) + val
            if val < 0:
                acct_debt += abs(val)
            else:
                if at in ("invest", "investment", "stock", "brokerage", "etf", "fund", "crypto"):
                    alloc["Investment"] += val
                elif at in ("fixed", "property", "asset", "real estate"):
                    alloc["Fixed"] += val
                elif at in ("cash", "bank", "checking", "savings"):
                    alloc["Cash"] += val
                    liquid_cash += val
                else:
                    # Match tabs_manage.py default bucket fallback ("cash")
                    alloc["Cash"] += val
                    liquid_cash += val

        # Debts: stock, maturity buckets, estimated DSR & interest rate shock
        debts = self.db.get_debts()
        debt_owe = 0.0
        debt_recv = 0.0
        weighted_rate_num = 0.0
        annual_interest = 0.0
        est_monthly_ds = 0.0
        high_rate_debts = []
        maturity_buckets = {
            "Overdue": 0.0,
            "<= 12 mo": 0.0,
            "1-3 yr": 0.0,
            "> 3 yr": 0.0,
            "No Due Date": 0.0,
        }
        today = datetime.now().date()
        for d in debts:
            if d.completed:
                continue
            rem = max(0.0, float(d.total_amount) - float(d.paid_amount))
            val = self._conv(rem, d.currency or base, base)
            rate = float(d.interest_rate or 0.0)
            if (d.debtor or "me") == "me":
                debt_owe += val
                weighted_rate_num += val * rate
                ann_i = val * rate / 100.0
                annual_interest += ann_i
                if rate >= 6.0 and val > 0:
                    high_rate_debts.append((d.name, val, rate))

                months_left = None
                if d.due_date:
                    try:
                        due_dt = datetime.strptime(str(d.due_date)[:10], "%Y-%m-%d").date()
                        delta_days = (due_dt - today).days
                        if delta_days < 0:
                            maturity_buckets["Overdue"] += val
                        elif delta_days <= 365:
                            maturity_buckets["<= 12 mo"] += val
                        elif delta_days <= 365 * 3:
                            maturity_buckets["1-3 yr"] += val
                        else:
                            maturity_buckets["> 3 yr"] += val
                        months_left = max(1.0, delta_days / 30.4375)
                    except Exception:
                        maturity_buckets["No Due Date"] += val
                else:
                    maturity_buckets["No Due Date"] += val

                if val > 0:
                    if months_left is not None and months_left > 0:
                        r_m = (rate / 100.0) / 12.0
                        if r_m > 0:
                            est_monthly_ds += val * (r_m * (1 + r_m) ** months_left) / (((1 + r_m) ** months_left) - 1)
                        else:
                            est_monthly_ds += val / months_left
                    else:
                        est_monthly_ds += ann_i / 12.0
            else:
                debt_recv += val

        if debt_recv > 0:
            alloc["Receivable"] = debt_recv

        gross_assets = sum(alloc.values())
        total_liabilities = acct_debt + debt_owe
        current_nw = gross_assets - total_liabilities
        weighted_avg_rate = (weighted_rate_num / debt_owe) if debt_owe > 0 else 0.0

        # Ratios
        debt_to_asset = (total_liabilities / gross_assets * 100.0) if gross_assets > 0 else 0.0
        dti = (total_liabilities / cur["income"] * 100.0) if cur["income"] > 0 else 0.0
        dsr = (est_monthly_ds / cur["avg_inc"] * 100.0) if cur["avg_inc"] > 0 else 0.0
        runway_months = (liquid_cash / cur["avg_exp"]) if cur["avg_exp"] > 0 else 0.0
        cash_share = (alloc["Cash"] / gross_assets * 100.0) if gross_assets > 0 else 0.0
        invest_share = (alloc["Investment"] / gross_assets * 100.0) if gross_assets > 0 else 0.0

        # Interest rate stress test (+1% and +2%)
        stress_1_ann = debt_owe * 0.01
        stress_2_ann = debt_owe * 0.02
        stress_1_mo = stress_1_ann / 12.0
        stress_2_mo = stress_2_ann / 12.0

        # Net worth snapshots + period return & max drawdown
        nw_hist = self.db.get_net_worth_history()
        year_prefix = f"{year}-"
        nw_year = [r for r in nw_hist if str(r.get("date", "")).startswith(year_prefix)]
        nw_series = nw_year if len(nw_year) >= 2 else nw_hist[-12:]
        nw_return_pct = None
        nw_max_dd_pct = None
        if len(nw_series) >= 2:
            vals = [float(r.get("net_worth", float(r.get("assets", 0.0)) - float(r.get("liabilities", 0.0)))) for r in nw_series]
            first_v = vals[0]
            if abs(first_v) > 1e-9:
                nw_return_pct = (vals[-1] - first_v) / abs(first_v) * 100.0
            peak = vals[0]
            max_dd = 0.0
            for v in vals:
                if v > peak:
                    peak = v
                if peak > 1e-9:
                    dd = (v - peak) / peak * 100.0
                    if dd < max_dd:
                        max_dd = dd
            nw_max_dd_pct = max_dd

        # FX Disclosure
        all_fx_codes = sorted(set(list(cur["fx_tx_volume"].keys()) + list(fx_asset_exposure.keys())))
        fx_rows = []
        total_fx_asset_pct = 0.0
        for code in all_fx_codes:
            try:
                rate = float(self.converter.get_rate(code, base))
            except Exception:
                rate = None
            asset_v = fx_asset_exposure.get(code, 0.0)
            asset_pct = (asset_v / gross_assets * 100.0) if gross_assets > 0 else 0.0
            total_fx_asset_pct += asset_pct
            fx_rows.append({
                "currency": code,
                "rate": rate,
                "tx_vol_raw": cur["fx_tx_volume"].get(code, 0.0),
                "asset_base": asset_v,
                "asset_pct": asset_pct,
            })
        try:
            fx_time = self.converter.get_rate_time() or "Unavailable"
        except Exception:
            fx_time = "Unavailable"

        # ---- Smart Multi-Dimensional Insights & Conditional Action Plan ----
        insights = []
        actions = []

        # 1. Savings & Operating Cash Flow
        if cur["income"] > 0:
            if cur["savings_rate"] >= 35:
                insights.append(f"Exceptional savings rate of {cur['savings_rate']:.1f}%, retaining {sym}{cur['net']:,.0f} in net cash flow.")
            elif cur["savings_rate"] >= 20:
                insights.append(f"Healthy savings rate of {cur['savings_rate']:.1f}%, retaining {sym}{cur['net']:,.0f} in net cash flow.")
            elif cur["savings_rate"] >= 10:
                insights.append(f"Moderate savings rate of {cur['savings_rate']:.1f}%; reaching 25% adds {sym}{(cur['income']*0.25 - cur['net']):,.0f}/yr.")
                actions.append(("Medium", "Raise Savings Rate to 25%", f"Trim discretionary spending by {sym}{(cur['income']*0.25 - cur['net'])/max(1, cur['active_months']):,.0f}/mo or expand recurring income."))
            elif cur["savings_rate"] >= 0:
                insights.append(f"Thin savings margin ({cur['savings_rate']:.1f}%). Limited buffer against unexpected expenses.")
                actions.append(("High", "Rebuild Cash Flow Buffer", f"Target ≥15% savings rate by cutting ~{sym}{max(0.0, cur['income']*0.15 - cur['net'])/max(1, cur['active_months']):,.0f}/mo."))
            else:
                insights.append(f"Operating deficit of {sym}{abs(cur['net']):,.0f} ({cur['savings_rate']:.1f}% savings rate).")
                actions.append(("High", "Eliminate Operating Deficit", f"Reduce monthly outflow by ≥{sym}{abs(cur['net'])/max(1, cur['active_months']):,.0f}/mo to reach break-even."))

        # 2. Liquidity & Idle Cash Efficiency
        if cur["avg_exp"] > 0:
            if runway_months > 18 and cash_share > 45:
                excess_cash = max(0.0, liquid_cash - cur["avg_exp"] * 12)
                insights.append(f"High liquidity buffer: {runway_months:.1f} months of average expenses covered in cash.")
                actions.append(("Medium", "Deploy Excess Idle Cash", f"Cash exceeds a 12-mo cushion by ~{sym}{excess_cash:,.0f}; consider gradually allocating surplus into diversified investments or higher-yield instruments."))
            elif runway_months >= 6:
                insights.append(f"Liquid cash covers {runway_months:.1f} months of average expenses.")
            elif runway_months >= 3:
                actions.append(("Medium", "Top Up Emergency Fund", f"Cash runway is {runway_months:.1f} mo; add {sym}{(6 - runway_months)*cur['avg_exp']:,.0f} to reach a 6-month buffer."))
            else:
                actions.append(("High", "Build 3–6 Mo Emergency Fund", f"Current runway is only {runway_months:.1f} mo; prioritize {sym}{max(0.0, 3 - runway_months)*cur['avg_exp']:,.0f} into liquid cash."))

        # 3. Asset Allocation (Cash / Invest)
        if gross_assets > 0:
            if invest_share >= 35 and cash_share >= 10:
                insights.append(f"Balanced capital allocation: {invest_share:.1f}% invested, {cash_share:.1f}% liquid cash.")
            elif invest_share < 15 and runway_months >= 6:
                actions.append(("Low", "Build Long-Term Investment Allocation", f"Investments account for only {invest_share:.1f}% of gross assets while cash covers {runway_months:.1f} mo; review long-term compounding targets."))
            elif cash_share < 10 and runway_months < 3:
                actions.append(("Medium", "Increase Portfolio Liquidity", f"Cash is only {cash_share:.1f}% of gross assets; avoid forced asset sales during short-term shocks."))

        # 4. Net Worth Trajectory & Drawdown
        if nw_return_pct is not None:
            if nw_return_pct >= 0:
                insights.append(f"Net worth snapshot return: {nw_return_pct:+.1f}% (max drawdown {nw_max_dd_pct:.1f}%).")
            else:
                insights.append(f"Net worth snapshot declined {nw_return_pct:.1f}% (max drawdown {nw_max_dd_pct:.1f}%).")
            if nw_max_dd_pct is not None and nw_max_dd_pct <= -15.0:
                actions.append(("Medium", "Review Drawdown Exposure", f"Peak-to-trough snapshot drawdown reached {nw_max_dd_pct:.1f}%; verify concentration risk and volatility tolerance."))

        # 5. Expense Concentration & YoY Category Surge
        if cur["top3_exp_share"] > 65 and cur["expense"] > 0:
            top3 = sorted(cur["exp_by_cat"].items(), key=lambda x: x[1], reverse=True)[:3]
            t3_names = ", ".join(k for k, _ in top3)
            insights.append(f"Expense concentration: top 3 categories ({t3_names}) drive {cur['top3_exp_share']:.1f}% of spending.")
            actions.append(("Low", "Audit Top Cost Drivers", f"{t3_names} represent {cur['top3_exp_share']:.1f}% of spending — even a 10% trim saves {sym}{sum(v for _, v in top3)*0.10:,.0f}/yr."))

        if has_prev and cur["exp_by_cat"]:
            rises = []
            for k, cv in cur["exp_by_cat"].items():
                pv = prev["exp_by_cat"].get(k, 0.0)
                if cv - pv > 0 and (pv == 0 or (cv - pv) / pv >= 0.25):
                    rises.append((k, cv - pv, pv))
            if rises:
                top_rise = max(rises, key=lambda x: x[1])
                if top_rise[1] >= max(1000.0, cur["expense"] * 0.05):
                    pct_txt = "new" if top_rise[2] == 0 else f"+{top_rise[1]/top_rise[2]*100:.0f}%"
                    insights.append(f"Largest YoY spending jump: {top_rise[0]} ({sym}{top_rise[1]:,.0f}, {pct_txt}).")

        # 6. Income Diversification & Operating Leverage
        if has_prev:
            inc_g = (cur["income"] - prev["income"]) / abs(prev["income"]) * 100.0 if prev["income"] > 0 else 0.0
            exp_g = (cur["expense"] - prev["expense"]) / abs(prev["expense"]) * 100.0 if prev["expense"] > 0 else 0.0
            if exp_g > inc_g + 3:
                insights.append(f"Expense growth ({exp_g:+.1f}%) outpaced income growth ({inc_g:+.1f}%) YoY — watch for lifestyle creep.")
                actions.append(("Medium", "Curb Expense Creep", f"Realign annual spending growth closer to income growth ({inc_g:+.1f}% YoY) to preserve margin."))
            elif inc_g > exp_g + 3:
                insights.append(f"Positive operating leverage: income ({inc_g:+.1f}%) outgrew expenses ({exp_g:+.1f}%) YoY.")

        if cur["top1_inc_share"] > 85 and cur["income"] > 0:
            actions.append(("Low", "Diversify Income Streams", f"Single top source supplies {cur['top1_inc_share']:.1f}% of income; building dividend or secondary income lowers concentration risk."))

        # 7. Spending Volatility & Monthly Swing
        if cur["exp_cv"] > 45 and cur["active_months"] >= 3:
            actions.append(("Low", "Smooth Monthly Spending Spikes", f"Monthly expense volatility (CV) is {cur['exp_cv']:.1f}%; plan ahead for large irregular expenses so monthly cash flow stays predictable."))
        if cur["best_month"] is not None and cur["worst_month"] is not None and cur["best_month"] != cur["worst_month"]:
            bn = cur["monthly"][cur["best_month"]]["income"] - cur["monthly"][cur["best_month"]]["expense"]
            wn = cur["monthly"][cur["worst_month"]]["income"] - cur["monthly"][cur["worst_month"]]["expense"]
            insights.append(f"Net cash flow ranged from {sym}{wn:,.0f} ({MONTHS[cur['worst_month']-1]}) to {sym}{bn:,.0f} ({MONTHS[cur['best_month']-1]}).")

        # 8. Debt, Maturity Wall, Rate Shock & Receivables
        if maturity_buckets["Overdue"] > 0:
            actions.append(("High", "Clear Overdue Debt Balance", f"{sym}{maturity_buckets['Overdue']:,.0f} is past due; settle promptly to avoid penalty interest and credit impact."))
        if high_rate_debts:
            top_hr = sorted(high_rate_debts, key=lambda x: x[2], reverse=True)[0]
            actions.append(("High", "Pay Down High-Interest Debt First", f"'{top_hr[0]}' carries {top_hr[2]:.2f}% APR on {sym}{top_hr[1]:,.0f}; prioritize extra principal payments."))
        elif debt_to_asset > 40:
            actions.append(("Medium", "Lower Leverage (Debt-to-Asset)", f"Debt-to-Asset is {debt_to_asset:.1f}%; aim below 35–40% for stronger balance-sheet resilience."))
        if dsr > 35:
            actions.append(("High", "Reduce Debt Service Ratio (DSR)", f"Estimated DSR is {dsr:.1f}% of monthly income (above 35% comfort threshold). Consider refinancing or term restructuring."))
        if debt_owe > 0 and stress_2_mo > 0 and cur["avg_inc"] > 0 and (stress_2_mo / cur["avg_inc"] * 100.0) >= 3.0:
            actions.append(("Medium", "Buffer Against Rate Hikes", f"A +2.0% rate shock adds {sym}{stress_2_mo:,.0f}/mo ({sym}{stress_2_ann:,.0f}/yr) in interest; consider fixing rates or accelerating payoff."))
        if debt_recv > 0 and gross_assets > 0 and (debt_recv / gross_assets * 100.0) >= 10.0:
            actions.append(("Low", "Track Receivable Collection", f"Receivables total {sym}{debt_recv:,.0f} ({debt_recv/gross_assets*100:.1f}% of gross assets); follow up on repayment schedules."))

        # 9. FX Concentration
        if total_fx_asset_pct >= 25.0:
            insights.append(f"Non-{base} currencies represent {total_fx_asset_pct:.1f}% of gross assets — monitor FX translation swings.")

        # Order actions High -> Medium -> Low -> Strength
        prio_order = {"High": 0, "Medium": 1, "Low": 2, "Strength": 3}
        actions.sort(key=lambda x: prio_order.get(x[0], 9))
        if not actions:
            actions.append(("Strength", "Maintain Current Course", "Liquidity, savings, allocation, and debt ratios are all in healthy ranges. Keep reviewing annually."))

        return {
            "year": year,
            "base": base,
            "sym": sym,
            "cur": cur,
            "prev": prev,
            "has_prev": has_prev,
            "alloc": alloc,
            "gross_assets": gross_assets,
            "acct_debt": acct_debt,
            "debt_owe": debt_owe,
            "debt_recv": debt_recv,
            "total_liabilities": total_liabilities,
            "current_nw": current_nw,
            "liquid_cash": liquid_cash,
            "cash_share": cash_share,
            "invest_share": invest_share,
            "debt_to_asset": debt_to_asset,
            "dti": dti,
            "dsr": dsr,
            "est_monthly_ds": est_monthly_ds,
            "annual_interest": annual_interest,
            "stress_1_ann": stress_1_ann,
            "stress_2_ann": stress_2_ann,
            "stress_1_mo": stress_1_mo,
            "stress_2_mo": stress_2_mo,
            "weighted_avg_rate": weighted_avg_rate,
            "maturity_buckets": maturity_buckets,
            "runway_months": runway_months,
            "nw_series": nw_series,
            "nw_return_pct": nw_return_pct,
            "nw_max_dd_pct": nw_max_dd_pct,
            "fx_rows": fx_rows,
            "fx_time": fx_time,
            "total_fx_asset_pct": total_fx_asset_pct,
            "insights": insights,
            "actions": actions,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }

    # ---- Headless Chart Rendering (returns dict with base64 + exact pixel dimensions) ----
    @staticmethod
    def _fig_to_asset(fig, dpi=150):
        buf = io.BytesIO()
        canvas = FigureCanvasAgg(fig)
        canvas.draw()
        fig.savefig(buf, format="png", dpi=dpi, facecolor="white", bbox_inches="tight", pad_inches=0.06)
        raw = buf.getvalue()
        buf.close()
        fig.clear()
        # Parse PNG IHDR width/height directly (zero PIL dependency!)
        w_px = int.from_bytes(raw[16:20], "big")
        h_px = int.from_bytes(raw[20:24], "big")
        return {"b64": base64.b64encode(raw).decode("ascii"), "w": max(1, w_px), "h": max(1, h_px)}

    def _chart_sankey(self, data):
        cur = data["cur"]
        sym = data["sym"]
        inc_total = cur["income"]
        exp_total = cur["expense"]

        fig = Figure(figsize=(8.0, 3.05), dpi=150)
        ax = fig.add_subplot(111)
        ax.set_facecolor("#ffffff")
        ax.set_xlim(0, 10)
        ax.set_ylim(0, 10)
        ax.axis("off")

        if inc_total <= 0 and exp_total <= 0:
            ax.text(5, 5, "No cash flow data for Sankey diagram", ha="center", va="center", color="#94a3b8", fontsize=10)
            return self._fig_to_asset(fig)

        inc_sorted = sorted(cur["inc_by_cat"].items(), key=lambda x: x[1], reverse=True)
        left_items = inc_sorted[:5]
        other_inc = sum(v for _, v in inc_sorted[5:])
        if other_inc > 0:
            left_items.append(("Other Income", other_inc))
        if exp_total > inc_total:
            left_items.append(("Reserves/Deficit", exp_total - inc_total))
        if not left_items:
            left_items = [("No Income", 0.01)]

        exp_sorted = sorted(cur["exp_by_cat"].items(), key=lambda x: x[1], reverse=True)
        right_items = exp_sorted[:6]
        other_exp = sum(v for _, v in exp_sorted[6:])
        if other_exp > 0:
            right_items.append(("Other Expense", other_exp))
        if inc_total > exp_total:
            right_items.append(("Net Savings", inc_total - exp_total))
        if not right_items:
            right_items = [("No Expense", 0.01)]

        total_flow = max(inc_total, exp_total, 1e-6)
        usable_h = 7.6
        y_top = 8.75

        def layout_nodes(items, gap=0.22):
            total_gap = gap * max(0, len(items) - 1)
            avail = max(1.0, usable_h - total_gap)
            raw_h = [max(0.32, (v / total_flow) * avail) for _, v in items]
            scale = avail / sum(raw_h)
            heights = [h * scale for h in raw_h]
            nodes = []
            y = y_top
            for (nm, val), h in zip(items, heights):
                nodes.append((nm, val, y - h, y))
                y -= h + gap
            return nodes

        left_nodes = layout_nodes(left_items, gap=0.22)
        right_nodes = layout_nodes(right_items, gap=0.18)

        mid_x0, mid_x1 = 4.68, 5.32
        mid_y0, mid_y1 = y_top - usable_h, y_top

        def draw_ribbon(x0, y0_bot, y0_top, x1, y1_bot, y1_top, color, alpha=0.30):
            cx = (x0 + x1) * 0.5
            verts = [
                (x0, y0_top),
                (cx, y0_top), (cx, y1_top), (x1, y1_top),
                (x1, y1_bot),
                (cx, y1_bot), (cx, y0_bot), (x0, y0_bot),
                (x0, y0_top),
            ]
            codes = [
                MplPath.MOVETO,
                MplPath.CURVE4, MplPath.CURVE4, MplPath.CURVE4,
                MplPath.LINETO,
                MplPath.CURVE4, MplPath.CURVE4, MplPath.CURVE4,
                MplPath.CLOSEPOLY,
            ]
            ax.add_patch(PathPatch(MplPath(verts, codes), facecolor=color, edgecolor="none", alpha=alpha))

        inc_colors = ["#059669", "#10b981", "#0d9488", "#14b8a6", "#34d399", "#64748b"]
        exp_colors = ["#dc2626", "#e11d48", "#f97316", "#f59e0b", "#6366f1", "#8b5cf6", "#64748b"]

        left_x0, left_x1 = 2.25, 2.50
        right_x0, right_x1 = 7.50, 7.75

        ax.add_patch(FancyBboxPatch((mid_x0, mid_y0), mid_x1 - mid_x0, mid_y1 - mid_y0,
                                    boxstyle="round,pad=0.02,rounding_size=0.08",
                                    facecolor="#1e3a5f", edgecolor="none"))
        ax.text((mid_x0 + mid_x1) / 2, y_top + 0.28, f"Cash Pool\n{sym}{total_flow:,.0f}",
                ha="center", va="bottom", fontsize=7.8, fontweight="bold", color="#0f172a")

        cy_l = mid_y1
        for i, (nm, val, y0, y1) in enumerate(left_nodes):
            col = "#dc2626" if nm == "Reserves/Deficit" else inc_colors[i % len(inc_colors)]
            ax.add_patch(FancyBboxPatch((left_x0, y0), left_x1 - left_x0, y1 - y0,
                                        boxstyle="round,pad=0.01,rounding_size=0.04",
                                        facecolor=col, edgecolor="none"))
            band = (val / total_flow) * usable_h
            draw_ribbon(left_x1, y0, y1, mid_x0, cy_l - band, cy_l, col, alpha=0.30)
            cy_l -= band
            lbl = (nm[:14] + "…") if len(nm) > 15 else nm
            pct = val / total_flow * 100.0
            ax.text(left_x0 - 0.14, (y0 + y1) / 2, f"{lbl}\n{sym}{val:,.0f} ({pct:.0f}%)",
                    ha="right", va="center", fontsize=6.9, color="#1e293b")

        cy_r = mid_y1
        for i, (nm, val, y0, y1) in enumerate(right_nodes):
            col = "#059669" if nm == "Net Savings" else exp_colors[i % len(exp_colors)]
            ax.add_patch(FancyBboxPatch((right_x0, y0), right_x1 - right_x0, y1 - y0,
                                        boxstyle="round,pad=0.01,rounding_size=0.04",
                                        facecolor=col, edgecolor="none"))
            band = (val / total_flow) * usable_h
            draw_ribbon(mid_x1, cy_r - band, cy_r, right_x0, y0, y1, col, alpha=0.30)
            cy_r -= band
            lbl = (nm[:14] + "…") if len(nm) > 15 else nm
            pct = val / total_flow * 100.0
            ax.text(right_x1 + 0.14, (y0 + y1) / 2, f"{lbl}\n{sym}{val:,.0f} ({pct:.0f}%)",
                    ha="left", va="center", fontsize=6.9, color="#1e293b")

        ax.set_title(f"{data['year']} Cash Flow Sankey  (Income  →  Outflows & Net Savings)",
                     fontsize=9.2, fontweight="bold", color="#0f172a", pad=3)
        fig.subplots_adjust(left=0.01, right=0.99, top=0.89, bottom=0.01)
        return self._fig_to_asset(fig)

    def _chart_monthly_cashflow(self, data):
        cur = data["cur"]
        incomes = [cur["monthly"][m]["income"] for m in range(1, 13)]
        expenses = [cur["monthly"][m]["expense"] for m in range(1, 13)]
        nets = [i - e for i, e in zip(incomes, expenses)]

        fig = Figure(figsize=(8.0, 2.55), dpi=150)
        ax = fig.add_subplot(111)
        ax.set_facecolor("#ffffff")
        x = list(range(12))
        w = 0.36
        ax.bar([i - w / 2 for i in x], incomes, width=w, color="#16a34a", label="Income", alpha=0.88)
        ax.bar([i + w / 2 for i in x], expenses, width=w, color="#dc2626", label="Expense", alpha=0.84)
        ax.plot(x, nets, color="#1e3a5f", linewidth=1.8, label="Net Cash Flow")
        ax.axhline(0, color="#94a3b8", linewidth=0.8)
        ax.set_xticks(x)
        ax.set_xticklabels(MONTHS, fontsize=7.5)
        ax.tick_params(axis="y", labelsize=7.5)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}"))
        ax.grid(axis="y", linestyle="--", alpha=0.35, color="#cbd5e1")
        ax.set_axisbelow(True)
        for sp in ("top", "right"):
            ax.spines[sp].set_visible(False)
        ax.set_title(f"{data['year']} Monthly Income, Expense & Net Cash Flow ({data['base']})",
                     fontsize=9.2, fontweight="bold", color="#0f172a", pad=5)
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.17), ncol=3, frameon=False, fontsize=7.5)
        fig.subplots_adjust(left=0.09, right=0.98, top=0.86, bottom=0.25)
        return self._fig_to_asset(fig)

    def _chart_categories(self, data):
        cur = data["cur"]
        fig = Figure(figsize=(8.0, 2.45), dpi=150)
        panels = [
            ("Top Income Categories", cur["inc_by_cat"], "#16a34a"),
            ("Top Expense Categories", cur["exp_by_cat"], "#dc2626"),
        ]
        for idx, (title, cat_map, color) in enumerate(panels, 1):
            ax = fig.add_subplot(1, 2, idx)
            ax.set_facecolor("#ffffff")
            items = sorted(cat_map.items(), key=lambda x: x[1], reverse=True)[:6]
            if not items:
                ax.text(0.5, 0.5, "No data", ha="center", va="center", color="#94a3b8", fontsize=9)
                ax.set_axis_off()
            else:
                labels = [(k[:15] + "…") if len(k) > 16 else k for k, _ in items][::-1]
                vals = [v for _, v in items][::-1]
                bars = ax.barh(labels, vals, color=color, alpha=0.84, height=0.60)
                max_v = max(vals) if vals else 1.0
                ax.set_xlim(0, max_v * 1.28)
                for b, v in zip(bars, vals):
                    ax.text(v + max_v * 0.02, b.get_y() + b.get_height() / 2,
                            f"{v:,.0f}", va="center", fontsize=6.7, color="#334155")
                ax.tick_params(axis="both", labelsize=7.2)
                ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}"))
                ax.grid(axis="x", linestyle="--", alpha=0.3, color="#cbd5e1")
                ax.set_axisbelow(True)
                for sp in ("top", "right"):
                    ax.spines[sp].set_visible(False)
            ax.set_title(title, fontsize=8.8, fontweight="bold", color="#0f172a", pad=4)
        fig.subplots_adjust(left=0.14, right=0.97, top=0.85, bottom=0.16, wspace=0.46)
        return self._fig_to_asset(fig)

    def _chart_yoy_and_allocation(self, data):
        fig = Figure(figsize=(8.0, 2.55), dpi=150)

        ax1 = fig.add_subplot(1, 2, 1)
        ax1.set_facecolor("#ffffff")
        cur, prev = data["cur"], data["prev"]
        labels = ["Income", "Expense", "Net"]
        if data["has_prev"]:
            p_vals = [prev["income"], prev["expense"], prev["net"]]
            c_vals = [cur["income"], cur["expense"], cur["net"]]
            x = [0, 1, 2]
            w = 0.34
            ax1.bar([i - w / 2 for i in x], p_vals, width=w, color="#94a3b8", label=str(prev["year"]))
            ax1.bar([i + w / 2 for i in x], c_vals, width=w, color="#1e3a5f", label=str(cur["year"]))
            ax1.set_xticks(x)
            ax1.set_xticklabels(labels, fontsize=7.6)
            ax1.axhline(0, color="#64748b", linewidth=0.7)
            ax1.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}"))
            ax1.legend(frameon=False, fontsize=7.2, loc="best")
            ax1.set_title(f"YoY Comparison ({prev['year']} vs {cur['year']})", fontsize=8.8, fontweight="bold", color="#0f172a", pad=4)
        else:
            c_vals = [cur["income"], cur["expense"], cur["net"]]
            colors = ["#16a34a", "#dc2626", "#1e3a5f" if cur["net"] >= 0 else "#dc2626"]
            ax1.bar(labels, c_vals, color=colors, width=0.5, alpha=0.88)
            ax1.axhline(0, color="#64748b", linewidth=0.7)
            ax1.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}"))
            ax1.set_title(f"{cur['year']} Cash Flow Snapshot", fontsize=8.8, fontweight="bold", color="#0f172a", pad=4)
        ax1.tick_params(axis="y", labelsize=7.2)
        ax1.grid(axis="y", linestyle="--", alpha=0.3, color="#cbd5e1")
        ax1.set_axisbelow(True)
        for sp in ("top", "right"):
            ax1.spines[sp].set_visible(False)

        ax2 = fig.add_subplot(1, 2, 2)
        alloc = {k: v for k, v in data["alloc"].items() if v > 0}
        if not alloc:
            ax2.text(0.5, 0.5, "No asset balances", ha="center", va="center", color="#94a3b8", fontsize=9)
            ax2.set_axis_off()
        else:
            palette = {
                "Cash": "#0ea5e9",
                "Investment": "#6366f1",
                "Fixed": "#f59e0b",
                "Receivable": "#10b981",
                "Other": "#94a3b8",
            }
            vals = list(alloc.values())
            keys = list(alloc.keys())
            cols = [palette.get(k, "#94a3b8") for k in keys]
            wedges, _, _ = ax2.pie(
                vals, colors=cols, autopct=lambda p: f"{p:.0f}%" if p >= 5 else "",
                startangle=90, wedgeprops={"width": 0.42, "edgecolor": "white"},
                pctdistance=0.79, textprops={"fontsize": 6.8, "color": "white", "fontweight": "bold"},
            )
            ax2.text(0, 0, f"{data['sym']}{data['gross_assets']:,.0f}", ha="center", va="center",
                     fontsize=6.8, fontweight="bold", color="#0f172a")
            ax2.legend(wedges, [f"{k} ({v/sum(vals)*100:.1f}%)" for k, v in alloc.items()],
                       loc="center left", bbox_to_anchor=(0.94, 0.5), frameon=False, fontsize=7.0)
        ax2.set_title("Asset Allocation", fontsize=8.8, fontweight="bold", color="#0f172a", pad=4)
        fig.subplots_adjust(left=0.09, right=0.81, top=0.85, bottom=0.14, wspace=0.28)
        return self._fig_to_asset(fig)

    def _chart_networth_trend(self, data):
        nw_series = data["nw_series"]
        if len(nw_series) < 2:
            return None
        dates = [str(r["date"])[5:10] if str(r["date"]).startswith(str(data["year"])) else str(r["date"])[:7] for r in nw_series]
        vals = [float(r.get("net_worth", float(r.get("assets", 0.0)) - float(r.get("liabilities", 0.0)))) for r in nw_series]

        fig = Figure(figsize=(8.0, 2.05), dpi=150)
        ax = fig.add_subplot(111)
        ax.set_facecolor("#ffffff")
        x = list(range(len(vals)))
        ax.plot(x, vals, color="#0f766e", linewidth=2.0)
        ax.fill_between(x, vals, min(vals), color="#14b8a6", alpha=0.12)
        ax.set_xticks(x)
        step = max(1, len(dates) // 10)
        ax.set_xticklabels([d if i % step == 0 or i == len(dates) - 1 else "" for i, d in enumerate(dates)], fontsize=7.2)
        ax.tick_params(axis="y", labelsize=7.2)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}"))
        ax.grid(axis="y", linestyle="--", alpha=0.35, color="#cbd5e1")
        ax.set_axisbelow(True)
        for sp in ("top", "right"):
            ax.spines[sp].set_visible(False)
        ax.set_title(f"Net Worth Trajectory ({data['base']})", fontsize=9.0, fontweight="bold", color="#0f172a", pad=4)
        fig.subplots_adjust(left=0.09, right=0.98, top=0.84, bottom=0.20)
        return self._fig_to_asset(fig)

    # ---- Aspect-preserving <img> tag (exact pixel width & height for crisp Qt + PDF) ----
    @staticmethod
    def _img_tag(asset, target_w=720):
        w_px = asset["w"]
        h_px = asset["h"]
        disp_w = int(target_w)
        disp_h = max(1, int(round(h_px * disp_w / max(1, w_px))))
        return (
            f'<img src="data:image/png;base64,{asset["b64"]}" '
            f'width="{disp_w}" height="{disp_h}" '
            f'style="display:block;margin:2px auto;border:1px solid #e2e8f0;" />'
        )

    # ---- HTML Report Builder (clean minimalist executive design, QTextBrowser & A4 PDF safe) ----
    def _build_html(self, data, charts=None, preview_w=720, for_pdf=False):
        if charts is None:
            charts = {
                "sankey": self._chart_sankey(data),
                "monthly": self._chart_monthly_cashflow(data),
                "cats": self._chart_categories(data),
                "yoy_alloc": self._chart_yoy_and_allocation(data),
                "nw": self._chart_networth_trend(data),
            }

        sym = html.escape(data["sym"])
        base = html.escape(data["base"])
        year = data["year"]
        cur = data["cur"]
        prev = data["prev"]
        has_prev = data["has_prev"]

        content_w = max(520, min(920, int(preview_w)))
        chart_w = content_w - 8

        def badge(c, p, inv=False):
            return self._fmt_yoy_badge(c, p, invert=inv) if has_prev else ""

        def kpi_cell(title, val, sub="", b_html="", accent="#1e3a5f"):
            return (
                f'<td width="25%" style="padding:3px;">'
                f'<table width="100%" cellspacing="0" cellpadding="0" '
                f'style="background-color:#ffffff;border:1px solid #e2e8f0;border-top:3px solid {accent};">'
                f'<tr><td style="padding:7px 9px;">'
                f'<div style="font-size:8.5px;color:#64748b;text-transform:uppercase;">{html.escape(title)}</div>'
                f'<div style="font-size:14px;font-weight:bold;color:#0f172a;margin:2px 0;">{html.escape(val)}</div>'
                f'<div style="font-size:9px;color:#64748b;">{b_html} {html.escape(sub)}</div>'
                f'</td></tr></table></td>'
            )

        kpi_table = (
            f'<table width="{content_w}" cellspacing="0" cellpadding="0" style="margin:5px 0 4px 0;"><tr>'
            + kpi_cell("Total Income", f"{data['sym']}{cur['income']:,.0f}", f"avg {data['sym']}{cur['avg_inc']:,.0f}/mo", badge(cur["income"], prev["income"]), "#16a34a")
            + kpi_cell("Total Expense", f"{data['sym']}{cur['expense']:,.0f}", f"avg {data['sym']}{cur['avg_exp']:,.0f}/mo", badge(cur["expense"], prev["expense"], inv=True), "#dc2626")
            + kpi_cell("Net Cash Flow", f"{data['sym']}{cur['net']:,.0f}", f"Savings {cur['savings_rate']:.1f}%", badge(cur["net"], prev["net"]), "#0f766e" if cur["net"] >= 0 else "#dc2626")
            + kpi_cell("Current Net Worth", f"{data['sym']}{data['current_nw']:,.0f}", f"Debt {data['sym']}{data['total_liabilities']:,.0f}", "", "#1e3a5f")
            + '</tr></table>'
        )

        # Insights + Action Plan
        ins_li = "".join(f'<li style="margin:2px 0;">{html.escape(i)}</li>' for i in data["insights"]) or '<li>Add more transactions to unlock automated insights.</li>'
        act_colors = {
            "High": ("#fee2e2", "#991b1b"),
            "Medium": ("#fef3c7", "#92400e"),
            "Low": ("#e0f2fe", "#075985"),
            "Strength": ("#dcfce7", "#166534"),
        }
        act_rows = []
        for prio, title, desc in data["actions"]:
            bg, fg = act_colors.get(prio, ("#f1f5f9", "#334155"))
            act_rows.append(
                f'<tr><td width="52" style="padding:3px 4px;vertical-align:top;">'
                f'<span style="background-color:{bg};color:{fg};font-size:8.5px;font-weight:bold;padding:1px 4px;">{html.escape(prio)}</span></td>'
                f'<td style="padding:3px 4px;font-size:9.5px;color:#1e293b;"><b>{html.escape(title)}:</b> {html.escape(desc)}</td></tr>'
            )
        insights_actions_html = (
            f'<table width="{content_w}" cellspacing="0" cellpadding="0" style="margin:3px 0 6px 0;"><tr>'
            f'<td width="44%" style="vertical-align:top;padding:0 3px 0 0;">'
            f'<table width="100%" cellspacing="0" cellpadding="0" style="background-color:#ffffff;border:1px solid #e2e8f0;border-left:3px solid #0284c7;">'
            f'<tr><td style="padding:7px 9px;font-size:9.5px;color:#1e293b;">'
            f'<div style="font-size:10px;font-weight:bold;color:#0369a1;margin-bottom:3px;">Executive Insights</div>'
            f'<ul style="margin:0 0 0 14px;padding:0;">{ins_li}</ul></td></tr></table></td>'
            f'<td width="56%" style="vertical-align:top;padding:0 0 0 3px;">'
            f'<table width="100%" cellspacing="0" cellpadding="0" style="background-color:#ffffff;border:1px solid #e2e8f0;border-left:3px solid #0f766e;">'
            f'<tr><td style="padding:6px 8px;">'
            f'<div style="font-size:10px;font-weight:bold;color:#0f766e;margin-bottom:2px;">Action Plan &amp; Improvements</div>'
            f'<table width="100%" cellspacing="0" cellpadding="0">{"".join(act_rows)}</table></td></tr></table></td>'
            '</tr></table>'
        )

        def sec_title(txt):
            return (
                f'<table width="{content_w}" cellspacing="0" cellpadding="0" style="margin:8px 0 3px 0;">'
                f'<tr><td style="font-size:11px;font-weight:bold;color:#0f172a;'
                f'border-bottom:1.5px solid #1e3a5f;padding-bottom:2px;">{txt}</td></tr></table>'
            )

        # Charts
        sec_idx = 1
        sankey_html = sec_title(f"{sec_idx}. Cash Flow Sankey") + self._img_tag(charts["sankey"], chart_w)
        sec_idx += 1
        monthly_html = sec_title(f"{sec_idx}. Cash Flow Trend &amp; Asset Allocation") + self._img_tag(charts["monthly"], chart_w)
        yoy_alloc_html = self._img_tag(charts["yoy_alloc"], chart_w)
        sec_idx += 1

        nw_chart_html = ""
        if charts.get("nw"):
            extra_nw = ""
            if data["nw_return_pct"] is not None:
                extra_nw = (
                    f' &nbsp;<span style="font-size:9px;color:#64748b;font-weight:normal;">'
                    f'(Snapshot Return: {data["nw_return_pct"]:+.1f}% | Max Drawdown: {data["nw_max_dd_pct"]:.1f}%)</span>'
                )
            nw_chart_html = sec_title(f"{sec_idx}. Net Worth Trajectory{extra_nw}") + self._img_tag(charts["nw"], chart_w)
            sec_idx += 1

        # Multi-dimensional ratios + Debt Stress Test
        def r_status(ok, warn=False):
            if ok:
                return '<span style="color:#15803d;font-weight:bold;">Healthy</span>'
            if warn:
                return '<span style="color:#b45309;font-weight:bold;">Watch</span>'
            return '<span style="color:#b91c1c;font-weight:bold;">Action</span>'

        ratio_rows = [
            ("Savings Rate", f"{cur['savings_rate']:.1f}%", "≥ 20%", r_status(cur["savings_rate"] >= 20, cur["savings_rate"] >= 10)),
            ("Expense-to-Income", f"{cur['expense_ratio']:.1f}%", "≤ 80%", r_status(cur["expense_ratio"] <= 80, cur["expense_ratio"] <= 95)),
            ("Emergency Runway", f"{data['runway_months']:.1f} mo", "3–6 mo", r_status(data["runway_months"] >= 6, data["runway_months"] >= 3)),
            ("Cash / Invest Share", f"{data['cash_share']:.1f}% / {data['invest_share']:.1f}%", "Asset mix", r_status(data["invest_share"] >= 15 and 10 <= data["cash_share"] <= 55, True)),
            ("Debt-to-Asset", f"{data['debt_to_asset']:.1f}%", "≤ 40%", r_status(data["debt_to_asset"] <= 35, data["debt_to_asset"] <= 50)),
            ("Debt-to-Income (DTI)", f"{data['dti']:.1f}%", "≤ 100%", r_status(data["dti"] <= 50, data["dti"] <= 100)),
            ("Est. DSR (Monthly)", f"{data['dsr']:.1f}%", "≤ 35%", r_status(data["dsr"] <= 28, data["dsr"] <= 35)),
            ("Weighted Debt APR", f"{data['weighted_avg_rate']:.2f}%", "Lower better", r_status(data["weighted_avg_rate"] <= 4.0, data["weighted_avg_rate"] <= 6.5)),
            ("Inc / Exp Volatility (CV)", f"{cur['inc_cv']:.1f}% / {cur['exp_cv']:.1f}%", "Lower stabler", r_status(cur["exp_cv"] <= 30, cur["exp_cv"] <= 45)),
            ("Top-3 Exp / Top-1 Inc", f"{cur['top3_exp_share']:.1f}% / {cur['top1_inc_share']:.1f}%", "Concentration", r_status(cur["top3_exp_share"] <= 65, True)),
        ]
        ratio_trs = "".join(
            f'<tr style="background-color:{"#f8fafc" if i % 2 else "#ffffff"};">'
            f'<td style="padding:3px 5px;border-bottom:1px solid #f1f5f9;">{html.escape(m)}</td>'
            f'<td align="right" style="padding:3px 5px;font-weight:bold;border-bottom:1px solid #f1f5f9;">{html.escape(v)}</td>'
            f'<td style="padding:3px 5px;color:#64748b;border-bottom:1px solid #f1f5f9;">{html.escape(b)}</td>'
            f'<td align="center" style="padding:3px 5px;border-bottom:1px solid #f1f5f9;">{s}</td></tr>'
            for i, (m, v, b, s) in enumerate(ratio_rows)
        )
        ratios_table = (
            '<table width="100%" cellspacing="0" cellpadding="0" style="font-size:9px;border:1px solid #e2e8f0;border-collapse:collapse;">'
            '<tr style="background-color:#1e3a5f;color:#ffffff;">'
            '<th align="left" style="padding:4px 5px;">Ratio</th><th align="right" style="padding:4px 5px;">Value</th>'
            '<th align="left" style="padding:4px 5px;">Target</th><th align="center" style="padding:4px 5px;">Status</th></tr>'
            f'{ratio_trs}</table>'
        )

        if data["debt_owe"] > 0:
            mat_trs = "".join(
                f'<tr><td style="padding:3px 5px;border-bottom:1px solid #f1f5f9;">{html.escape(k)}</td>'
                f'<td align="right" style="padding:3px 5px;border-bottom:1px solid #f1f5f9;">{sym}{v:,.0f}</td></tr>'
                for k, v in data["maturity_buckets"].items() if v > 0
            )
            debt_panel = (
                '<table width="100%" cellspacing="0" cellpadding="0" style="font-size:9px;border:1px solid #e2e8f0;border-collapse:collapse;">'
                '<tr style="background-color:#334155;color:#ffffff;"><th align="left" style="padding:4px 5px;">Debt Maturity &amp; Stress Test</th><th align="right" style="padding:4px 5px;">Amount / Impact</th></tr>'
                f'{mat_trs}'
                f'<tr><td style="padding:3px 5px;border-bottom:1px solid #f1f5f9;">Est. Annual Interest (Base)</td><td align="right" style="padding:3px 5px;border-bottom:1px solid #f1f5f9;">{sym}{data["annual_interest"]:,.0f} ({sym}{data["annual_interest"]/12:,.0f}/mo)</td></tr>'
                f'<tr style="background-color:#fffbeb;"><td style="padding:3px 5px;border-bottom:1px solid #f1f5f9;">Rate Shock +1.0%</td><td align="right" style="padding:3px 5px;border-bottom:1px solid #f1f5f9;">+{sym}{data["stress_1_ann"]:,.0f}/yr (+{sym}{data["stress_1_mo"]:,.0f}/mo)</td></tr>'
                f'<tr style="background-color:#fef2f2;"><td style="padding:3px 5px;">Rate Shock +2.0%</td><td align="right" style="padding:3px 5px;">+{sym}{data["stress_2_ann"]:,.0f}/yr (+{sym}{data["stress_2_mo"]:,.0f}/mo)</td></tr>'
                '</table>'
            )
        else:
            debt_panel = (
                '<table width="100%" cellspacing="0" cellpadding="0" style="font-size:9.2px;border:1px solid #e2e8f0;border-collapse:collapse;">'
                '<tr style="background-color:#0f766e;color:#ffffff;"><th align="left" style="padding:4px 6px;">Debt Maturity &amp; Stress Test</th></tr>'
                '<tr><td style="padding:10px 8px;background-color:#f0fdfa;color:#115e59;">'
                '<b>No active owed debts recorded.</b><br/>'
                f'Gross Assets: {sym}{data["gross_assets"]:,.0f}<br/>'
                f'Receivables: {sym}{data["debt_recv"]:,.0f}<br/>'
                f'Credit/Negative Accounts: {sym}{data["acct_debt"]:,.0f}'
                '</td></tr></table>'
            )

        metrics_grid = (
            sec_title(f"{sec_idx}. Multi-Dimensional Financial Ratios &amp; Debt Stress Test")
            + f'<table width="{content_w}" cellspacing="0" cellpadding="0"><tr>'
            + f'<td width="58%" style="vertical-align:top;padding:0 3px 0 0;">{ratios_table}</td>'
            + f'<td width="42%" style="vertical-align:top;padding:0 0 0 3px;">{debt_panel}</td>'
            + '</tr></table>'
        )
        sec_idx += 1

        # Monthly table
        m_trs = []
        for m in range(1, 13):
            mi = cur["monthly"][m]["income"]
            me = cur["monthly"][m]["expense"]
            mn = mi - me
            bg = "#f8fafc" if m % 2 == 0 else "#ffffff"
            if has_prev:
                pn = prev["monthly"][m]["income"] - prev["monthly"][m]["expense"]
                yoy_td = f'<td align="right" style="padding:2px 5px;border-bottom:1px solid #f1f5f9;">{self._fmt_yoy_cell(mn, pn, data["sym"])}</td>'
            else:
                yoy_td = '<td align="right" style="padding:2px 5px;border-bottom:1px solid #f1f5f9;color:#94a3b8;">—</td>'
            sr = f"{mn/mi*100:.0f}%" if mi > 0 else "—"
            m_trs.append(
                f'<tr style="background-color:{bg};">'
                f'<td style="padding:2px 5px;font-weight:bold;border-bottom:1px solid #f1f5f9;">{MONTHS[m-1]}</td>'
                f'<td align="right" style="padding:2px 5px;color:#15803d;border-bottom:1px solid #f1f5f9;">{sym}{mi:,.0f}</td>'
                f'<td align="right" style="padding:2px 5px;color:#b91c1c;border-bottom:1px solid #f1f5f9;">{sym}{me:,.0f}</td>'
                f'<td align="right" style="padding:2px 5px;font-weight:bold;border-bottom:1px solid #f1f5f9;">{sym}{mn:,.0f}</td>'
                f'<td align="right" style="padding:2px 5px;border-bottom:1px solid #f1f5f9;">{sr}</td>{yoy_td}</tr>'
            )
        monthly_table = (
            sec_title(f"{sec_idx}. Monthly Performance")
            + f'<table width="{content_w}" cellspacing="0" cellpadding="0" style="font-size:9px;border:1px solid #e2e8f0;border-collapse:collapse;">'
            + '<tr style="background-color:#1e3a5f;color:#ffffff;"><th align="left" style="padding:3px 5px;">Mo</th>'
            + '<th align="right" style="padding:3px 5px;">Income</th><th align="right" style="padding:3px 5px;">Expense</th>'
            + '<th align="right" style="padding:3px 5px;">Net</th><th align="right" style="padding:3px 5px;">Save%</th>'
            + '<th align="right" style="padding:3px 5px;">Net YoY</th></tr>'
            + "".join(m_trs) + '</table>'
        )
        sec_idx += 1

        # Category Breakdown chart + side-by-side tables
        def cat_table_compact(title, cmap, pmap, total, invert=False):
            names = sorted(set(cmap.keys()) | (set(pmap.keys()) if pmap else set()), key=lambda k: cmap.get(k, 0.0), reverse=True)[:12]
            if not names:
                return f'<div style="font-size:9px;color:#94a3b8;padding:4px;">No {title.lower()} data.</div>'
            trs = []
            for i, nm in enumerate(names):
                cv = cmap.get(nm, 0.0)
                sh = (cv / total * 100.0) if total > 0 else 0.0
                bg = "#f8fafc" if i % 2 else "#ffffff"
                yoy_s = self._fmt_yoy_cell(cv, pmap.get(nm, 0.0), data["sym"], invert=invert) if pmap is not None else "—"
                trs.append(
                    f'<tr style="background-color:{bg};">'
                    f'<td style="padding:2px 5px;border-bottom:1px solid #f1f5f9;">{html.escape(nm)}</td>'
                    f'<td align="right" style="padding:2px 5px;border-bottom:1px solid #f1f5f9;">{sym}{cv:,.0f}</td>'
                    f'<td align="right" style="padding:2px 5px;border-bottom:1px solid #f1f5f9;">{sh:.1f}%</td>'
                    f'<td align="right" style="padding:2px 5px;border-bottom:1px solid #f1f5f9;">{yoy_s}</td></tr>'
                )
            return (
                '<table width="100%" cellspacing="0" cellpadding="0" style="font-size:8.8px;border:1px solid #e2e8f0;border-collapse:collapse;">'
                f'<tr style="background-color:#334155;color:#ffffff;"><th align="left" style="padding:3px 5px;">{html.escape(title)}</th>'
                '<th align="right" style="padding:3px 5px;">Amount</th><th align="right" style="padding:3px 5px;">%</th>'
                '<th align="right" style="padding:3px 5px;">YoY</th></tr>'
                + "".join(trs) + '</table>'
            )

        cats_section = (
            sec_title(f"{sec_idx}. Category Breakdown")
            + self._img_tag(charts["cats"], chart_w)
            + f'<table width="{content_w}" cellspacing="0" cellpadding="0" style="margin-top:4px;"><tr>'
            + f'<td width="50%" style="vertical-align:top;padding:0 3px 0 0;">{cat_table_compact("Income Category", cur["inc_by_cat"], prev["inc_by_cat"] if has_prev else None, cur["income"], invert=False)}</td>'
            + f'<td width="50%" style="vertical-align:top;padding:0 0 0 3px;">{cat_table_compact("Expense Category", cur["exp_by_cat"], prev["exp_by_cat"] if has_prev else None, cur["expense"], invert=True)}</td>'
            + '</tr></table>'
        )
        sec_idx += 1

        # FX Disclosure
        if data["fx_rows"]:
            fx_trs_list = []
            for r in data["fx_rows"]:
                rate_str = f"{r['rate']:.4f}" if r["rate"] is not None else "—"
                fx_trs_list.append(
                    f'<tr><td style="padding:2px 5px;border-bottom:1px solid #f1f5f9;">{html.escape(r["currency"])}</td>'
                    f'<td align="right" style="padding:2px 5px;border-bottom:1px solid #f1f5f9;">{rate_str}</td>'
                    f'<td align="right" style="padding:2px 5px;border-bottom:1px solid #f1f5f9;">{r["tx_vol_raw"]:,.2f} {html.escape(r["currency"])}</td>'
                    f'<td align="right" style="padding:2px 5px;border-bottom:1px solid #f1f5f9;">{sym}{r["asset_base"]:,.0f} ({r["asset_pct"]:.1f}%)</td></tr>'
                )
            fx_html = (
                sec_title(f"{sec_idx}. Currency &amp; FX Exposure Disclosure")
                + f'<table width="{content_w}" cellspacing="0" cellpadding="0" style="font-size:8.8px;border:1px solid #e2e8f0;border-collapse:collapse;">'
                + f'<tr style="background-color:#475569;color:#ffffff;"><th align="left" style="padding:3px 5px;">Currency</th><th align="right" style="padding:3px 5px;">Rate to {base}</th>'
                + '<th align="right" style="padding:3px 5px;">Tx Volume (orig)</th><th align="right" style="padding:3px 5px;">Asset Exposure</th></tr>'
                + "".join(fx_trs_list) + '</table>'
                + f'<div style="font-size:8px;color:#64748b;margin-top:2px;">Rates updated: {html.escape(str(data["fx_time"]))}. Historical transactions converted at cached current FX rates.</div>'
            )
        else:
            fx_html = f'<div style="font-size:8.5px;color:#64748b;margin-top:6px;">All tracked accounts and {year} transactions are denominated in {base}.</div>'

        yoy_note = f"YoY vs {year - 1}" if has_prev else "No prior-year data"
        pad_px = "0" if for_pdf else "6px"
        bg_col = "#ffffff" if for_pdf else "#f8fafc"

        return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8" />
<title>Annual Financial Report {year}</title>
<style>
  body {{ font-family: "Segoe UI", "Microsoft YaHei", "PingFang TC", sans-serif; color: #1e293b; background-color: {bg_col}; margin: 0; padding: {pad_px}; font-size: 9.5px; }}
</style>
</head>
<body>
<table width="{content_w}" cellspacing="0" cellpadding="0" align="center"><tr><td>
  <table width="{content_w}" cellspacing="0" cellpadding="0" style="background-color:#ffffff;border:1px solid #e2e8f0;border-left:5px solid #1e3a5f;margin-bottom:2px;">
    <tr>
      <td style="padding:8px 12px;">
        <div style="font-size:16px;font-weight:bold;color:#0f172a;">{year} Annual Financial Report</div>
        <div style="font-size:9px;color:#64748b;margin-top:1px;">{yoy_note} &nbsp;|&nbsp; Base: {base} &nbsp;|&nbsp; {cur['count']} Transactions ({cur['active_months']} Active Mo) &nbsp;|&nbsp; Generated {data['generated_at']}</div>
      </td>
    </tr>
  </table>
  {kpi_table}
  {insights_actions_html}
  {sankey_html}
  {monthly_html}
  {yoy_alloc_html}
  {nw_chart_html}
  {metrics_grid}
  {monthly_table}
  {cats_section}
  {fx_html}
  <div style="text-align:center;font-size:8px;color:#94a3b8;margin-top:8px;padding-top:4px;border-top:1px solid #e2e8f0;">
    Personal Finance Manager — Local Encrypted In-Memory Database
  </div>
</td></tr></table>
</body>
</html>"""

    def refresh(self):
        self._sync_year_combo()
        year = self.year_combo.currentData()
        if year is None:
            year = datetime.now().year
        data = self._compute_report_data(int(year))
        charts = {
            "sankey": self._chart_sankey(data),
            "monthly": self._chart_monthly_cashflow(data),
            "cats": self._chart_categories(data),
            "yoy_alloc": self._chart_yoy_and_allocation(data),
            "nw": self._chart_networth_trend(data),
        }
        vp_w = self.preview.viewport().width() - 28 if hasattr(self.preview, "viewport") else 740
        if vp_w < 520:
            vp_w = 740
        self._last_data = data
        self._last_charts = charts
        self._last_vp_w = vp_w
        self._last_html_preview = self._build_html(data, charts=charts, preview_w=vp_w, for_pdf=False)
        self.preview.setHtml(self._last_html_preview)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._last_data is not None and self._last_charts:
            vp_w = self.preview.viewport().width() - 28
            if vp_w >= 520 and abs(vp_w - self._last_vp_w) > 50:
                self._last_vp_w = vp_w
                self._last_html_preview = self._build_html(self._last_data, charts=self._last_charts, preview_w=vp_w, for_pdf=False)
                self.preview.setHtml(self._last_html_preview)

    def export_pdf(self):
        if self._last_data is None:
            self.refresh()
        year = self._last_data["year"]
        path, _ = QFileDialog.getSaveFileName(
            self, "Export PDF Financial Report",
            f"financial_report_{year}.pdf",
            "PDF Files (*.pdf);;All Files (*)",
        )
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        try:
            from PySide6.QtCore import QMarginsF, QSizeF
            from PySide6.QtGui import QPageLayout, QPageSize, QTextDocument
            from PySide6.QtPrintSupport import QPrinter

            # ScreenResolution (96 DPI) matches HTML/CSS px 1:1 with QTextDocument!
            printer = QPrinter(QPrinter.PrinterMode.ScreenResolution)
            printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
            printer.setOutputFileName(path)
            printer.setPageLayout(
                QPageLayout(
                    QPageSize(QPageSize.PageSizeId.A4),
                    QPageLayout.Orientation.Portrait,
                    QMarginsF(8, 8, 8, 8),
                    QPageLayout.Unit.Millimeter,
                )
            )
            page_rect = printer.pageRect(QPrinter.Unit.DevicePixel)
            pdf_w = max(560, int(page_rect.width()) - 6)
            doc = QTextDocument()
            doc.setDocumentMargin(0)
            doc.setPageSize(QSizeF(page_rect.width(), page_rect.height()))
            pdf_html = self._build_html(
                self._last_data,
                charts=self._last_charts,
                preview_w=pdf_w,
                for_pdf=True,
            )
            doc.setHtml(pdf_html)
            doc.print_(printer)
            QMessageBox.information(self, "Exported", f"PDF report saved to:\n{path}")
        except Exception as e:
            QMessageBox.warning(self, "Export Failed", str(e))