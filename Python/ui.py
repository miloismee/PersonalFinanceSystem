"""Shared UI utilities: styles, fonts, Matplotlib canvas, hover tooltips, and table helpers."""

import re

from PySide6.QtCore import QEvent, QObject, QPoint, QSettings, Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractScrollArea, QAbstractSpinBox, QApplication, QComboBox, QDialog,
    QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton,
    QScrollArea, QScrollBar, QVBoxLayout, QWidget,
)

import matplotlib
matplotlib.use('QtAgg')
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas

matplotlib.rcParams['font.sans-serif'] = ['Microsoft JhengHei', 'Microsoft YaHei', 'Segoe UI', 'DejaVu Sans']
matplotlib.rcParams['font.family'] = 'sans-serif'
matplotlib.rcParams['axes.unicode_minus'] = False


# ==========================================================================
# Fonts, Styles & Domain Formatting Helpers
# ==========================================================================

CJK_FONT = QFont(["Segoe UI", "Microsoft JhengHei", "Microsoft YaHei"], 10)

CARD_STYLE = "QFrame { background-color: white; border-radius: 8px; border: none; }"

DIALOG_STYLE = """
    QDialog {
        background-color: #f5f6fa;
    }
    QLabel {
        color: #2c3e50;
    }
    QLineEdit, QComboBox, QDoubleSpinBox, QTextEdit, QDateEdit {
        background-color: white;
        color: #2c3e50;
        border: 1px solid #ddd;
        border-radius: 5px;
        padding: 8px;
        font-size: 13px;
    }
    QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus, QTextEdit:focus, QDateEdit:focus {
        border: 1px solid #3498db;
    }
    QComboBox QAbstractItemView {
        background-color: white;
        color: #2c3e50;
        selection-background-color: #3498db;
        selection-color: white;
    }
    QPushButton {
        background-color: #3498db;
        color: white;
        border: none;
        padding: 8px 16px;
        border-radius: 5px;
        font-size: 13px;
    }
    QPushButton:hover {
        background-color: #2980b9;
    }
    QFormLayout QLabel {
        color: #2c3e50;
        font-size: 13px;
    }
"""

_CURRENCY_SYMBOLS = {
    "CNY": "\u00A5",
    "HKD": "HK$",
    "USD": "$",
    "EUR": "\u20AC",
    "GBP": "\u00A3",
    "JPY": "\u00A5",
    "TWD": "NT$",
    "KRW": "\u20A9",
    "SGD": "S$",
    "AUD": "A$",
    "CAD": "C$",
}

_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\uFE0F]"
)


def set_cjk_font(widget):
    widget.setFont(CJK_FONT)


def currency_symbol(currency: str) -> str:
    return _CURRENCY_SYMBOLS.get(currency, f"{currency} ")


def strip_emoji(text: str) -> str:
    return _EMOJI_RE.sub("", text).strip()


def compute_net_totals(db, converter):
    """Return (assets, liabilities) converted to base currency."""
    base = db.get_base_currency()
    assets = sum(
        converter.convert(a.balance, a.currency, base)
        for a in db.get_accounts()
    )
    liabilities = 0.0
    for d in db.get_debts():
        if getattr(d, "completed", False):
            continue
        amount = converter.convert(d.total_amount - d.paid_amount, d.currency, base)
        if getattr(d, "debtor", "me") == "other":
            assets += amount
        else:
            liabilities += amount
    return assets, liabilities


# ==========================================================================
# Matplotlib Canvas & Hover Tooltips
# ==========================================================================

class MplCanvas(FigureCanvas):
    def resizeEvent(self, event):
        w = event.size().width()
        h = event.size().height()
        if w > 0 and h > 0 and self.figure is not None:
            self.figure.set_size_inches(w / self.figure.dpi, h / self.figure.dpi, forward=False)
        super().resizeEvent(event)

    def wheelEvent(self, event):
        # Do not let Matplotlib swallow wheel events; bubble up to the page QScrollArea.
        event.ignore()


class WheelScrollPassthrough(QObject):
    """Ensure mouse wheel scrolling over charts, non-scrolling tables, or combos scrolls the page."""

    @staticmethod
    def _find_outer_scroll(widget):
        cur = widget.parentWidget() if isinstance(widget, QWidget) else None
        while cur is not None:
            if isinstance(cur, QDialog):
                return None
            if isinstance(cur, QScrollArea):
                vbar = cur.verticalScrollBar()
                if vbar is not None and vbar.maximum() > vbar.minimum():
                    return cur
            cur = cur.parentWidget()
        return None

    @staticmethod
    def _find_inner_scroll_area(widget):
        cur = widget
        while cur is not None:
            if isinstance(cur, (QScrollArea, QDialog)):
                return None
            if isinstance(cur, QAbstractScrollArea):
                return cur
            cur = cur.parentWidget()
        return None

    def eventFilter(self, obj, event):
        if event.type() != QEvent.Type.Wheel or not isinstance(obj, QWidget):
            return False
        if isinstance(obj, QScrollBar):
            return False
        if obj.windowFlags() & Qt.WindowType.Popup:
            return False

        dy = event.angleDelta().y() or event.pixelDelta().y()
        if dy == 0:
            return False

        outer = self._find_outer_scroll(obj)
        if outer is None:
            return False

        # Forward wheel events over Matplotlib canvases or combos/spinboxes directly to the page scroll bar
        if isinstance(obj, (MplCanvas, QComboBox, QAbstractSpinBox)):
            QApplication.sendEvent(outer.verticalScrollBar(), event)
            return True

        inner = self._find_inner_scroll_area(obj)
        if inner is not None:
            vbar = inner.verticalScrollBar()
            cannot_scroll = (
                inner.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
                or vbar is None
                or vbar.maximum() <= vbar.minimum()
                or (dy > 0 and vbar.value() <= vbar.minimum())
                or (dy < 0 and vbar.value() >= vbar.maximum())
            )
            if cannot_scroll:
                QApplication.sendEvent(outer.verticalScrollBar(), event)
                return True

        return False


class _FloatingTooltip(QFrame):
    """Single, always-in-app, mouse-transparent floating value label."""

    def __init__(self):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setStyleSheet(
            "_FloatingTooltip { background-color: white; border: 1px solid #888888; "
            "border-radius: 5px; }"
        )
        self._label = QLabel(self)
        self._label.setStyleSheet(
            "QLabel { background: transparent; color: #222222; padding: 4px 8px; "
            "font-size: 11px; font-weight: bold; }"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.addWidget(self._label)
        self.hide()

    def show_at(self, text, global_pos):
        self._label.setText(text)
        self.adjustSize()
        self.show()
        self.raise_()
        self.move(global_pos.x() + 14, global_pos.y() + 14)

    def hide_tip(self):
        if self.isVisible():
            self.hide()


_TOP_LEVEL_TIP = None


def _get_global_tip():
    global _TOP_LEVEL_TIP
    if _TOP_LEVEL_TIP is None:
        _TOP_LEVEL_TIP = _FloatingTooltip()
    return _TOP_LEVEL_TIP


class _HoverBinder:
    """Tracks one motion handler per canvas, sharing the single tooltip."""

    def __init__(self, canvas):
        self.canvas = canvas
        self._cid = None
        self._leave_cid = None
        self._on_leave_cb = None

    def _handle_leave(self, event=None):
        _get_global_tip().hide_tip()
        if self._on_leave_cb is not None:
            self._on_leave_cb()

    def rebind(self, handler, on_leave=None):
        if self._cid is not None:
            try:
                self.canvas.mpl_disconnect(self._cid)
            except Exception:
                pass
            self._cid = None
        if self._leave_cid is not None:
            try:
                self.canvas.mpl_disconnect(self._leave_cid)
            except Exception:
                pass
            self._leave_cid = None
        self._on_leave_cb = on_leave
        self._cid = self.canvas.mpl_connect("motion_notify_event", handler)
        self._leave_cid = self.canvas.mpl_connect("figure_leave_event", self._handle_leave)


_BINDERS = {}


def _get_binder(canvas):
    binder = _BINDERS.get(id(canvas))
    if binder is None:
        binder = _HoverBinder(canvas)
        _BINDERS[id(canvas)] = binder
        try:
            canvas.destroyed.connect(lambda *_: _BINDERS.pop(id(canvas), None))
        except Exception:
            pass
    return binder


def _canvas_global_pos(canvas, event):
    x = getattr(event, "x", None)
    y = getattr(event, "y", None)
    if x is None or y is None:
        return None
    qx = int(x)
    qy = max(0, int(canvas.height()) - int(y))
    return canvas.mapToGlobal(QPoint(qx, qy))


def enable_pie_hover(fig, ax, wedges, names, values, total, symbol=""):
    """Attach hover tooltip to pie-chart wedges."""
    canvas = fig.canvas
    binder = _get_binder(canvas)

    def _motion(event):
        tip = _get_global_tip()
        if event.inaxes != ax:
            tip.hide_tip()
            return
        for i, w in enumerate(wedges):
            contains, _ = w.contains(event)
            if contains:
                pct = (values[i] / total * 100) if total else 0
                label = (
                    f"{names[i]}\n"
                    f"{symbol}{values[i]:,.2f}\n"
                    f"{pct:.1f}%"
                )
                pos = _canvas_global_pos(canvas, event)
                if pos is not None:
                    tip.show_at(label, pos)
                return
        tip.hide_tip()

    binder.rebind(_motion)


def enable_line_hover(canvas, fig, ax, labels, series, symbol=""):
    """Attach hover tooltip to line / bar charts."""
    binder = _get_binder(canvas)

    vline = ax.axvline(
        x=0, color="#888888", linewidth=0.8,
        linestyle="--", visible=False, zorder=99
    )
    n = len(labels)
    last_idx = {"v": None}

    def _motion(event):
        tip = _get_global_tip()
        if event.inaxes != ax:
            tip.hide_tip()
            if vline.get_visible():
                vline.set_visible(False)
                last_idx["v"] = None
                fig.canvas.draw_idle()
            return
        xdata = event.xdata
        if xdata is None:
            return
        idx = max(0, min(n - 1, round(xdata)))
        lines = []
        for s in series:
            v = s["values"][idx] if idx < len(s["values"]) else None
            if v is not None:
                lines.append(f'{s["label"]}: {symbol}{v:,.2f}')
        if not lines:
            tip.hide_tip()
            if vline.get_visible():
                vline.set_visible(False)
                last_idx["v"] = None
                fig.canvas.draw_idle()
            return
        period = labels[idx] if idx < len(labels) else ""
        text = period + "\n" + "\n".join(lines)
        pos = _canvas_global_pos(canvas, event)
        if pos is not None:
            tip.show_at(text, pos)
        if last_idx["v"] != idx or not vline.get_visible():
            last_idx["v"] = idx
            vline.set_xdata([idx, idx])
            vline.set_visible(True)
            fig.canvas.draw_idle()

    def _on_leave():
        if vline.get_visible():
            vline.set_visible(False)
            last_idx["v"] = None
            fig.canvas.draw_idle()

    binder.rebind(_motion, on_leave=_on_leave)


def enable_sankey_hover(canvas, fig, ax, regions):
    """Attach hover tooltip to Sankey nodes and flow ribbons.

    `regions` is a list of `(artist, tooltip_text)` tuples checked in order.
    """
    binder = _get_binder(canvas)

    def _motion(event):
        tip = _get_global_tip()
        if event.inaxes != ax:
            tip.hide_tip()
            return
        for artist, text in regions:
            contains, _ = artist.contains(event)
            if contains:
                pos = _canvas_global_pos(canvas, event)
                if pos is not None:
                    tip.show_at(text, pos)
                return
        tip.hide_tip()

    binder.rebind(_motion)


# ==========================================================================
# Table Column Width Memory, Sorting & Filtering
# ==========================================================================

def enable_column_memory(table, key, stretch_column=None, default_widths=None):
    """Enable manual column resizing and persist widths across sessions."""
    header = table.horizontalHeader()
    n = table.columnCount()
    for i in range(n):
        header.setSectionResizeMode(i, QHeaderView.ResizeMode.Interactive)
    header.setStretchLastSection(True)

    settings = QSettings("FinanceManager", "ColumnWidths")
    raw = settings.value(key)
    restored = False
    if raw:
        try:
            widths = [int(x) for x in raw.split(",") if x.strip()] if isinstance(raw, str) else [int(x) for x in raw]
            for i, w in enumerate(widths):
                if 0 <= i < n and i != n - 1 and w > 0:
                    header.resizeSection(i, w)
            restored = any(widths)
        except Exception:
            restored = False
    if not restored and default_widths:
        for i, w in enumerate(default_widths):
            if 0 <= i < n and i != n - 1 and w > 0:
                header.resizeSection(i, w)

    header.sectionResized.connect(lambda i, o, nw: _save_columns(table, key))


def _save_columns(table, key):
    settings = QSettings("FinanceManager", "ColumnWidths")
    widths = [table.horizontalHeader().sectionSize(i) for i in range(table.columnCount())]
    settings.setValue(key, widths)


def enable_sort_filter(table, key, action_col=None, layout=None, enable_filter=True,
                       sortable=True, on_sort_change=None):
    """Enable column sorting (header click) and column width/sort persistence."""
    enable_column_memory(table, key)
    header = table.horizontalHeader()
    n = table.columnCount()
    if action_col is None:
        action_col = -1
    settings = QSettings("FinanceManager", "ColumnWidths")
    data_driven = on_sort_change is not None

    base_labels = [
        table.horizontalHeaderItem(c).text() if table.horizontalHeaderItem(c) else ""
        for c in range(n)
    ]

    def set_sort_indicator(col, order):
        if col is None or col < 0 or col >= n:
            return
        symbol = " ↑" if order == Qt.SortOrder.AscendingOrder else " ↓"
        for c in range(n):
            item = table.horizontalHeaderItem(c)
            if item is None:
                continue
            base = base_labels[c] if c < len(base_labels) else ""
            item.setText(base + symbol if c == col else base)

    table.setSortingEnabled((not data_driven) and sortable)

    edits = []
    container = None

    if enable_filter:
        container = QWidget()
        cv = QVBoxLayout(container)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(2)

        toggle = QPushButton("\u26B2 Filter")
        toggle.setCheckable(True)
        toggle.setStyleSheet(
            "QPushButton { background: #ecf0f1; border: none; padding: 3px 8px; "
            "border-radius: 3px; font-size: 11px; }"
            "QPushButton:checked { background: #3498db; color: white; }"
        )
        cv.addWidget(toggle)

        edits_row = QWidget()
        eh = QHBoxLayout(edits_row)
        eh.setContentsMargins(0, 0, 0, 0)
        eh.setSpacing(2)
        for c in range(n):
            le = QLineEdit()
            if c == action_col:
                le.setEnabled(False)
                le.setPlaceholderText("-")
            else:
                le.setPlaceholderText("filter")
                le.setStyleSheet("QLineEdit { font-size: 11px; padding: 2px 4px; }")
            eh.addWidget(le)
            edits.append(le)
        edits_row.setVisible(False)
        cv.addWidget(edits_row)
        toggle.toggled.connect(lambda on: edits_row.setVisible(on))

        raw = settings.value(key + "_filter")
        if raw:
            try:
                texts = raw.split("@@") if isinstance(raw, str) else [str(x) for x in raw]
                for i, t in enumerate(texts):
                    if 0 <= i < n:
                        edits[i].setText(t)
            except Exception:
                pass

    timer = QTimer()
    timer.setSingleShot(True)
    timer.setInterval(150)

    def apply_view():
        if (not data_driven) and sortable:
            sc = settings.value(key + "_sort_col")
            so = settings.value(key + "_sort_order")
            if sc is not None and so is not None:
                sc, so = int(sc), int(so)
                if header.sortIndicatorSection() != sc or int(header.sortIndicatorOrder().value) != so:
                    table.sortByColumn(sc, Qt.SortOrder(so))
        if not enable_filter:
            return
        filters = [edits[c].text().strip().lower() for c in range(n)]
        any_filter = any(filters)
        for r in range(table.rowCount()):
            show = True
            if any_filter:
                for c in range(n):
                    f = filters[c]
                    if not f or c == action_col:
                        continue
                    item = table.item(r, c)
                    if item is None or f not in item.text().lower():
                        show = False
                        break
            table.setRowHidden(r, not show)

    def schedule():
        timer.start()

    for le in edits:
        le.textChanged.connect(schedule)

    timer.timeout.connect(apply_view)
    table.cellChanged.connect(lambda r, c: schedule())

    if data_driven:
        sort_state = {"col": None, "order": None}

        def on_section(col):
            if col == action_col:
                return
            if sort_state["col"] == col and sort_state["order"] == Qt.SortOrder.AscendingOrder:
                order = Qt.SortOrder.DescendingOrder
            else:
                order = Qt.SortOrder.AscendingOrder
            sort_state["col"] = col
            sort_state["order"] = order
            header.setSortIndicator(col, order)
            settings.setValue(key + "_sort_col", col)
            settings.setValue(key + "_sort_order", int(order.value))
            set_sort_indicator(col, order)
            on_sort_change(col, order)

        header.sectionClicked.connect(on_section)

        sc = settings.value(key + "_sort_col")
        so = settings.value(key + "_sort_order")
        if sc is not None and so is not None:
            sc, so = int(sc), int(so)
            sort_state["col"] = sc
            sort_state["order"] = Qt.SortOrder(so)
            header.setSortIndicator(sc, Qt.SortOrder(so))
            set_sort_indicator(sc, Qt.SortOrder(so))
            QTimer.singleShot(0, lambda: on_sort_change(sc, Qt.SortOrder(so)))
    else:
        def on_sort(col, order):
            settings.setValue(key + "_sort_col", col)
            settings.setValue(key + "_sort_order", int(order.value))
            set_sort_indicator(col, order)

        if sortable:
            header.sortIndicatorChanged.connect(on_sort)
        QTimer.singleShot(0, apply_view)

    if enable_filter and layout is not None and container is not None:
        idx = layout.indexOf(table)
        if idx >= 0:
            layout.insertWidget(idx, container)
        else:
            layout.addWidget(container)

    return container