"""Background monitoring loop.

Every `check_interval_minutes`:
  1. read 24h volumes of all USDT perpetual futures (one request),
  2. keep 1-minute candles of the coins that pass the volume filter up to date (incremental),
  3. compute volume / trades / NATR statistics of the last window vs the usual level,
  4. build the two lists (surge list and top-by-trades list) and notify about NEW surge coins.

Settings are re-read on every cycle, so changes saved in the settings window apply at the next check.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Callable

from .analyzer import SurgeRow, TopRow, build_rows, candidate_symbols
from .binance_api import RateLimitError
from .candles import CandleStore
from .metrics import compute_stats
from .settings import Settings

SYMBOLS_REFRESH_SEC = 600   # exchangeInfo is large, so the symbol list is refreshed rarely
MAX_TOP_OI_REQUESTS = 60     # open interest is loaded for at most this many coins of list 2 per check
RETRY_AFTER_ERROR_SEC = 60  # wait this long after a failed cycle
WARN_AFTER_FAILED_CYCLES = 3


class Monitor(threading.Thread):
    def __init__(
        self,
        api,
        load_settings: Callable[[], Settings],
        on_results: Callable[[list[SurgeRow], list[TopRow], dict[str, float], float], None],
        on_alert: Callable[[SurgeRow, Settings], None],
        log: Callable[[str], None],
        set_status: Callable[[str], None],
        warn: Callable[[str, str], None] | None = None,
        state_path: Path | None = None,
    ) -> None:
        super().__init__(name="monitor", daemon=True)
        self.api = api
        self.load_settings = load_settings
        self.on_results = on_results
        self.on_alert = on_alert
        self.log = log
        self.set_status = set_status
        self.warn = warn

        self.store = CandleStore(api)
        self._symbols: set[str] = set()
        self._symbols_at: float | None = None
        self.state_path = state_path
        self._last_alert: dict[str, float] = self._load_alert_times()
        self._since: dict[str, float] = {}      # symbol -> when it entered the surge list
        self._failed_cycles = 0
        self._connection_lost = False
        self._stopping = threading.Event()
        self._check_now = threading.Event()

    # ------------------------------------------------------------------ cooldown memory

    def _load_alert_times(self) -> dict[str, float]:
        """Last notification time of every coin. Stored on disk, so the cooldown survives Stop/Start and restarts."""
        if self.state_path is None:
            return {}
        try:
            data = json.loads(Path(self.state_path).read_text(encoding="utf-8"))
            return {str(k): float(v) for k, v in data.items()}
        except (OSError, ValueError, AttributeError):
            return {}

    def _save_alert_times(self, now: float) -> None:
        if self.state_path is None:
            return
        self._last_alert = {k: v for k, v in self._last_alert.items() if now - v < 7 * 86400}
        try:
            path = Path(self.state_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(self._last_alert), encoding="utf-8")
        except OSError:
            pass

    def stop(self) -> None:
        self._stopping.set()
        self._check_now.set()

    def check_now(self) -> None:
        self._check_now.set()

    def run(self) -> None:
        self.log("Мониторинг запущен")
        while not self._stopping.is_set():
            settings = self.load_settings()
            wait_sec = max(60, settings.check_interval_minutes * 60)
            try:
                self.cycle(settings, time.time())
                self._cycle_ok()
            except RateLimitError as exc:
                wait_sec = max(RETRY_AFTER_ERROR_SEC, exc.retry_after)
                self._cycle_failed(f"{exc}; waiting {wait_sec:g} s")
            except Exception as exc:  # network errors, bad responses, ...
                wait_sec = min(wait_sec, RETRY_AFTER_ERROR_SEC)
                self._cycle_failed(f"{exc} (retry in {wait_sec:g} s)")
            self._check_now.wait(wait_sec)
            self._check_now.clear()
        self.set_status("Остановлено")
        self.log("Мониторинг остановлен")

    # ------------------------------------------------------------------ connection watchdog

    def _cycle_ok(self) -> None:
        self._failed_cycles = 0
        if self._connection_lost:
            self._connection_lost = False
            self.log("Соединение восстановлено")
            self._warn("Соединение восстановлено", "Данные Binance снова поступают.")

    def _cycle_failed(self, text: str) -> None:
        self._failed_cycles += 1
        self.log(f"Ошибка: {text}")
        self.set_status(f"Ошибка: {text}")
        if self._failed_cycles >= WARN_AFTER_FAILED_CYCLES and not self._connection_lost:
            self._connection_lost = True
            self._warn(
                "Соединение потеряно",
                "Данные Binance не удалось загрузить несколько раз подряд. "
                "Списки НЕ обновляются. Проверьте интернет / VPN.",
            )

    def _warn(self, title: str, text: str) -> None:
        if self.warn is None:
            return
        try:
            self.warn(title, text)
        except Exception as exc:
            self.log(f"Не удалось показать предупреждение: {exc}")

    # ------------------------------------------------------------------ open interest

    def _load_oi_growth(self, symbols: list[str], settings: Settings) -> dict[str, float]:
        """Open interest growth (%) over the last hour for the given coins. Coins whose data cannot be loaded are left out."""
        result: dict[str, float] = {}
        failed = 0
        for symbol in symbols:
            if self._stopping.is_set():
                break
            try:
                growth = self.api.open_interest_growth(symbol, settings.surge_oi_window_minutes)
            except RateLimitError:
                raise
            except Exception:
                growth = None
            if growth is None:
                failed += 1
            else:
                result[symbol] = growth
        if failed:
            self.log(f"Открытый интерес не загрузился у {failed} монет(ы); они пропущены в этой проверке")
        return result

    # ------------------------------------------------------------------ one check

    def cycle(self, settings: Settings, now: float) -> None:
        started = time.time()
        if self._symbols_at is None or now - self._symbols_at >= SYMBOLS_REFRESH_SEC:
            self._symbols = self.api.usdt_perpetual_symbols()
            self._symbols_at = now
        volumes = self.api.quote_volumes()
        if not volumes:
            raise RuntimeError("empty ticker data")

        candidates = candidate_symbols(settings, volumes, self._symbols)
        window = max(1, settings.window_minutes)
        keep = window + max(window, settings.baseline_minutes)
        updated, failed, limit_error = self.store.update(candidates, keep, int(now * 1000))
        if limit_error is not None:
            raise limit_error
        if candidates and updated == 0:
            raise RuntimeError("could not load candles for any coin")
        if failed:
            self.log(f"Свечи не загрузились у {failed} из {len(candidates)} монет (повтор при следующей проверке)")

        stats = {}
        for symbol in candidates:
            st = compute_stats(self.store.get(symbol), window, settings.baseline_minutes)
            if st is not None:
                stats[symbol] = st
        if settings.surge_min_oi_growth_percent > 0 or settings.top_min_oi_growth_percent > 0:
            # first the cheap conditions; open interest (one request per coin) is loaded only for the survivors
            pre_surge, pre_top = build_rows(settings, volumes, stats, truncate_top=False)
            wanted: list[str] = []
            if settings.surge_min_oi_growth_percent > 0:
                wanted += [r.symbol for r in pre_surge]
            if settings.top_min_oi_growth_percent > 0:
                wanted += [r.symbol for r in pre_top[:MAX_TOP_OI_REQUESTS]]   # already sorted by trades
            oi_growth = self._load_oi_growth(list(dict.fromkeys(wanted)), settings)
            surge, top = build_rows(settings, volumes, stats, oi_growth)
        else:
            surge, top = build_rows(settings, volumes, stats)

        # remember when each coin entered the surge list
        current = {row.symbol for row in surge}
        for symbol in list(self._since):
            if symbol not in current:
                del self._since[symbol]
        for symbol in current:
            self._since.setdefault(symbol, now)

        self.on_results(surge, top, dict(self._since), now)

        # notify about coins that are NEW in the surge list (and not in cooldown)
        cooldown = max(0, settings.surge_cooldown_minutes) * 60
        for row in surge:
            last = self._last_alert.get(row.symbol)
            if last is not None and now - last < cooldown:
                continue
            self._last_alert[row.symbol] = now
            self._save_alert_times(now)
            self.log(
                f"СИГНАЛ {row.symbol}: объём x{row.volume_ratio:.1f}, NATR x{row.natr_ratio:.1f} ({row.natr:.2f}%)"
                + (f", ОИ {row.oi_growth:+.1f}%" if row.oi_growth is not None else "")
            )
            try:
                self.on_alert(row, settings)
            except Exception as exc:  # a notification problem must not stop monitoring
                self.log(f"Не удалось показать уведомление: {exc}")

        self.set_status(
            f"Проверено {len(candidates)} монет за {time.time() - started:.0f} с в {time.strftime('%H:%M:%S')}. "
            f"Всплесков: {len(surge)}, в топе: {len(top)}. Следующая проверка через {settings.check_interval_minutes} мин."
        )
