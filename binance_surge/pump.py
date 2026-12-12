"""Window 3: pump alerts (the former "Binance Pump Alerts").

Every `pump_check_interval_sec` seconds:
  1. (periodically) refresh the list of coins whose 24h quote volume passes the filter,
  2. fetch current prices and track them over a rolling window,
  3. when the move within the window reaches the threshold (growth, drop or both) and the optional trade-volume
     spike condition holds, fire a notification.

If no market data arrives for `pump_stale_warning_sec` seconds, a "connection lost" warning is raised once and a
"connection restored" notice when data is back. Settings are re-read on every iteration.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable, Optional, Sequence

from .binance_api import RateLimitError
from .settings import Settings

SYMBOLS_REFRESH_SEC = 600  # exchangeInfo is large, so the symbol list is refreshed rarely
SPIKE_RECHECK_SEC = 20     # don't refetch candles for the same coin more often than this
RETRY_AFTER_ERROR_SEC = 15


class PriceTracker:
    """Keeps (timestamp, price) samples per symbol and computes the price change in % within a rolling window."""

    def __init__(self) -> None:
        self._history: dict[str, deque] = {}

    def add(self, symbol: str, price: float, now: float, window_sec: float) -> None:
        samples = self._history.setdefault(symbol, deque())
        samples.append((now, price))
        cutoff = now - window_sec
        while samples and samples[0][0] < cutoff:
            samples.popleft()

    def change_percent(self, symbol: str) -> Optional[float]:
        """Growth in % between the oldest sample in the window and the newest one."""
        samples = self._history.get(symbol)
        if not samples or len(samples) < 2:
            return None
        oldest, newest = samples[0][1], samples[-1][1]
        if oldest <= 0:
            return None
        return (newest - oldest) / oldest * 100.0

    def retain_only(self, symbols: set[str]) -> None:
        for symbol in list(self._history):
            if symbol not in symbols:
                del self._history[symbol]


def volume_ratio(candle_volumes: Sequence[float], window_minutes: int) -> Optional[float]:
    """`candle_volumes` are 1-minute quote volumes, oldest first; the last candle is the current one.

    Returns (volume of the last `window_minutes` candles) / (average volume of same-size windows before them).
    None if there is not enough history or the baseline is zero."""
    window = max(1, int(window_minutes))
    if len(candle_volumes) < window * 2:
        return None
    recent = sum(candle_volumes[-window:])
    baseline = candle_volumes[:-window]
    average = sum(baseline) / (len(baseline) / window)
    if average <= 0:
        return None
    return recent / average


def direction_of(change: float, settings: Settings) -> str | None:
    """'up' / 'down' if the move reaches the threshold and the chosen mode allows it, else None."""
    mode = settings.pump_direction
    if change >= settings.pump_price_change_percent and mode in ("up", "both"):
        return "up"
    if change <= -settings.pump_price_change_percent and mode in ("down", "both"):
        return "down"
    return None


class PumpMonitor(threading.Thread):
    def __init__(
        self,
        api,
        load_settings: Callable[[], Settings],
        notify: Callable[..., None],
        log: Callable[[str], None],
        set_status: Callable[[str], None],
        warn: Callable[[str, str], None] | None = None,
    ) -> None:
        super().__init__(name="pump-monitor", daemon=True)
        self.api = api
        self.load_settings = load_settings
        self.notify = notify
        self.log = log
        self.set_status = set_status
        self.warn = warn

        self.tracker = PriceTracker()
        self.qualifying: set[str] = set()
        self._last_volume_refresh: float | None = None
        self._last_alert: dict[tuple[str, str], float] = {}
        self._stopping = threading.Event()
        self._symbols: set[str] = set()
        self._symbols_at: float | None = None
        self._last_ok = time.time()
        self._connection_lost = False
        self._spike_cache: dict[str, tuple[float, float | None]] = {}
        self._skip_logged: dict[str, float] = {}

    def stop(self) -> None:
        self._stopping.set()

    def run(self) -> None:
        self.log("Окно 3 (памп): мониторинг запущен")
        self._last_ok = time.time()
        while not self._stopping.is_set():
            settings = self.load_settings()
            wait = max(1, settings.pump_check_interval_sec)
            try:
                self.tick(settings, time.time())
            except RateLimitError as exc:
                wait = max(RETRY_AFTER_ERROR_SEC, exc.retry_after)
                self.log(f"Окно 3: лимит запросов Binance, пауза {wait:g} с")
            except Exception as exc:  # network errors, bad responses, etc.
                self.log(f"Окно 3: ошибка: {exc} (повтор)")
                self.set_status(f"Ошибка: {exc} (повтор)")
            self.check_connection(settings, time.time())
            self._stopping.wait(wait)
        self.set_status("Остановлено")
        self.log("Окно 3 (памп): мониторинг остановлен")

    def check_connection(self, settings: Settings, now: float) -> None:
        """Warn once when no market data has arrived for a while, and once when it is back."""
        silent = now - self._last_ok
        limit = max(10, settings.pump_stale_warning_sec)
        if not self._connection_lost and silent >= limit:
            self._connection_lost = True
            text = (
                f"Нет рыночных данных Binance уже {int(silent)} с. "
                "Сигналы НЕ формируются. Проверьте интернет / VPN."
            )
            self.log("ПРЕДУПРЕЖДЕНИЕ (окно 3): " + text)
            self._warn("Соединение потеряно (памп)", text)
        elif self._connection_lost and silent < limit:
            self._connection_lost = False
            self.log("Окно 3: соединение восстановлено")
            self._warn("Соединение восстановлено (памп)", "Рыночные данные Binance снова поступают.")

    def _warn(self, title: str, text: str) -> None:
        if self.warn is None:
            return
        try:
            self.warn(title, text)
        except Exception as exc:
            self.log(f"Не удалось показать предупреждение: {exc}")

    def _spike_ratio(self, symbol: str, settings: Settings, now: float):
        """Trade-volume ratio for the coin, or None if unknown. Cached briefly."""
        cached = self._spike_cache.get(symbol)
        if cached is not None and now - cached[0] < SPIKE_RECHECK_SEC:
            return cached[1]
        ratio = None
        window = max(1, settings.pump_window_minutes)
        try:
            candles = self.api.recent_quote_volumes(symbol, window + max(window, settings.pump_volume_baseline_minutes))
            ratio = volume_ratio(candles, window)
        except RateLimitError:
            raise
        except Exception as exc:  # never block an alert because candles could not be loaded
            self.log(f"Окно 3: не удалось загрузить свечи {symbol}: {exc}")
        self._spike_cache[symbol] = (now, ratio)
        return ratio

    def tick(self, settings: Settings, now: float) -> None:
        """One monitoring iteration. `now` is a Unix timestamp in seconds."""
        refresh_sec = max(1, settings.pump_volume_refresh_sec)
        if self._last_volume_refresh is None or now - self._last_volume_refresh >= refresh_sec:
            if self._symbols_at is None or now - self._symbols_at >= SYMBOLS_REFRESH_SEC:
                self._symbols = self.api.usdt_perpetual_symbols()
                self._symbols_at = now
            volumes = self.api.quote_volumes()
            qualifying = {s for s in self._symbols if volumes.get(s, 0.0) >= settings.pump_min_volume_usdt}
            if qualifying != self.qualifying:
                self.log(f"Окно 3: монет с объёмом за 24 ч >= {settings.pump_min_volume_million:g}M USDT: {len(qualifying)}")
            self.qualifying = qualifying
            self.tracker.retain_only(qualifying)
            self._last_volume_refresh = now

        prices = self.api.prices()
        if not prices:
            raise RuntimeError("пустой ответ с ценами")
        self._last_ok = now
        window_sec = max(1, settings.pump_window_minutes) * 60
        cooldown_sec = max(0, settings.pump_cooldown_minutes) * 60

        for symbol in sorted(self.qualifying):
            price = prices.get(symbol)
            if price is None:
                continue
            self.tracker.add(symbol, price, now, window_sec)
            change = self.tracker.change_percent(symbol)
            if change is None:
                continue
            direction = direction_of(change, settings)
            if direction is None:
                continue
            last = self._last_alert.get((symbol, direction))
            if last is not None and now - last < cooldown_sec:
                continue

            ratio = self._spike_ratio(symbol, settings, now)
            if settings.pump_volume_spike_ratio > 0 and ratio is not None and ratio < settings.pump_volume_spike_ratio:
                if now - self._skip_logged.get(symbol, -1e9) >= 120:
                    self._skip_logged[symbol] = now
                    self.log(
                        f"Окно 3: пропуск {symbol}: {change:+.2f}%, но объём торгов только x{ratio:.1f} "
                        f"(нужно x{settings.pump_volume_spike_ratio:g})"
                    )
                continue  # no cooldown: it may still qualify on a later check

            self._last_alert[(symbol, direction)] = now
            extra = f", объём x{ratio:.1f}" if ratio is not None else ""
            self.log(f"ПАМП {symbol}: {change:+.2f}% за {settings.pump_window_minutes} мин (цена {price:g}{extra})")
            try:
                self.notify(symbol, change, price, settings.pump_window_minutes, ratio)
            except Exception as exc:  # a notification problem must not stop monitoring
                self.log(f"Не удалось показать уведомление: {exc}")

        self.set_status(f"Слежу за {len(self.qualifying)} монетами. Проверка: {time.strftime('%H:%M:%S')}")
