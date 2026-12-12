"""User-editable settings, stored as JSON.

  macOS:   ~/Library/Application Support/BinanceSurgeMonitor/settings.json
  Windows: %APPDATA%\\BinanceSurgeMonitor\\settings.json
  Other:   ~/.config/BinanceSurgeMonitor/settings.json
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, fields
from pathlib import Path

APP_NAME = "Binance Surge Monitor"
DATA_DIR_NAME = "BinanceSurgeMonitor"


@dataclass
class Settings:
    """Defaults match the requested conditions."""

    # --- Window 1: volume + NATR surge ---
    surge_min_volume_million: float = 15.0    # 24h quote volume must be MORE than this (million USDT)
    surge_min_natr: float = 0.7               # NATR over the last window must be at least this (%)
    surge_volume_ratio: float = 4.0           # volume of the last window must be MORE than N x the usual
    surge_natr_ratio: float = 4.0             # NATR of the last window must be MORE than N x the usual
    surge_cooldown_minutes: int = 30          # don't re-notify the same coin within this time
    surge_min_oi_growth_percent: float = 2.0  # open interest must grow by at least this much (%); 0 = condition off
    surge_oi_window_minutes: int = 60         # ... over this period (the last hour)

    # --- Window 2: top coins by number of trades ---
    top_min_volume_million: float = 30.0      # 24h quote volume must be MORE than this (million USDT)
    top_min_trades: int = 10000               # trades within the last window, at least
    top_min_natr: float = 0.7                 # NATR over the last window must be at least this (%)
    top_min_oi_growth_percent: float = 2.0    # open interest must grow by at least this much (%); 0 = condition off
    top_count: int = 7                        # how many coins to show

    # --- General ---
    window_minutes: int = 15                  # "last N minutes" used by both windows
    baseline_minutes: int = 180               # history before the window that defines the "usual" level
    check_interval_minutes: int = 5           # how often all coins are re-checked
    autostart_monitoring: bool = False
    sound_enabled: bool = True
    popup_enabled: bool = True                # always-on-top popup with buttons for list-1 alerts
    toast_enabled: bool = True                # macOS notification banner for list-1 alerts
    prevent_sleep: bool = True                # keep the Mac awake while monitoring
    popup_auto_close_sec: int = 0             # 0 = popups stay until closed
    clear_alerts_log_on_exit: bool = True     # empty alerts.log when the app is closed

    # --- Which windows are on (switches in Settings) ---
    window1_enabled: bool = True              # volume + NATR surge
    window2_enabled: bool = True              # top coins by number of trades
    window3_enabled: bool = True              # pump alerts (price move within a few minutes)

    # --- Window 3: pump alerts (the former "Binance Pump Alerts") ---
    pump_min_volume_million: float = 30.0     # 24h quote volume must be at least this (million USDT)
    pump_direction: str = "up"                # "up" = growth, "down" = drop, "both"
    pump_price_change_percent: float = 4.0    # minimum price move within the window, %
    pump_window_minutes: int = 5              # window used to measure the move
    pump_volume_spike_ratio: float = 0.0      # trade volume of the window must be >= this x usual (0 = off)
    pump_volume_baseline_minutes: int = 60    # history that defines the usual trade volume
    pump_cooldown_minutes: int = 15           # don't alert the same coin (and direction) again within this time
    pump_check_interval_sec: int = 15         # how often prices are polled
    pump_volume_refresh_sec: int = 60         # how often the list of coins passing the volume filter is refreshed
    pump_stale_warning_sec: int = 60          # warn if no market data arrives for this long

    # --- Densities (big orders) on the chart: which exchanges are searched and which walls are shown ---
    dens_enabled: bool = True                 # show densities on the chart
    dens_min_usd: float = 100000.0            # a wall is at least this big (USD)
    dens_max_distance_percent: float = 5.0    # ... and no farther than this from the price (%)
    dens_min_age_minutes: float = 0.0         # ... and has stood for at least this long (0 = any); counted since the app saw it
    dens_erosion_minutes: float = 5.0         # period over which the shrinking ("eating") of a wall is measured
    dens_hide_eroded_percent: float = 0.0     # hide a wall that lost this share of its size within that period (0 = never)
    dens_max_lines: int = 12                  # at most this many walls on the chart (the biggest)
    dens_refresh_sec: int = 10                # how often the order books are refreshed while a chart is open
    dens_autoscale: bool = False              # widen the chart's price scale so that all walls are visible
    dens_ex_binance_f: bool = True            # Binance USDT-M futures
    dens_ex_binance_s: bool = True            # Binance spot
    dens_ex_bybit: bool = True
    dens_ex_okx: bool = True
    dens_ex_gate: bool = True
    dens_ex_bitget: bool = True
    dens_ex_hyperliquid: bool = True
    dens_ex_kucoin: bool = True
    dens_ex_aster: bool = True
    dens_ex_bingx: bool = True
    dens_ex_upbit: bool = True
    dens_ex_binance_alpha: bool = True
    dens_ex_coinbase: bool = True
    dens_ex_kraken: bool = True

    # --- Vataga.terminal (double-click a ticker) ---
    vataga_type: str = "F"                    # F = futures, S = spot
    vataga_port: int = 5005
    vataga_partner_id: str = "BinanceSurgeMonitor"

    @property
    def pump_min_volume_usdt(self) -> float:
        return self.pump_min_volume_million * 1_000_000.0

    @property
    def surge_min_volume_usdt(self) -> float:
        return self.surge_min_volume_million * 1_000_000.0

    @property
    def top_min_volume_usdt(self) -> float:
        return self.top_min_volume_million * 1_000_000.0


def data_dir() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / DATA_DIR_NAME


def settings_path() -> Path:
    return data_dir() / "settings.json"


def alerts_log_path() -> Path:
    """Text file where every alert (and notification problem) is recorded."""
    return data_dir() / "alerts.log"


def clear_alerts_log() -> None:
    """Empty alerts.log (never raises)."""
    try:
        path = alerts_log_path()
        if path.exists():
            path.write_text("", encoding="utf-8")
    except OSError:
        pass


def alert_times_path() -> Path:
    """When each coin was last notified (keeps the cooldown across stop/start and restarts)."""
    return data_dir() / "alert_times.json"


def load_settings() -> Settings:
    """Load settings from disk. Missing or broken values fall back to the defaults."""
    defaults = Settings()
    try:
        data = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaults
    if not isinstance(data, dict):
        return defaults

    values = {}
    for field in fields(Settings):
        if field.name not in data:
            continue
        expected_type = type(getattr(defaults, field.name))
        try:
            values[field.name] = expected_type(data[field.name])
        except (TypeError, ValueError):
            pass
    return Settings(**values)


def save_settings(settings: Settings) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
