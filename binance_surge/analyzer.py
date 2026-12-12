"""Applies the user's conditions to the statistics and builds the rows of both windows."""

from __future__ import annotations

from dataclasses import dataclass

from .metrics import Stats
from .settings import Settings


@dataclass
class SurgeRow:
    symbol: str
    volume_ratio: float
    natr_ratio: float
    natr: float
    volume_window: float
    volume_24h: float
    price_change: float
    oi_growth: float | None = None   # open interest growth over the last hour, %


@dataclass
class TopRow:
    symbol: str
    trades: int
    natr: float
    volume_24h: float
    volume_window: float
    price_change: float
    oi_growth: float | None = None   # open interest growth over the OI period, %


def candidate_symbols(settings: Settings, volumes_24h: dict[str, float], symbols: set[str]) -> list[str]:
    """Coins whose 24h volume is high enough for at least one of the two windows."""
    limits = []
    if settings.window1_enabled:
        limits.append(settings.surge_min_volume_usdt)
    if settings.window2_enabled:
        limits.append(settings.top_min_volume_usdt)
    if not limits:      # both windows are switched off
        return []
    limit = min(limits)
    return sorted(s for s in symbols if volumes_24h.get(s, 0.0) > limit)


def build_rows(
    settings: Settings,
    volumes_24h: dict[str, float],
    stats: dict[str, Stats],
    oi_growth: dict[str, float] | None = None,
    truncate_top: bool = True,
) -> tuple[list[SurgeRow], list[TopRow]]:
    """`oi_growth`: symbol -> open interest growth (%). When the OI condition is on (setting > 0) and `oi_growth`
    is None, the OI condition is skipped (used to find the coins whose open interest must be loaded);
    a coin missing from a given dict does not pass the condition."""
    surge_need_oi = settings.surge_min_oi_growth_percent > 0 and oi_growth is not None
    top_need_oi = settings.top_min_oi_growth_percent > 0 and oi_growth is not None
    surge: list[SurgeRow] = []
    top: list[TopRow] = []
    for symbol, st in stats.items():
        volume_24h = volumes_24h.get(symbol, 0.0)

        if (
            settings.window1_enabled
            and volume_24h > settings.surge_min_volume_usdt
            and st.natr_window >= settings.surge_min_natr
            and st.volume_ratio > settings.surge_volume_ratio
            and st.natr_ratio > settings.surge_natr_ratio
            and (
                not surge_need_oi
                or (symbol in oi_growth and oi_growth[symbol] >= settings.surge_min_oi_growth_percent)
            )
        ):
            surge.append(
                SurgeRow(
                    symbol, st.volume_ratio, st.natr_ratio, st.natr_window, st.volume_window, volume_24h,
                    st.price_change, (oi_growth or {}).get(symbol),
                )
            )

        if (
            settings.window2_enabled
            and volume_24h > settings.top_min_volume_usdt
            and st.trades_window >= settings.top_min_trades
            and st.natr_window >= settings.top_min_natr
            and (
                not top_need_oi
                or (symbol in oi_growth and oi_growth[symbol] >= settings.top_min_oi_growth_percent)
            )
        ):
            top.append(
                TopRow(
                    symbol, st.trades_window, st.natr_window, volume_24h, st.volume_window, st.price_change,
                    (oi_growth or {}).get(symbol),
                )
            )

    surge.sort(key=lambda r: r.volume_ratio, reverse=True)
    top.sort(key=lambda r: r.trades, reverse=True)
    return surge, (top[: max(1, settings.top_count)] if truncate_top else top)
