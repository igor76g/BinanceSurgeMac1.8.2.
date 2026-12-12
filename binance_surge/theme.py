"""Dark "dashboard" look: colors, fonts and a few small custom widgets (pill buttons, cards, stat tiles, data table).

Everything here is plain tkinter, so it works the same on macOS and Windows. The widgets are
drawn by the app itself because native macOS buttons / Treeview cells cannot be recolored.
"""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import ttk

# ------------------------------------------------------------------ palette
BG = "#0e1322"        # window background (deep navy)
CARD = "#182038"      # cards
CARD_HI = "#1f2948"   # hovered row / secondary buttons
CARD_LO = "#131a30"   # inputs, striped rows
BORDER = "#2a3558"
TEXT = "#e9edf9"
MUTED = "#8b96b8"
ACCENT = "#4fe3c9"    # teal
ACCENT_DARK = "#06231f"
PINK = "#f06ab4"
GOOD = "#34d399"
BAD = "#fb7185"
WARN = "#fbbf24"

COLORS = {"text": TEXT, "muted": MUTED, "accent": ACCENT, "pink": PINK, "good": GOOD, "bad": BAD, "warn": WARN}

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"
FAMILY = "Helvetica Neue" if IS_MAC else ("Segoe UI" if IS_WIN else "Helvetica")
MONO = "Menlo" if IS_MAC else ("Consolas" if IS_WIN else "Courier")
HAND = "pointinghand" if IS_MAC else "hand2"


def font(size: int = 11, weight: str = "normal") -> tuple:
    return (FAMILY, size, weight)


def mix(color_a: str, color_b: str, t: float) -> str:
    """Color between a (t=0) and b (t=1)."""
    a = [int(color_a[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(color_b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(a, b))


# ------------------------------------------------------------------ ttk theme (entries, combobox, checkbutton, scrollbar)

def apply_theme(root: tk.Misc) -> None:
    root.configure(bg=BG)
    style = ttk.Style(root)
    try:
        style.theme_use("clam")   # the native macOS theme ignores colors
    except tk.TclError:
        pass
    style.configure(".", background=BG, foreground=TEXT, font=font(11), bordercolor=BORDER, focuscolor=BG)
    style.configure("TFrame", background=BG)
    style.configure("TLabel", background=BG, foreground=TEXT)
    style.configure(
        "TEntry", fieldbackground=CARD_LO, foreground=TEXT, insertcolor=ACCENT, bordercolor=BORDER,
        lightcolor=BORDER, darkcolor=BORDER, padding=4,
    )
    style.map("TEntry", bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)], darkcolor=[("focus", ACCENT)])
    style.configure(
        "TCombobox", fieldbackground=CARD_LO, background=CARD_HI, foreground=TEXT, arrowcolor=ACCENT,
        bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER, padding=3, selectbackground=CARD_LO, selectforeground=TEXT,
    )
    style.map(
        "TCombobox", fieldbackground=[("readonly", CARD_LO)], foreground=[("readonly", TEXT)],
        bordercolor=[("focus", ACCENT)], selectbackground=[("readonly", CARD_LO)], selectforeground=[("readonly", TEXT)],
    )
    root.option_add("*TCombobox*Listbox.background", CARD_LO)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
    root.option_add("*TCombobox*Listbox.selectForeground", ACCENT_DARK)
    style.configure("TCheckbutton", background=CARD, foreground=TEXT, indicatorcolor=CARD_LO, indicatorbackground=CARD_LO)
    style.map(
        "TCheckbutton", background=[("active", CARD)], foreground=[("active", TEXT)],
        indicatorcolor=[("selected", ACCENT), ("!selected", CARD_LO)],
        indicatorbackground=[("selected", ACCENT), ("!selected", CARD_LO)],
    )
    # thin scrollbar without arrows
    style.layout(
        "Slim.Vertical.TScrollbar",
        [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})],
    )
    style.configure("Slim.Vertical.TScrollbar", troughcolor=CARD, background=CARD_HI, bordercolor=CARD, lightcolor=CARD_HI, darkcolor=CARD_HI, width=8)
    style.map("Slim.Vertical.TScrollbar", background=[("active", BORDER)])


# ------------------------------------------------------------------ pill button

class PillButton(tk.Canvas):
    """Rounded button drawn on a canvas. styles: primary (teal), secondary, danger (pink), ghost (text only)."""

    STYLES = {
        "primary": (ACCENT, ACCENT_DARK, "#82f2de"),
        "secondary": (CARD_HI, TEXT, BORDER),
        "danger": (PINK, "#2b0a1d", "#f58cc7"),
        "ghost": (None, MUTED, CARD_HI),
    }

    def __init__(self, master, text: str, command=None, style: str = "secondary", pad_x: int = 16, height: int = 30,
                 bg: str = BG, size: int = 11) -> None:
        self._font = font(size, "bold" if style in ("primary", "danger") else "normal")
        probe = tk.Label(master, text=text, font=self._font)
        width = probe.winfo_reqwidth() + 2 * pad_x
        probe.destroy()
        super().__init__(master, width=width, height=height, bg=bg, highlightthickness=0, bd=0)
        self._text, self._command, self._style = text, command, style
        self._bw, self._bh = width, height
        self._state = "normal"
        self._hover = False
        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))
        self.bind("<ButtonRelease-1>", self._release)
        self._draw()

    # tk-style API used by the app: button.config(state="disabled")
    def configure(self, cnf=None, **kw):  # type: ignore[override]
        if "state" in kw:
            self._state = kw.pop("state")
            super().configure(cursor=HAND if self._state == "normal" else "")
            self._draw()
        if "text" in kw:
            self._text = kw.pop("text")
            self._draw()
        if cnf or kw:
            return super().configure(cnf, **kw)
        return None

    config = configure  # type: ignore[assignment]

    def _set_hover(self, value: bool) -> None:
        self._hover = value
        self._draw()

    def _release(self, event) -> None:
        if self._state == "normal" and 0 <= event.x <= self._bw and 0 <= event.y <= self._bh and self._command:
            self._command()

    def _round(self, x1, y1, x2, y2, r, **kw) -> int:
        points = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2,
                  x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return self.create_polygon(points, smooth=True, **kw)

    def _draw(self) -> None:
        self.delete("all")
        fill, fg, hover = self.STYLES[self._style]
        if self._state != "normal":
            fill = CARD_LO if fill else None
            fg = mix(MUTED, BG, 0.45)
            outline = BORDER if fill else ""
        else:
            outline = BORDER if self._style == "secondary" else ""
            if self._hover:
                fill = hover if self._style in ("primary", "danger", "ghost") else CARD_HI
                if self._style == "secondary":
                    fill = mix(CARD_HI, ACCENT, 0.12)
        if fill:
            self._round(1, 1, self._bw - 1, self._bh - 1, self._bh // 2, fill=fill, outline=outline)
        self.create_text(self._bw / 2, self._bh / 2, text=self._text, fill=fg, font=self._font)
        super().configure(cursor=HAND if self._state == "normal" else "")


# ------------------------------------------------------------------ on / off switch

class Switch(tk.Canvas):
    """Slider-style on/off switch bound to a tk.BooleanVar."""

    W, H = 42, 22

    def __init__(self, master, variable: tk.BooleanVar, bg: str = CARD, command=None) -> None:
        super().__init__(master, width=self.W, height=self.H, bg=bg, highlightthickness=0, bd=0, cursor=HAND)
        self.variable = variable
        self._command = command
        self.bind("<Button-1>", self._toggle)
        self._trace = variable.trace_add("write", lambda *_a: self._draw())
        self.bind("<Destroy>", self._forget)
        self._draw()

    def _forget(self, _event) -> None:
        try:
            self.variable.trace_remove("write", self._trace)
        except (tk.TclError, ValueError):
            pass

    def _toggle(self, _event=None) -> None:
        self.variable.set(not self.variable.get())
        if self._command:
            self._command()

    def _draw(self) -> None:
        self.delete("all")
        on = bool(self.variable.get())
        track = ACCENT if on else BORDER
        r = self.H / 2
        self.create_oval(1, 1, self.H - 1, self.H - 1, fill=track, outline=track)
        self.create_oval(self.W - self.H + 1, 1, self.W - 1, self.H - 1, fill=track, outline=track)
        self.create_rectangle(r, 1, self.W - r, self.H - 1, fill=track, outline=track)
        x = self.W - r - 1 if on else r + 1
        self.create_oval(x - r + 3, 3, x + r - 3, self.H - 3, fill=ACCENT_DARK if on else MUTED, outline="")


# ------------------------------------------------------------------ cards and tiles

class Card(tk.Frame):
    """Flat card with a thin border and a colored line on top."""

    def __init__(self, master, accent: str = ACCENT, title: str = "", subtitle_var: tk.StringVar | None = None) -> None:
        super().__init__(master, bg=CARD, highlightbackground=BORDER, highlightcolor=BORDER, highlightthickness=1)
        tk.Frame(self, bg=accent, height=2).pack(fill="x")
        self.body = tk.Frame(self, bg=CARD)
        self.body.pack(fill="both", expand=True, padx=12, pady=(8, 10))
        if title:
            head = tk.Frame(self.body, bg=CARD)
            head.pack(fill="x")
            tk.Label(head, text=title, bg=CARD, fg=TEXT, font=font(13, "bold")).pack(side="left")
            self.badge = tk.Label(head, text="", bg=CARD, fg=ACCENT_DARK, font=font(10, "bold"), padx=8)
            self.badge.pack(side="right")
            if subtitle_var is not None:
                self.subtitle = tk.Label(self.body, textvariable=subtitle_var, bg=CARD, fg=MUTED, font=font(10),
                                         justify="left", anchor="w", wraplength=400)
                self.subtitle.pack(fill="x", pady=(1, 6))

    def set_badge(self, text: str, color: str = ACCENT) -> None:
        self.badge.config(text=text, bg=color if text else CARD)


class Tile(tk.Frame):
    """Small statistic: big value + muted caption (like the dashboard references)."""

    def __init__(self, master, caption: str) -> None:
        super().__init__(master, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        self.value_var = tk.StringVar(value="-")
        self.value = tk.Label(self, textvariable=self.value_var, bg=CARD, fg=TEXT, font=font(14, "bold"), anchor="w")
        self.value.pack(side="left", padx=(10, 6), pady=2)
        tk.Label(self, text=caption.upper(), bg=CARD, fg=MUTED, font=font(9, "bold"), anchor="w").pack(side="left", pady=(5, 3))

    def set(self, text: str, color: str = TEXT) -> None:
        self.value_var.set(text)
        self.value.config(fg=color)


# ------------------------------------------------------------------ data table

class Chip(tk.Label):
    """Small clickable label ("Chart", "Copy")."""

    def __init__(self, master, text: str, command, bg: str) -> None:
        super().__init__(master, text=text, bg=CARD_HI, fg=ACCENT, font=font(10, "bold"), padx=7, pady=1, cursor=HAND)
        self._row_bg = bg
        self.bind("<Button-1>", lambda _e: (command(), "break")[1])
        self.bind("<Enter>", lambda _e: self.config(bg=ACCENT, fg=ACCENT_DARK))
        self.bind("<Leave>", lambda _e: self.config(bg=CARD_HI, fg=ACCENT))


class DataTable(tk.Frame):
    """Scrollable table. Cells are labels, so every cell can have its own color.

    columns: (key, title, width_px, anchor); the key "ticker" is special: right after it two chips are added.
    Rows are lists of cells; a cell is a string or (string, color).
    Mouse wheel scrolls; double-click on a row calls on_open(symbol); chips call on_chart / on_copy."""

    ROW_H = 30
    BAR_W = 12

    def __init__(self, master, columns, on_open, on_copy, on_chart, visible_rows: int = 5) -> None:
        super().__init__(master, bg=CARD)
        self.columns = list(columns)
        self.on_open, self.on_copy, self.on_chart = on_open, on_copy, on_chart
        self.visible_rows = visible_rows
        self.ticker_index = [c[0] for c in self.columns].index("ticker")
        # a column is never narrower than its (upper-case) title, so the header and the rows stay aligned
        from tkinter import font as tkfont
        head_font = tkfont.Font(family=FAMILY, size=9, weight="bold")
        chip_font = tkfont.Font(family=FAMILY, size=10, weight="bold")
        # chip = text + 2 x 7 px padding, plus the 4 px gap
        self.chip_w = (chip_font.measure("График") + 20, chip_font.measure("Копир.") + 20)
        self.columns = [
            (key, title, max(width, head_font.measure(title.upper()) + 10), anchor)
            for key, title, width, anchor in self.columns
        ]

        head = tk.Frame(self, bg=CARD)
        head.pack(fill="x")
        self.head = head
        self._layout(head)
        for i, (key, title, width, anchor) in enumerate(self.columns):
            tk.Label(head, text=title.upper(), bg=CARD, fg=MUTED, font=font(9, "bold"), anchor=anchor).grid(
                row=0, column=self._col(i), sticky="we", padx=(0, 4))
        tk.Frame(self, bg=BORDER, height=1).pack(fill="x", pady=(3, 0))

        holder = tk.Frame(self, bg=CARD)
        holder.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(holder, bg=CARD, highlightthickness=0, bd=0, height=visible_rows * self.ROW_H)
        # fixed-width strip on the right: it holds the scrollbar when needed, so rows never change width
        self.side = tk.Frame(holder, bg=CARD, width=self.BAR_W)
        self.side.pack_propagate(False)
        self.bar = ttk.Scrollbar(self.side, orient="vertical", command=self.canvas.yview, style="Slim.Vertical.TScrollbar")
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        head.pack_configure(padx=(0, self.BAR_W))     # header and rows end at the same x with or without the scrollbar
        self.side.pack(side="right", fill="y")
        self.inner = tk.Frame(self.canvas, bg=CARD)
        self._window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._sync)
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._window, width=e.width))
        self.empty = tk.Label(self.inner, text="", bg=CARD, fg=MUTED, font=font(11), anchor="w")
        self._empty_text = "Сейчас нет подходящих монет"
        self._rows: list[tk.Frame] = []
        # the wheel only scrolls while the pointer is over this table
        self.bind("<Enter>", self._grab_wheel)
        self.bind("<Leave>", self._release_wheel)
        self.set_rows([])

    # -- layout helpers: header and rows share the same column widths
    def _col(self, i: int) -> int:
        return i if i <= self.ticker_index else i + 3

    def _layout(self, frame: tk.Frame) -> None:
        for i, (_key, _title, width, _anchor) in enumerate(self.columns):
            frame.columnconfigure(self._col(i), minsize=width, weight=0)
        frame.columnconfigure(self.ticker_index + 1, minsize=self.chip_w[0])   # chart chip
        frame.columnconfigure(self.ticker_index + 2, minsize=self.chip_w[1])   # copy chip
        frame.columnconfigure(self.ticker_index + 3, minsize=0, weight=1)   # spacer takes the free width

    def widen(self, extra: int) -> None:
        """Spread `extra` pixels over the number columns (so two tables of different width look the same)."""
        numeric = [i for i, c in enumerate(self.columns) if c[0] != "ticker"]
        if extra <= 0 or not numeric:
            return
        share = extra // len(numeric)
        self.columns = [
            (key, title, width + (share if i in numeric else 0), anchor)
            for i, (key, title, width, anchor) in enumerate(self.columns)
        ]
        self._layout(self.head)

    def _sync(self, _event=None) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        needs_bar = self.inner.winfo_reqheight() > self.canvas.winfo_height() + 1
        if needs_bar and not self.bar.winfo_ismapped():
            self.bar.pack(fill="both", expand=True)
        elif not needs_bar and self.bar.winfo_ismapped():
            self.bar.pack_forget()
            self.canvas.yview_moveto(0)

    # -- wheel
    def _grab_wheel(self, _e=None) -> None:
        self.bind_all("<MouseWheel>", self._wheel)
        self.bind_all("<Button-4>", lambda e: self._scroll(-1))
        self.bind_all("<Button-5>", lambda e: self._scroll(1))

    def _release_wheel(self, event=None) -> None:
        if event is not None:
            inside = self.winfo_containing(event.x_root, event.y_root)
            while inside is not None:
                if inside is self:
                    return
                inside = inside.master
        self.unbind_all("<MouseWheel>")
        self.unbind_all("<Button-4>")
        self.unbind_all("<Button-5>")

    def _wheel(self, event) -> None:
        delta = getattr(event, "delta", 0)
        if delta:
            self._scroll(-1 if delta > 0 else 1)

    def _scroll(self, direction: int) -> None:
        if self.bar.winfo_ismapped():
            self.canvas.yview_scroll(direction, "units")

    # -- rows
    def set_rows(self, rows: list[list]) -> None:
        for widget in self.inner.winfo_children():
            widget.destroy()
        self._rows = []
        self.canvas.yview_moveto(0)
        if not rows:
            tk.Label(self.inner, text=self._empty_text, bg=CARD, fg=MUTED, font=font(11), anchor="w").pack(
                fill="x", pady=(6, 0))
            self.after(10, self._sync)
            return
        for index, cells in enumerate(rows):
            self._add_row(index, cells)
        self.after(10, self._sync)

    def _add_row(self, index: int, cells: list) -> None:
        base = CARD if index % 2 == 0 else CARD_LO
        row = tk.Frame(self.inner, bg=base, height=self.ROW_H)
        row.pack(fill="x")
        row.grid_propagate(False)
        self._layout(row)
        row.rowconfigure(0, minsize=self.ROW_H)
        symbol = cells[self.ticker_index]
        symbol = symbol[0] if isinstance(symbol, tuple) else symbol
        widgets: list[tk.Widget] = [row]
        for i, cell in enumerate(cells):
            text, color = (cell if isinstance(cell, tuple) else (cell, TEXT))
            key, _title, _w, anchor = self.columns[i]
            label = tk.Label(row, text=text, bg=base, fg=color, anchor=anchor,
                             font=font(12, "bold") if key == "ticker" else font(11))
            label.grid(row=0, column=self._col(i), sticky="we", padx=(0, 4))
            widgets.append(label)
        for offset, (caption, callback) in enumerate((("График", self.on_chart), ("Копир.", self.on_copy))):
            chip = Chip(row, caption, (lambda cb=callback: cb(symbol)), base)
            chip.grid(row=0, column=self.ticker_index + 1 + offset, padx=(0, 4))
            chip.bind("<Enter>", lambda _e, r=row: self._tint(r, True), add="+")
            chip.bind("<Leave>", lambda _e, r=row: self._tint(r, False), add="+")
        for widget in widgets:
            widget.bind("<Double-1>", lambda _e, s=symbol: self.on_open(s))
            widget.bind("<Enter>", lambda _e, r=row: self._tint(r, True))
            widget.bind("<Leave>", lambda _e, r=row: self._tint(r, False))
        self._rows.append(row)

    def _tint(self, row: tk.Frame, hot: bool) -> None:
        index = self._rows.index(row) if row in self._rows else 0
        color = CARD_HI if hot else (CARD if index % 2 == 0 else CARD_LO)
        row.config(bg=color)
        for child in row.winfo_children():
            if not isinstance(child, Chip):
                child.config(bg=color)
