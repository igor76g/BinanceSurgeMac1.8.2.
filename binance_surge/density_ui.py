"""Density settings window (a click on a wall opens the coin in Vataga.terminal, see gui.ChartWindow)."""

from __future__ import annotations

import dataclasses
import tkinter as tk
from tkinter import messagebox, ttk

from . import theme
from .exchanges import EXCHANGES
from .settings import APP_NAME, load_settings, save_settings
from .theme import Card, PillButton, Switch

class DensitySettingsDialog(tk.Toplevel):
    """Which exchanges are searched and which walls are shown."""

    FIELDS = [
        ("dens_min_usd", "Минимальный размер плотности (USD)", float, 1.0),
        ("dens_max_distance_percent", "Не дальше от цены, % ", float, 0.1),
        ("dens_min_age_minutes", "Стоит не меньше, мин (0 = любая)", float, 0.0),
        ("dens_erosion_minutes", "Период разъедания, мин", float, 0.2),
        ("dens_hide_eroded_percent", "Скрывать, если съедено больше, % (0 = не скрывать)", float, 0.0),
        ("dens_max_lines", "Максимум плотностей на графике", int, 1),
        ("dens_refresh_sec", "Обновление стаканов, сек", int, 3),
    ]

    def __init__(self, parent, on_saved=None) -> None:
        super().__init__(parent)
        self.on_saved = on_saved
        self.title("Плотности: настройки")
        self.configure(bg=theme.BG)
        self.resizable(False, False)
        self.transient(parent)
        settings = load_settings()

        outer = tk.Frame(self, bg=theme.BG)
        outer.pack(fill="both", expand=True, padx=16, pady=14)
        left = tk.Frame(outer, bg=theme.BG)
        left.grid(row=0, column=0, sticky="new", padx=(0, 8))
        right = tk.Frame(outer, bg=theme.BG)
        right.grid(row=0, column=1, sticky="new", padx=(8, 0))

        card = Card(left, accent=theme.ACCENT)
        card.pack(fill="x", pady=(0, 10))
        card.body.columnconfigure(0, weight=1)
        tk.Label(card.body, text="Какие плотности показывать", bg=theme.CARD, fg=theme.TEXT, font=theme.font(12, "bold"),
                 anchor="w").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))
        self.show_var = tk.BooleanVar(value=settings.dens_enabled)
        self.auto_var = tk.BooleanVar(value=settings.dens_autoscale)
        self._switch_row(card.body, 1, "Показывать плотности на графике", self.show_var)
        self._switch_row(card.body, 2, "Расширять шкалу цены до плотностей", self.auto_var)
        self.vars: dict[str, tk.StringVar] = {}
        self.types: dict = {}
        self.labels: dict = {}
        row = 3
        for key, label, py_type, minimum in self.FIELDS:
            var = tk.StringVar()
            value = getattr(settings, key)
            var.set(f"{value:g}" if isinstance(value, float) else str(value))
            self.vars[key], self.types[key], self.labels[key] = var, (py_type, minimum), label
            tk.Label(card.body, text=label, bg=theme.CARD, fg=theme.MUTED, font=theme.font(10), anchor="w",
                     justify="left", wraplength=230).grid(row=row, column=0, sticky="w", pady=3, padx=(0, 12))
            ttk.Entry(card.body, textvariable=var, width=8, justify="right").grid(row=row, column=1, sticky="e", pady=3)
            row += 1

        note = Card(left, accent=theme.WARN)
        note.pack(fill="x")
        tk.Label(
            note.body, bg=theme.CARD, fg=theme.MUTED, font=theme.font(10), justify="left", anchor="w", wraplength=330,
            text=("Возраст считается с момента, когда приложение впервые увидело плотность: биржи не отдают время "
                  "выставления заявки. Разъедание — на сколько плотность уменьшилась за период (пик → сейчас) и за "
                  "сколько минут исчезнет при такой скорости. Уменьшение может быть и отменой заявки, публичные данные "
                  "этого не различают."),
        ).pack(anchor="w")

        ex = Card(right, accent=theme.PINK)
        ex.pack(fill="x", pady=(0, 10))
        ex.body.columnconfigure(0, weight=1)
        tk.Label(ex.body, text="Биржи для поиска", bg=theme.CARD, fg=theme.TEXT, font=theme.font(12, "bold"),
                 anchor="w").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))
        self.ex_vars: dict[str, tk.BooleanVar] = {}
        for i, info in enumerate(EXCHANGES):
            var = tk.BooleanVar(value=getattr(settings, f"dens_ex_{info.id}", info.default_on))
            self.ex_vars[info.id] = var
            cell = tk.Frame(ex.body, bg=theme.CARD)
            cell.grid(row=1 + i, column=0, sticky="we", pady=2)
            tk.Label(cell, text=info.label, bg=theme.CARD, fg=theme.TEXT, font=theme.font(11)).pack(side="left")
            tk.Label(cell, text=f"  {info.market}", bg=theme.CARD, fg=theme.MUTED, font=theme.font(9)).pack(side="left")
            Switch(ex.body, var).grid(row=1 + i, column=1, sticky="e", pady=2, padx=(12, 0))

        buttons = tk.Frame(right, bg=theme.BG)
        buttons.pack(fill="x")
        PillButton(buttons, "Сохранить", self.save, style="primary").pack(side="right")
        PillButton(buttons, "Отмена", self.destroy, style="secondary").pack(side="right", padx=8)

    @staticmethod
    def _switch_row(parent, row: int, text: str, var: tk.BooleanVar) -> None:
        tk.Label(parent, text=text, bg=theme.CARD, fg=theme.TEXT, font=theme.font(10), anchor="w").grid(
            row=row, column=0, sticky="w", pady=3)
        Switch(parent, var).grid(row=row, column=1, sticky="e", pady=3)

    def read(self):
        values: dict = {}
        for key, var in self.vars.items():
            py_type, minimum = self.types[key]
            raw = var.get().strip().replace(",", ".")
            try:
                value = py_type(raw)
            except ValueError:
                messagebox.showerror(APP_NAME, f"«{self.labels[key].strip()}» должно быть числом.", parent=self)
                return None
            if value < minimum:
                messagebox.showerror(APP_NAME, f"«{self.labels[key].strip()}» не может быть меньше {minimum:g}.", parent=self)
                return None
            values[key] = value
        flags = {f"dens_ex_{i}": var.get() for i, var in self.ex_vars.items()}
        return dataclasses.replace(
            load_settings(), dens_enabled=self.show_var.get(), dens_autoscale=self.auto_var.get(), **flags, **values)

    def save(self) -> None:
        settings = self.read()
        if settings is None:
            return
        try:
            save_settings(settings)
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"Не удалось сохранить настройки: {exc}", parent=self)
            return
        if self.on_saved:
            self.on_saved()
        self.destroy()
