"""Finding big orders ("densities") in order books, following how long they stand and how fast they are eaten.

Pure logic + a small background feed; no tkinter here.

* `find_densities` groups price levels that are closer than CLUSTER_PERCENT to each other and keeps the groups worth at
  least `min_usd`, within `max_distance_percent` of the reference price.
* `DensityTracker` remembers every wall between refreshes: when it was first seen (age), its biggest size within the
  erosion window and the speed at which it shrinks (how much of it was eaten, and in how long it will be gone).
  Public APIs give no order timestamps, so the age counts from the moment this app first saw the wall.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from .exchanges import Book, ExchangeHub, enabled_ids, exchange_label

CLUSTER_PERCENT = 0.03        # levels closer than this (% of price) to the first level of a group count as one wall
MATCH_PERCENT = 0.05          # a wall that moved less than this between refreshes is the same wall
TRACK_RATIO = 0.5             # walls down to this share of the minimum size are tracked (so that age survives a dip)
FORGET_AFTER_SEC = 120.0      # no data from the exchange for this long -> its walls are forgotten
RESET_GAP_SEC = 120.0         # nobody refreshed the coin for this long -> the age cannot be trusted any more


@dataclass
class RawWall:
    side: str        # "bid" (buy wall under the price) or "ask" (sell wall above it)
    price: float     # price of the biggest level of the group
    usd: float       # total size of the group in USD
    levels: int = 1


@dataclass
class Density:
    exchange: str
    side: str
    price: float
    usd: float
    distance_percent: float     # how far from the reference price (positive number)
    age_sec: float              # since the app first saw it
    peak_usd: float             # biggest size inside the erosion window
    eaten_percent: float        # (peak - now) / peak, 0 when it did not shrink
    eta_sec: float | None       # time until it is gone at the current speed (None = not shrinking)


def find_walls(book: Book, ref_price: float, min_usd: float, max_distance_percent: float) -> list[RawWall]:
    """Groups of levels of at least `min_usd`, within `max_distance_percent` of `ref_price`."""
    if ref_price <= 0 or min_usd <= 0:
        return []
    out: list[RawWall] = []
    limit = max(0.0, max_distance_percent) / 100.0
    for side, levels in (("bid", book.bids), ("ask", book.asks)):
        near = sorted(lv for lv in levels if ref_price * (1 - limit) <= lv[0] <= ref_price * (1 + limit))
        group: list[tuple[float, float]] = []

        def flush() -> None:
            if not group:
                return
            total = sum(p * q for p, q in group)
            if total >= min_usd:
                top = max(group, key=lambda lv: lv[0] * lv[1])
                out.append(RawWall(side, top[0], total, len(group)))

        start = None
        for price, qty in near:
            if start is None or price - start > start * CLUSTER_PERCENT / 100.0:
                flush()
                group = [(price, qty)]
                start = price
            else:
                group.append((price, qty))
        flush()
    return out


@dataclass
class _Record:
    exchange: str
    side: str
    price: float
    first_seen: float
    last_seen: float
    history: list = field(default_factory=list)     # [(t, usd)]
    usd: float = 0.0


class DensityTracker:
    """Keeps walls between refreshes. `erosion_window_sec` = period over which shrinking is measured."""

    def __init__(self, erosion_window_sec: float = 300.0) -> None:
        self.erosion_window_sec = max(10.0, float(erosion_window_sec))
        self._records: list[_Record] = []
        self._last_update = 0.0

    def update(self, now: float, exchange: str, walls: list[RawWall]) -> None:
        """Call once per successful refresh of one exchange (walls = tracking threshold, not the display one)."""
        if self._last_update and now - self._last_update > RESET_GAP_SEC:
            self._records = []
        self._last_update = now
        mine = [r for r in self._records if r.exchange == exchange]
        others = [r for r in self._records if r.exchange != exchange]
        free = list(mine)
        kept: list[_Record] = []
        for wall in sorted(walls, key=lambda w: -w.usd):
            best, best_diff = None, None
            for rec in free:
                if rec.side != wall.side:
                    continue
                diff = abs(rec.price - wall.price) / wall.price * 100.0
                if diff <= MATCH_PERCENT and (best_diff is None or diff < best_diff):
                    best, best_diff = rec, diff
            if best is not None:
                free.remove(best)
                best.price, best.last_seen, best.usd = wall.price, now, wall.usd
            else:
                best = _Record(exchange, wall.side, wall.price, now, now, [], wall.usd)
            best.history.append((now, wall.usd))
            horizon = now - self.erosion_window_sec
            best.history = [(t, u) for t, u in best.history if t >= horizon] or [(now, wall.usd)]
            kept.append(best)
        self._records = others + kept      # walls that are not in the new data are gone (pulled or eaten)

    def forget_exchange(self, exchange: str, now: float) -> None:
        """No fresh data: keep the walls for a while, then drop them."""
        self._records = [r for r in self._records if r.exchange != exchange or now - r.last_seen <= FORGET_AFTER_SEC]

    def densities(self, now: float, ref_price: float, min_usd: float, min_age_sec: float = 0.0,
                  hide_eroded_percent: float = 0.0) -> list[Density]:
        out = []
        for rec in self._records:
            if rec.usd < min_usd or now - rec.last_seen > FORGET_AFTER_SEC:
                continue
            age = now - rec.first_seen
            if age < min_age_sec:
                continue
            peak = max(u for _t, u in rec.history)
            eaten = max(0.0, (peak - rec.usd) / peak * 100.0) if peak > 0 else 0.0
            if hide_eroded_percent > 0 and eaten >= hide_eroded_percent:
                continue
            t0, u0 = rec.history[0]
            eta = None
            if rec.last_seen > t0 and u0 > rec.usd:
                speed = (u0 - rec.usd) / (rec.last_seen - t0)      # USD per second
                eta = rec.usd / speed if speed > 0 else None
            out.append(Density(
                exchange=rec.exchange, side=rec.side, price=rec.price, usd=rec.usd,
                distance_percent=abs(rec.price - ref_price) / ref_price * 100.0 if ref_price > 0 else 0.0,
                age_sec=age, peak_usd=peak, eaten_percent=eaten, eta_sec=eta,
            ))
        out.sort(key=lambda d: -d.usd)
        return out


# --------------------------------------------------------------------------- formatting

def fmt_usd(value: float) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.2f}M".replace(".00M", "M")
    if value >= 1_000:
        return f"{value / 1_000:.0f}K"
    return f"{value:.0f}"


def fmt_age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}с"
    if seconds < 3600:
        return f"{seconds // 60}м"
    return f"{seconds // 3600}ч{(seconds % 3600) // 60:02d}м"


def density_label(d: Density, exchange_label: str) -> str:
    """'250K $ OKX · 14м · съедено 35%' - the text drawn on the chart."""
    parts = [f"{fmt_usd(d.usd)} $ {exchange_label}", fmt_age(d.age_sec)]
    if d.eaten_percent >= 5:
        parts.append(f"−{d.eaten_percent:.0f}%")
    return " · ".join(parts)


def describe_feed(result: "FeedResult") -> str:
    """One line for the chart: how many exchanges answered, which have no such coin, which failed."""
    if result.waiting:
        return "Плотности: загрузка стаканов..."
    parts = [f"Плотности: ответили {len(result.books)} из {len(result.checked)} бирж"]
    if result.missing:
        parts.append("нет монеты: " + ", ".join(exchange_label(i) for i in result.missing))
    if result.errors:
        parts.append("ошибки: " + "; ".join(f"{exchange_label(i)} ({text})" for i, text in result.errors.items()))
    return ". ".join(parts) + f". Обновлено {time.strftime('%H:%M:%S', time.localtime(result.at))}"


# --------------------------------------------------------------------------- background feed

@dataclass
class FeedResult:
    at: float = 0.0
    ref_price: float = 0.0
    densities: list = field(default_factory=list)
    books: dict = field(default_factory=dict)        # exchange id -> Book (latest)
    errors: dict = field(default_factory=dict)       # exchange id -> text
    missing: list = field(default_factory=list)      # exchange ids that do not list the coin
    checked: list = field(default_factory=list)      # exchange ids asked
    waiting: bool = True


class DensityFeed:
    """Polls the enabled exchanges for one coin while its chart is open and publishes `result`."""

    def __init__(self, symbol: str, hub: ExchangeHub, load_settings: Callable, ref_price: Callable[[], float | None],
                 tracker: DensityTracker | None = None, clock: Callable[[], float] = time.time) -> None:
        self.symbol = symbol
        self.hub = hub
        self.load_settings = load_settings
        self.ref_price = ref_price
        self.tracker = tracker or DensityTracker()
        self.clock = clock
        self.result = FeedResult()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name=f"density-{self.symbol}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def refresh_now(self) -> None:
        self._wake.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as exc:       # the feed must never die silently
                self.result = FeedResult(at=self.clock(), errors={"feed": f"{type(exc).__name__}: {exc}"}, waiting=False)
            settings = self.load_settings()
            self._wake.wait(max(3.0, float(settings.dens_refresh_sec)))
            self._wake.clear()

    def poll_once(self) -> FeedResult:
        s = self.load_settings()
        ids = enabled_ids(s)
        ref = self.ref_price()
        books, errors, missing = self.hub.fetch_all(ids, self.symbol)
        now = self.clock()
        if not ref:     # the chart has no candles yet: use the middle of any book
            mids = [b.mid for b in books.values() if b.mid]
            ref = sorted(mids)[len(mids) // 2] if mids else 0.0
        self.tracker.erosion_window_sec = max(10.0, s.dens_erosion_minutes * 60.0)
        track_min = s.dens_min_usd * TRACK_RATIO
        for exchange_id in ids:
            if exchange_id in books and ref > 0:
                self.tracker.update(now, exchange_id, find_walls(books[exchange_id], ref, track_min, s.dens_max_distance_percent))
            else:
                self.tracker.forget_exchange(exchange_id, now)
        dens = self.tracker.densities(
            now, ref, s.dens_min_usd, min_age_sec=s.dens_min_age_minutes * 60.0,
            hide_eroded_percent=s.dens_hide_eroded_percent,
        ) if ref > 0 else []
        if s.dens_max_lines > 0:
            dens = dens[: s.dens_max_lines]
        self.result = FeedResult(at=now, ref_price=ref, densities=dens, books=books, errors=errors,
                                 missing=missing, checked=ids, waiting=False)
        return self.result
