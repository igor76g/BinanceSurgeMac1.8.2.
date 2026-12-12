"""PUBLIC order-book clients (no API keys) for the exchanges that are searched for big orders ("densities").

Every exchange is a small method of `ExchangeHub` that returns a `Book`: bids and asks as (price, quantity in coins),
with the PRICE converted to the units of the Binance symbol (so "1000PEPEUSDT" and "PEPE" on another exchange line up).
Only the standard library and `requests` are used. The HTTP layer can be replaced (tests use a fake one).

Limits of public data, important for the user:
  * Hyperliquid gives only 20 levels per side, Upbit 15, Coinbase 50 (level 2), so only walls close to the price are seen.
  * No exchange publishes the time an order was placed: "age" is the time since THIS app first saw the wall.
"""

from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

import requests

TIMEOUT = (6, 12)  # (connect, read) seconds
USER_AGENT = "Mozilla/5.0 (BinanceSurgeMonitor)"
LISTING_CACHE_SEC = 3600       # lists of instruments / contract sizes
MISSING_CACHE_SEC = 600        # a coin that an exchange does not list is not asked again for this long


class NotListed(Exception):
    """The exchange has no such coin (or the request for it was rejected as invalid)."""


class ExchangeError(Exception):
    """Temporary problem: network error, rate limit, bad answer."""


@dataclass
class Book:
    exchange: str
    symbol: str
    bids: list = field(default_factory=list)    # [(price, qty)] best (highest) price first
    asks: list = field(default_factory=list)    # [(price, qty)] best (lowest) price first
    fetched_at: float = 0.0

    @property
    def mid(self) -> float | None:
        if self.bids and self.asks:
            return (self.bids[0][0] + self.asks[0][0]) / 2.0
        if self.bids:
            return self.bids[0][0]
        if self.asks:
            return self.asks[0][0]
        return None


@dataclass(frozen=True)
class ExchangeInfo:
    id: str
    label: str                      # short name shown on the chart
    market: str                     # what is searched there
    url: Callable[[str, str], str]  # (base coin, binance symbol) -> page of the market on the exchange site
    default_on: bool = True


# --------------------------------------------------------------------------- helpers

def base_of(symbol: str) -> str:
    """BTCUSDT -> BTC."""
    return symbol[:-4] if symbol.endswith("USDT") else symbol


_SCALE_RE = re.compile(r"^(1000000|100000|10000|1000|1M)(.+)$")


def scale_candidates(base: str) -> list[tuple[str, float]]:
    """Names to try on an exchange: the same name, and the name without the 1000x / 1M prefix with its price factor.
    1000PEPE -> [("1000PEPE", 1), ("PEPE", 1000)]: the price there is 1000 times lower than on Binance."""
    out = [(base, 1.0)]
    m = _SCALE_RE.match(base)
    if m:
        factor = 1_000_000.0 if m.group(1) == "1M" else float(m.group(1))
        out.append((m.group(2), factor))
    return out


def parse_levels(rows, price_factor: float = 1.0, qty_factor: float = 1.0) -> list[tuple[float, float]]:
    """[[price, qty, ...], ...] or [{"p":..., "s":...}, ...] -> [(price * price_factor, qty * qty_factor)]."""
    out = []
    for row in rows or []:
        try:
            if isinstance(row, dict):
                price = float(row.get("p", row.get("px", row.get("price"))))
                qty = float(row.get("s", row.get("sz", row.get("size", row.get("q")))))
            else:
                price, qty = float(row[0]), float(row[1])
        except (TypeError, ValueError, KeyError, IndexError):
            continue
        if price > 0 and qty > 0:
            out.append((price * price_factor, qty * qty_factor))
    return out


def sorted_book(exchange: str, symbol: str, bids, asks, now: float | None = None) -> Book:
    return Book(
        exchange=exchange,
        symbol=symbol,
        bids=sorted(bids, key=lambda lv: -lv[0]),
        asks=sorted(asks, key=lambda lv: lv[0]),
        fetched_at=time.time() if now is None else now,
    )


def default_http(url: str, params: dict | None = None, body: dict | None = None) -> tuple[int, Any]:
    """GET (or POST with a JSON body) -> (HTTP status, parsed JSON or None)."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    try:
        if body is not None:
            response = requests.post(url, json=body, params=params, headers=headers, timeout=TIMEOUT)
        else:
            response = requests.get(url, params=params, headers=headers, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise ExchangeError(f"нет связи ({type(exc).__name__})") from exc
    try:
        data = response.json()
    except ValueError:
        data = None
    return response.status_code, data


# --------------------------------------------------------------------------- exchange pages

def _kraken_name(base: str) -> str:
    return {"BTC": "XBT", "DOGE": "XDG"}.get(base, base)


EXCHANGES: list[ExchangeInfo] = [
    ExchangeInfo("binance_f", "Binance F", "фьючерсы USDT-M",
                 lambda b, s: f"https://www.binance.com/en/futures/{s}"),
    ExchangeInfo("binance_s", "Binance S", "спот USDT",
                 lambda b, s: f"https://www.binance.com/en/trade/{b}_USDT"),
    ExchangeInfo("bybit", "Bybit", "фьючерсы USDT",
                 lambda b, s: f"https://www.bybit.com/trade/usdt/{b}USDT"),
    ExchangeInfo("okx", "OKX", "бессрочные USDT",
                 lambda b, s: f"https://www.okx.com/trade-swap/{b.lower()}-usdt-swap"),
    ExchangeInfo("gate", "Gate", "фьючерсы USDT",
                 lambda b, s: f"https://www.gate.io/futures/USDT/{b}_USDT"),
    ExchangeInfo("bitget", "Bitget", "фьючерсы USDT",
                 lambda b, s: f"https://www.bitget.com/futures/usdt/{b}USDT"),
    ExchangeInfo("hyperliquid", "Hyperliquid", "бессрочные (20 уровней)",
                 lambda b, s: f"https://app.hyperliquid.xyz/trade/{b}"),
    ExchangeInfo("kucoin", "KuCoin", "фьючерсы USDT",
                 lambda b, s: f"https://www.kucoin.com/futures/trade/{'XBT' if b == 'BTC' else b}USDTM"),
    ExchangeInfo("aster", "Aster", "фьючерсы USDT",
                 lambda b, s: f"https://www.asterdex.com/en/futures/v1/{b}USDT"),
    ExchangeInfo("bingx", "BingX", "бессрочные USDT",
                 lambda b, s: f"https://bingx.com/en/perpetual/{b}-USDT"),
    ExchangeInfo("upbit", "Upbit", "спот KRW (15 уровней)",
                 lambda b, s: f"https://upbit.com/exchange?code=CRIX.UPBIT.KRW-{b}"),
    ExchangeInfo("binance_alpha", "Binance Alpha", "Alpha-токены, спот",
                 lambda b, s: "https://www.binance.com/en/alpha"),
    ExchangeInfo("coinbase", "Coinbase", "спот USD (50 уровней)",
                 lambda b, s: f"https://www.coinbase.com/advanced-trade/spot/{b}-USD"),
    ExchangeInfo("kraken", "Kraken", "спот USD/USDT",
                 lambda b, s: f"https://pro.kraken.com/app/trade/{b.lower()}-usd"),
]
EXCHANGE_BY_ID = {e.id: e for e in EXCHANGES}


def exchange_label(exchange_id: str) -> str:
    info = EXCHANGE_BY_ID.get(exchange_id)
    return info.label if info else exchange_id


def exchange_url(exchange_id: str, symbol: str) -> str:
    info = EXCHANGE_BY_ID.get(exchange_id)
    return info.url(base_of(symbol), symbol) if info else ""


def enabled_ids(settings) -> list[str]:
    """Exchanges switched on in Settings (attribute `dens_ex_<id>`)."""
    return [e.id for e in EXCHANGES if getattr(settings, f"dens_ex_{e.id}", e.default_on)]


# --------------------------------------------------------------------------- the hub

class ExchangeHub:
    """Fetches the order book of one coin from any of the exchanges. Thread-safe."""

    def __init__(self, http: Callable | None = None, clock: Callable[[], float] = time.time) -> None:
        self._http = http or default_http
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, Any]] = {}
        self._missing: dict[tuple[str, str], tuple[float, str]] = {}

    # ---- public

    def fetch(self, exchange_id: str, symbol: str) -> Book:
        """Order book of `symbol` (a Binance USDT symbol) on one exchange. Raises NotListed / ExchangeError."""
        now = self._clock()
        with self._lock:
            known = self._missing.get((exchange_id, symbol))
        if known and now - known[0] < MISSING_CACHE_SEC:
            raise NotListed(known[1])
        method = getattr(self, f"_fetch_{exchange_id}", None)
        if method is None:
            raise ExchangeError(f"неизвестная биржа {exchange_id}")
        try:
            bids, asks = method(base_of(symbol), symbol)
        except NotListed as exc:
            with self._lock:
                self._missing[(exchange_id, symbol)] = (now, str(exc))
            raise
        return sorted_book(exchange_id, symbol, bids, asks, now=self._clock())

    def fetch_all(self, exchange_ids: list[str], symbol: str) -> tuple[dict[str, Book], dict[str, str], list[str]]:
        """-> (books, errors {id: text}, not_listed [id]); the exchanges are asked in parallel."""
        books: dict[str, Book] = {}
        errors: dict[str, str] = {}
        missing: list[str] = []
        if not exchange_ids:
            return books, errors, missing

        def one(exchange_id: str):
            try:
                return exchange_id, self.fetch(exchange_id, symbol), None
            except NotListed as exc:
                return exchange_id, None, ("missing", str(exc))
            except ExchangeError as exc:
                return exchange_id, None, ("error", str(exc))
            except Exception as exc:  # a bad answer of one exchange must never break the others
                return exchange_id, None, ("error", f"{type(exc).__name__}: {exc}")

        with ThreadPoolExecutor(max_workers=min(len(exchange_ids), 14)) as pool:
            for exchange_id, book, problem in pool.map(one, exchange_ids):
                if book is not None:
                    books[exchange_id] = book
                elif problem[0] == "missing":
                    missing.append(exchange_id)
                else:
                    errors[exchange_id] = problem[1]
        return books, errors, missing

    # ---- helpers

    def _get(self, url: str, params: dict | None = None, body: dict | None = None) -> tuple[int, Any]:
        status, data = self._http(url, params, body)
        if status in (418, 429):
            raise ExchangeError("лимит запросов биржи")
        if status >= 500:
            raise ExchangeError(f"ошибка сервера HTTP {status}")
        return status, data

    def _cached(self, key: str, loader: Callable[[], Any]) -> Any:
        now = self._clock()
        with self._lock:
            hit = self._cache.get(key)
        if hit and now - hit[0] < LISTING_CACHE_SEC:
            return hit[1]
        value = loader()
        with self._lock:
            self._cache[key] = (now, value)
        return value

    def _first_listed(self, base: str, attempt: Callable[[str, float], Any], exact_only: bool = False):
        """Try the exchange's name candidates for the coin; the first one that exists wins."""
        candidates = scale_candidates(base)[:1] if exact_only else scale_candidates(base)
        reason = "монеты нет на бирже"
        for name, factor in candidates:
            try:
                return attempt(name, factor)
            except NotListed as exc:
                reason = str(exc) or reason
        raise NotListed(reason)

    def _binance_like(self, base_url: str, path: str, symbol_name: str, limit: int, factor: float):
        status, data = self._get(base_url + path, {"symbol": symbol_name, "limit": limit})
        if status in (400, 404):
            raise NotListed("монеты нет на бирже")
        if status != 200 or not isinstance(data, dict) or "bids" not in data:
            raise ExchangeError(f"неожиданный ответ (HTTP {status})")
        return parse_levels(data["bids"], factor), parse_levels(data["asks"], factor)

    # ---- Binance / Aster (the same API)

    def _fetch_binance_f(self, base: str, symbol: str):
        return self._binance_like("https://fapi.binance.com", "/fapi/v1/depth", symbol, 1000, 1.0)

    def _fetch_aster(self, base: str, symbol: str):
        return self._first_listed(base, lambda n, f: self._binance_like(
            "https://fapi.asterdex.com", "/fapi/v1/depth", f"{n}USDT", 1000, f))

    def _fetch_binance_s(self, base: str, symbol: str):
        return self._first_listed(base, lambda n, f: self._binance_like(
            "https://api.binance.com", "/api/v3/depth", f"{n}USDT", 1000, f))

    # ---- Bybit

    def _fetch_bybit(self, base: str, symbol: str):
        def attempt(name: str, factor: float):
            status, data = self._get("https://api.bybit.com/v5/market/orderbook",
                                     {"category": "linear", "symbol": f"{name}USDT", "limit": 500})
            if not isinstance(data, dict):
                raise ExchangeError(f"неожиданный ответ (HTTP {status})")
            code = data.get("retCode")
            if code in (10006, 10018):
                raise ExchangeError("лимит запросов биржи")
            if code != 0:
                raise NotListed(str(data.get("retMsg") or "монеты нет на бирже"))
            result = data.get("result") or {}
            return parse_levels(result.get("b"), factor), parse_levels(result.get("a"), factor)
        return self._first_listed(base, attempt)

    # ---- OKX (sizes are in contracts: ctVal coins each)

    def _okx_contracts(self) -> dict[str, float]:
        def load():
            status, data = self._get("https://www.okx.com/api/v5/public/instruments", {"instType": "SWAP"})
            rows = (data or {}).get("data") if isinstance(data, dict) else None
            if not rows:
                raise ExchangeError(f"не получен список контрактов (HTTP {status})")
            out = {}
            for row in rows:
                try:
                    if row.get("instId", "").endswith("-USDT-SWAP"):
                        out[row["instId"]] = float(row["ctVal"])
                except (KeyError, TypeError, ValueError):
                    continue
            return out
        return self._cached("okx_contracts", load)

    def _fetch_okx(self, base: str, symbol: str):
        contracts = self._okx_contracts()

        def attempt(name: str, factor: float):
            inst = f"{name}-USDT-SWAP"
            if inst not in contracts:
                raise NotListed("контракта нет на бирже")
            status, data = self._get("https://www.okx.com/api/v5/market/books", {"instId": inst, "sz": 400})
            rows = (data or {}).get("data") if isinstance(data, dict) else None
            if not rows:
                raise ExchangeError(f"неожиданный ответ (HTTP {status})")
            ct = contracts[inst]
            return parse_levels(rows[0].get("bids"), factor, ct), parse_levels(rows[0].get("asks"), factor, ct)
        return self._first_listed(base, attempt)

    # ---- Gate (sizes are in contracts: quanto_multiplier coins each)

    def _gate_contracts(self) -> dict[str, float]:
        def load():
            status, data = self._get("https://api.gateio.ws/api/v4/futures/usdt/contracts")
            if not isinstance(data, list):
                raise ExchangeError(f"не получен список контрактов (HTTP {status})")
            out = {}
            for row in data:
                try:
                    out[row["name"]] = float(row.get("quanto_multiplier") or 1.0)
                except (KeyError, TypeError, ValueError):
                    continue
            return out
        return self._cached("gate_contracts", load)

    def _fetch_gate(self, base: str, symbol: str):
        contracts = self._gate_contracts()

        def attempt(name: str, factor: float):
            contract = f"{name}_USDT"
            if contract not in contracts:
                raise NotListed("контракта нет на бирже")
            data = None
            for limit in (100, 50, 20):       # the maximum depth differs between API versions: step down on a 400
                status, data = self._get("https://api.gateio.ws/api/v4/futures/usdt/order_book",
                                         {"contract": contract, "limit": limit})
                if status == 200:
                    break
            else:
                raise ExchangeError(f"Gate отклонил запрос (HTTP {status})")
            if not isinstance(data, dict) or "bids" not in data:
                raise ExchangeError("неожиданный ответ")
            mult = contracts[contract]
            return parse_levels(data["bids"], factor, mult), parse_levels(data["asks"], factor, mult)
        return self._first_listed(base, attempt)

    # ---- Bitget

    def _fetch_bitget(self, base: str, symbol: str):
        def attempt(name: str, factor: float):
            data = None
            for limit in ("max", "50"):
                status, data = self._get("https://api.bitget.com/api/v2/mix/market/merge-depth",
                                         {"productType": "USDT-FUTURES", "symbol": f"{name}USDT", "limit": limit})
                if isinstance(data, dict) and data.get("code") == "00000":
                    break
            else:
                text = str((data or {}).get("msg") if isinstance(data, dict) else f"HTTP {status}")
                raise NotListed(text or "монеты нет на бирже")
            payload = data.get("data") or {}
            return parse_levels(payload.get("bids"), factor), parse_levels(payload.get("asks"), factor)
        return self._first_listed(base, attempt)

    # ---- Hyperliquid (20 levels per side)

    def _hyperliquid_coins(self) -> set[str]:
        def load():
            status, data = self._get("https://api.hyperliquid.xyz/info", body={"type": "meta"})
            universe = (data or {}).get("universe") if isinstance(data, dict) else None
            if not universe:
                raise ExchangeError(f"не получен список монет (HTTP {status})")
            return {u.get("name") for u in universe if isinstance(u, dict)}
        return self._cached("hyperliquid_coins", load)

    def _fetch_hyperliquid(self, base: str, symbol: str):
        coins = self._hyperliquid_coins()
        candidates = [(base, 1.0)]
        for name, factor in scale_candidates(base)[1:]:
            if factor == 1000.0:
                candidates.append(("k" + name, factor))     # kPEPE = 1000 PEPE
            candidates.append((name, factor))
        reason = "монеты нет на бирже"
        for name, factor in candidates:
            if name not in coins:
                continue
            status, data = self._get("https://api.hyperliquid.xyz/info", body={"type": "l2Book", "coin": name})
            levels = (data or {}).get("levels") if isinstance(data, dict) else None
            if not levels or len(levels) < 2:
                raise ExchangeError(f"неожиданный ответ (HTTP {status})")
            return parse_levels(levels[0], factor), parse_levels(levels[1], factor)
        raise NotListed(reason)

    # ---- KuCoin futures (sizes are in lots: `multiplier` coins each)

    def _kucoin_contracts(self) -> dict[str, float]:
        def load():
            status, data = self._get("https://api-futures.kucoin.com/api/v1/contracts/active")
            rows = (data or {}).get("data") if isinstance(data, dict) else None
            if not rows:
                raise ExchangeError(f"не получен список контрактов (HTTP {status})")
            out = {}
            for row in rows:
                try:
                    if row.get("quoteCurrency") == "USDT" and not row.get("isInverse"):
                        out[row["symbol"]] = float(row.get("multiplier") or 1.0)
                except (KeyError, TypeError, ValueError):
                    continue
            return out
        return self._cached("kucoin_contracts", load)

    def _fetch_kucoin(self, base: str, symbol: str):
        contracts = self._kucoin_contracts()

        def attempt(name: str, factor: float):
            contract = f"{'XBT' if name == 'BTC' else name}USDTM"
            if contract not in contracts:
                raise NotListed("контракта нет на бирже")
            status, data = self._get("https://api-futures.kucoin.com/api/v1/level2/depth100", {"symbol": contract})
            payload = (data or {}).get("data") if isinstance(data, dict) else None
            if not payload:
                raise ExchangeError(f"неожиданный ответ (HTTP {status})")
            mult = contracts[contract]
            return parse_levels(payload.get("bids"), factor, mult), parse_levels(payload.get("asks"), factor, mult)
        return self._first_listed(base, attempt)

    # ---- BingX

    def _fetch_bingx(self, base: str, symbol: str):
        def attempt(name: str, factor: float):
            status, data = self._get("https://open-api.bingx.com/openApi/swap/v2/quote/depth",
                                     {"symbol": f"{name}-USDT", "limit": 1000})
            if not isinstance(data, dict):
                raise ExchangeError(f"неожиданный ответ (HTTP {status})")
            if data.get("code") not in (0, "0"):
                raise NotListed(str(data.get("msg") or "монеты нет на бирже"))
            payload = data.get("data") or {}
            return parse_levels(payload.get("bids"), factor), parse_levels(payload.get("asks"), factor)
        return self._first_listed(base, attempt)

    # ---- Upbit (KRW market: prices are converted to USDT with the KRW-USDT rate)

    def _upbit_markets(self) -> set[str]:
        def load():
            status, data = self._get("https://api.upbit.com/v1/market/all")
            if not isinstance(data, list):
                raise ExchangeError(f"не получен список рынков (HTTP {status})")
            return {row.get("market") for row in data if isinstance(row, dict)}
        return self._cached("upbit_markets", load)

    def _upbit_rate(self) -> float:
        now = self._clock()
        with self._lock:
            hit = self._cache.get("upbit_rate")
        if hit and now - hit[0] < 60:
            return hit[1]
        status, data = self._get("https://api.upbit.com/v1/ticker", {"markets": "KRW-USDT"})
        try:
            rate = float(data[0]["trade_price"])
        except (TypeError, KeyError, IndexError, ValueError):
            raise ExchangeError("не получен курс KRW/USDT")
        if rate <= 0:
            raise ExchangeError("не получен курс KRW/USDT")
        with self._lock:
            self._cache["upbit_rate"] = (now, rate)
        return rate

    def _fetch_upbit(self, base: str, symbol: str):
        markets = self._upbit_markets()

        def attempt(name: str, factor: float):
            market = f"KRW-{name}"
            if market not in markets:
                raise NotListed("рынка нет на бирже")
            status, data = self._get("https://api.upbit.com/v1/orderbook", {"markets": market})
            try:
                units = data[0]["orderbook_units"]
            except (TypeError, KeyError, IndexError):
                raise ExchangeError(f"неожиданный ответ (HTTP {status})")
            k = factor / self._upbit_rate()
            bids = parse_levels([(u["bid_price"], u["bid_size"]) for u in units], k)
            asks = parse_levels([(u["ask_price"], u["ask_size"]) for u in units], k)
            return bids, asks
        return self._first_listed(base, attempt)

    # ---- Binance Alpha

    def _alpha_ids(self) -> dict[str, str]:
        def load():
            status, data = self._get(
                "https://www.binance.com/bapi/defi/v1/public/wallet-direct/buw/wallet/cex/alpha/all/token/list")
            rows = (data or {}).get("data") if isinstance(data, dict) else None
            if not rows:
                raise ExchangeError(f"не получен список токенов (HTTP {status})")
            best: dict[str, tuple[float, str]] = {}
            for row in rows:
                try:
                    sym, alpha_id = str(row["symbol"]).upper(), row["alphaId"]
                    volume = float(row.get("volume24h") or 0.0)
                except (KeyError, TypeError, ValueError):
                    continue
                if sym not in best or volume > best[sym][0]:   # several tokens can share a ticker: take the most traded
                    best[sym] = (volume, alpha_id)
            return {sym: v[1] for sym, v in best.items()}
        return self._cached("alpha_ids", load)

    def _fetch_binance_alpha(self, base: str, symbol: str):
        ids = self._alpha_ids()

        def attempt(name: str, factor: float):
            alpha_id = ids.get(name.upper())
            if not alpha_id:
                raise NotListed("токена нет в Binance Alpha")
            status, data = self._get("https://www.binance.com/bapi/defi/v1/public/alpha-trade/fullDepth",
                                     {"symbol": f"{alpha_id}USDT", "limit": 500})
            payload = (data or {}).get("data") if isinstance(data, dict) else None
            if not payload or "bids" not in payload:
                raise ExchangeError(f"неожиданный ответ (HTTP {status})")
            return parse_levels(payload["bids"], factor), parse_levels(payload["asks"], factor)
        return self._first_listed(base, attempt)

    # ---- Coinbase (level 2: 50 aggregated levels per side)

    def _fetch_coinbase(self, base: str, symbol: str):
        def attempt(name: str, factor: float):
            for quote in ("USD", "USDT"):
                status, data = self._get(f"https://api.exchange.coinbase.com/products/{name}-{quote}/book",
                                         {"level": 2})
                if status in (400, 404):
                    continue
                if not isinstance(data, dict) or "bids" not in data:
                    raise ExchangeError(f"неожиданный ответ (HTTP {status})")
                return parse_levels(data["bids"], factor), parse_levels(data["asks"], factor)
            raise NotListed("пары нет на бирже")
        return self._first_listed(base, attempt)

    # ---- Kraken spot

    def _fetch_kraken(self, base: str, symbol: str):
        def attempt(name: str, factor: float):
            for quote in ("USD", "USDT"):
                status, data = self._get("https://api.kraken.com/0/public/Depth",
                                         {"pair": f"{_kraken_name(name)}{quote}", "count": 500})
                if not isinstance(data, dict):
                    raise ExchangeError(f"неожиданный ответ (HTTP {status})")
                errors = data.get("error") or []
                if errors:
                    if any("Unknown asset pair" in str(e) for e in errors):
                        continue
                    raise ExchangeError(str(errors[0]))
                result = data.get("result") or {}
                book = next(iter(result.values()), None)
                if not isinstance(book, dict):
                    raise ExchangeError("пустой ответ")
                return parse_levels(book.get("bids"), factor), parse_levels(book.get("asks"), factor)
            raise NotListed("пары нет на бирже")
        return self._first_listed(base, attempt)
