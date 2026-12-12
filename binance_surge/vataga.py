"""Open a coin's order book in Vataga.terminal (local HTTP API, see Vataga integration doc v1.2).

Request: POST http://localhost:{port}/api/open/{partner_id}/{exchange}/{type}/{symbol}
  exchange = binance, type = F (futures) or S (spot), symbol = BTCUSDT.
Vataga.terminal must be running with Settings > General > "Application integration" turned on,
and the window to control must be linked to "Screener" (right-click window title > Link to window).

Vataga.terminal for macOS runs on the same Mac, so the app talks to it directly on localhost.
"""

from __future__ import annotations

from urllib.parse import quote

import requests

from .settings import APP_NAME, Settings, load_settings

EXCHANGE = "binance"

# Density exchange id -> (exchange name in the Vataga URL, market type). The names other than "binance" are the lower-case
# names of the exchanges in Vataga.terminal's list and are NOT confirmed by the integration doc: if Vataga rejects one,
# the error text shows the URL that was used. Exchanges Vataga.terminal does not have are absent.
VATAGA_MARKETS = {
    "binance_f": ("binance", "F"),
    "binance_s": ("binance", "S"),
    "bybit": ("bybit", "F"),
    "okx": ("okx", "F"),
    "gate": ("gate", "F"),
    "bitget": ("bitget", "F"),
    "kucoin": ("kucoin", "F"),
    "aster": ("aster", "F"),
    "hyperliquid": ("hyperliquid", "F"),
}


def build_api_url(settings: Settings, symbol: str, exchange: str = EXCHANGE, market_type: str | None = None) -> str:
    return (
        f"http://localhost:{settings.vataga_port}/api/open/"
        f"{quote(settings.vataga_partner_id, safe='')}/{exchange}/{(market_type or settings.vataga_type).upper()}/"
        f"{quote(symbol, safe='-_')}"
    )


def open_symbol(symbol: str, settings: Settings | None = None, exchange_id: str | None = None) -> tuple[bool, str]:
    """Ask Vataga.terminal to open `symbol`. Returns (ok, message).
    With `exchange_id` (a density exchange) the order book of THAT exchange is opened, if Vataga has it."""
    settings = settings or load_settings()
    if exchange_id is None:
        url = build_api_url(settings, symbol)
    else:
        market = VATAGA_MARKETS.get(exchange_id)
        if market is None:
            return False, "В Vataga.terminal нет этой биржи, открыть её стакан нельзя."
        url = build_api_url(settings, symbol, market[0], market[1])
    try:
        response = requests.post(url, timeout=3)
    except requests.RequestException as exc:
        return False, (
            f"Vataga.terminal недоступен по адресу localhost:{settings.vataga_port}. "
            f"Запустите терминал и включите Настройки > Общие > Интеграция с приложениями. ({exc.__class__.__name__})"
        )
    if response.status_code != 200:
        return False, f"Vataga.terminal ответил HTTP {response.status_code}: {response.text[:200]}\nЗапрос: {url}"
    return True, response.text
