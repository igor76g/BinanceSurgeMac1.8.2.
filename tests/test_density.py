import unittest

from binance_surge import density as dn
from binance_surge import exchanges as ex
from binance_surge.chart import build_scene
from binance_surge.binance_api import Candle
from binance_surge.settings import Settings


class FakeHttp:
    """Answers by URL fragment: routes = {fragment: callable(params, body) -> (status, data)}; records calls."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, params=None, body=None):
        self.calls.append((url, params, body))
        for fragment, handler in self.routes.items():
            if fragment in url:
                return handler(params or {}, body)
        return 404, None


def hub_with(routes, clock=None):
    http = FakeHttp(routes)
    return ex.ExchangeHub(http=http, clock=clock or (lambda: 1000.0)), http


class HelpersTest(unittest.TestCase):
    def test_base_and_scale_candidates(self):
        self.assertEqual(ex.base_of("BTCUSDT"), "BTC")
        self.assertEqual(ex.scale_candidates("BTC"), [("BTC", 1.0)])
        self.assertEqual(ex.scale_candidates("1000PEPE"), [("1000PEPE", 1.0), ("PEPE", 1000.0)])
        self.assertEqual(ex.scale_candidates("1MBABYDOGE"), [("1MBABYDOGE", 1.0), ("BABYDOGE", 1_000_000.0)])

    def test_parse_levels_variants(self):
        self.assertEqual(ex.parse_levels([["2", "3", "0", "1"]], 2.0, 10.0), [(4.0, 30.0)])
        self.assertEqual(ex.parse_levels([{"p": "5", "s": 7}]), [(5.0, 7.0)])
        self.assertEqual(ex.parse_levels([{"px": "5", "sz": "7", "n": 1}]), [(5.0, 7.0)])
        self.assertEqual(ex.parse_levels([["x", "1"], ["1", "0"], None]), [])

    def test_every_exchange_has_a_fetcher_url_and_setting(self):
        hub = ex.ExchangeHub(http=lambda *a, **k: (404, None))
        settings = Settings()
        self.assertEqual(len(ex.EXCHANGES), 14)
        for info in ex.EXCHANGES:
            self.assertTrue(hasattr(hub, f"_fetch_{info.id}"), info.id)
            self.assertTrue(hasattr(settings, f"dens_ex_{info.id}"), info.id)
            self.assertTrue(ex.exchange_url(info.id, "BTCUSDT").startswith("https://"), info.id)
        self.assertEqual(set(ex.enabled_ids(settings)), {e.id for e in ex.EXCHANGES})
        settings.dens_ex_okx = False
        self.assertNotIn("okx", ex.enabled_ids(settings))


class ExchangeParsingTest(unittest.TestCase):
    def test_binance_futures(self):
        hub, http = hub_with({"fapi.binance.com": lambda p, b: (200, {"bids": [["99", "2"], ["98", "1"]], "asks": [["101", "3"]]})})
        book = hub.fetch("binance_f", "BTCUSDT")
        self.assertEqual(book.bids, [(99.0, 2.0), (98.0, 1.0)])
        self.assertEqual(book.asks, [(101.0, 3.0)])
        self.assertEqual(http.calls[0][1]["symbol"], "BTCUSDT")

    def test_unknown_symbol_is_remembered_for_a_while(self):
        now = [1000.0]
        hub, http = hub_with({"fapi.binance.com": lambda p, b: (400, {"code": -1121})}, clock=lambda: now[0])
        with self.assertRaises(ex.NotListed):
            hub.fetch("binance_f", "XYZUSDT")
        with self.assertRaises(ex.NotListed):
            hub.fetch("binance_f", "XYZUSDT")
        self.assertEqual(len(http.calls), 1)                 # the second answer came from the memory
        now[0] += ex.MISSING_CACHE_SEC + 1
        with self.assertRaises(ex.NotListed):
            hub.fetch("binance_f", "XYZUSDT")
        self.assertEqual(len(http.calls), 2)

    def test_rate_limit_and_server_errors_are_not_remembered(self):
        hub, http = hub_with({"fapi.binance.com": lambda p, b: (429, None)})
        with self.assertRaises(ex.ExchangeError):
            hub.fetch("binance_f", "BTCUSDT")
        with self.assertRaises(ex.ExchangeError):
            hub.fetch("binance_f", "BTCUSDT")
        self.assertEqual(len(http.calls), 2)

    def test_bybit(self):
        hub, _ = hub_with({"bybit.com": lambda p, b: (200, {"retCode": 0, "result": {"b": [["10", "5"]], "a": [["11", "4"]]}})})
        book = hub.fetch("bybit", "ABCUSDT")
        self.assertEqual((book.bids, book.asks), ([(10.0, 5.0)], [(11.0, 4.0)]))
        hub, _ = hub_with({"bybit.com": lambda p, b: (200, {"retCode": 10001, "retMsg": "params error"})})
        with self.assertRaises(ex.NotListed):
            hub.fetch("bybit", "ABCUSDT")

    def test_okx_converts_contracts_to_coins(self):
        routes = {
            "public/instruments": lambda p, b: (200, {"data": [{"instId": "BTC-USDT-SWAP", "ctVal": "0.01"},
                                                                {"instId": "BTC-USD-SWAP", "ctVal": "100"}]}),
            "market/books": lambda p, b: (200, {"data": [{"bids": [["100", "300", "0", "4"]], "asks": [["101", "200", "0", "2"]]}]}),
        }
        hub, http = hub_with(routes)
        book = hub.fetch("okx", "BTCUSDT")
        self.assertEqual(book.bids, [(100.0, 3.0)])            # 300 contracts x 0.01 BTC
        self.assertEqual(book.asks, [(101.0, 2.0)])
        self.assertEqual(http.calls[-1][1]["instId"], "BTC-USDT-SWAP")
        with self.assertRaises(ex.NotListed):
            hub.fetch("okx", "ZZZUSDT")

    def test_gate_uses_quanto_multiplier(self):
        routes = {
            "futures/usdt/contracts": lambda p, b: (200, [{"name": "ETH_USDT", "quanto_multiplier": "0.1"}]),
            "futures/usdt/order_book": lambda p, b: (200, {"asks": [{"p": "2001", "s": 50}], "bids": [{"p": "2000", "s": 100}]}),
        }
        hub, _ = hub_with(routes)
        book = hub.fetch("gate", "ETHUSDT")
        self.assertEqual(book.bids, [(2000.0, 10.0)])
        self.assertEqual(book.asks, [(2001.0, 5.0)])

    def test_gate_steps_the_limit_down_on_error(self):
        seen = []

        def order_book(p, b):
            seen.append(p["limit"])
            return (400, None) if p["limit"] > 50 else (200, {"asks": [{"p": "1", "s": 1}], "bids": [{"p": "1", "s": 1}]})
        hub, _ = hub_with({"contracts": lambda p, b: (200, [{"name": "A_USDT", "quanto_multiplier": "1"}]),
                           "order_book": order_book})
        hub.fetch("gate", "AUSDT")
        self.assertEqual(seen, [100, 50])

    def test_bitget(self):
        hub, http = hub_with({"merge-depth": lambda p, b: (200, {"code": "00000", "data": {"asks": [["5", "2"]], "bids": [["4", "3"]]}})})
        book = hub.fetch("bitget", "ABCUSDT")
        self.assertEqual((book.bids, book.asks), ([(4.0, 3.0)], [(5.0, 2.0)]))
        self.assertEqual(http.calls[0][1]["productType"], "USDT-FUTURES")

    def test_hyperliquid_uses_post_and_k_prefix(self):
        def info(p, body):
            if body["type"] == "meta":
                return 200, {"universe": [{"name": "BTC"}, {"name": "kPEPE"}]}
            return 200, {"levels": [[{"px": "0.0123", "sz": "1000", "n": 3}], [{"px": "0.0124", "sz": "500", "n": 1}]]}
        hub, http = hub_with({"hyperliquid": info})
        book = hub.fetch("hyperliquid", "1000PEPEUSDT")
        self.assertEqual(http.calls[-1][2], {"type": "l2Book", "coin": "kPEPE"})
        self.assertAlmostEqual(book.bids[0][0], 12.3)           # kPEPE price x 1000 = Binance 1000PEPE price
        self.assertEqual(book.asks[0][1], 500.0)

    def test_kucoin_lots_and_btc_name(self):
        routes = {
            "contracts/active": lambda p, b: (200, {"data": [{"symbol": "XBTUSDTM", "multiplier": 0.001, "quoteCurrency": "USDT", "isInverse": False}]}),
            "level2/depth100": lambda p, b: (200, {"data": {"bids": [[66968, 2000]], "asks": [[66969.1, 1000]]}}),
        }
        hub, http = hub_with(routes)
        book = hub.fetch("kucoin", "BTCUSDT")
        self.assertEqual(http.calls[-1][1]["symbol"], "XBTUSDTM")
        self.assertEqual(book.bids, [(66968.0, 2.0)])

    def test_bingx_sorts_asks(self):
        hub, _ = hub_with({"bingx": lambda p, b: (200, {"code": 0, "data": {"bids": [["9", "1"], ["10", "1"]], "asks": [["13", "1"], ["12", "1"]]}})})
        book = hub.fetch("bingx", "ABCUSDT")
        self.assertEqual([p for p, _q in book.bids], [10.0, 9.0])
        self.assertEqual([p for p, _q in book.asks], [12.0, 13.0])

    def test_upbit_converts_krw_to_usdt(self):
        routes = {
            "market/all": lambda p, b: (200, [{"market": "KRW-BTC"}, {"market": "KRW-USDT"}]),
            "v1/ticker": lambda p, b: (200, [{"trade_price": 1400.0}]),
            "v1/orderbook": lambda p, b: (200, [{"orderbook_units": [{"ask_price": 140_000_000, "bid_price": 139_860_000,
                                                                       "ask_size": 0.5, "bid_size": 1.5}]}]),
        }
        hub, _ = hub_with(routes)
        book = hub.fetch("upbit", "BTCUSDT")
        self.assertAlmostEqual(book.asks[0][0], 100_000.0)
        self.assertAlmostEqual(book.bids[0][0], 99_900.0)
        self.assertEqual(book.bids[0][1], 1.5)

    def test_binance_alpha(self):
        routes = {
            "alpha/all/token/list": lambda p, b: (200, {"data": [
                {"symbol": "gorilla", "alphaId": "ALPHA_175", "volume24h": "10"},
                {"symbol": "GORILLA", "alphaId": "ALPHA_999", "volume24h": "99999"}]}),
            "alpha-trade/fullDepth": lambda p, b: (200, {"data": {"bids": [["0.0004", "1000"]], "asks": [["0.0005", "10"]]}}),
        }
        hub, http = hub_with(routes)
        book = hub.fetch("binance_alpha", "GORILLAUSDT")
        self.assertEqual(http.calls[-1][1]["symbol"], "ALPHA_999USDT")   # the most traded token with that ticker
        self.assertEqual(book.bids, [(0.0004, 1000.0)])
        with self.assertRaises(ex.NotListed):
            hub.fetch("binance_alpha", "BTCUSDT")

    def test_coinbase_tries_usd_then_usdt(self):
        hub = ex.ExchangeHub(http=lambda url, p=None, b=None: (404, None) if "-USD/" in url else (200, {"bids": [["7", "2", 1]], "asks": [["8", "1", 1]]}))
        result = hub.fetch("coinbase", "ABCUSDT")
        self.assertEqual(result.bids, [(7.0, 2.0)])

    def test_kraken_names_and_unknown_pair(self):
        seen = []

        def depth(p, b):
            seen.append(p["pair"])
            if p["pair"] == "XBTUSD":
                return 200, {"error": [], "result": {"XXBTZUSD": {"asks": [["101", "1", 1]], "bids": [["100", "2", 1]]}}}
            return 200, {"error": ["EQuery:Unknown asset pair"]}
        hub, _ = hub_with({"kraken.com": depth})
        book = hub.fetch("kraken", "BTCUSDT")
        self.assertEqual(seen, ["XBTUSD"])
        self.assertEqual(book.bids, [(100.0, 2.0)])
        with self.assertRaises(ex.NotListed):
            hub.fetch("kraken", "NOPEUSDT")

    def test_scaled_name_fallback(self):
        # Bybit-like exchange that lists PEPE (not 1000PEPE): price x 1000 matches Binance's 1000PEPE
        def orderbook(p, b):
            if p["symbol"] == "1000PEPEUSDT":
                return 200, {"retCode": 10001}
            return 200, {"retCode": 0, "result": {"b": [["0.00001", "5"]], "a": [["0.0000101", "5"]]}}
        hub, _ = hub_with({"bybit.com": orderbook})
        book = hub.fetch("bybit", "1000PEPEUSDT")
        self.assertAlmostEqual(book.bids[0][0], 0.01)

    def test_fetch_all_separates_books_missing_and_errors(self):
        routes = {
            "fapi.binance.com": lambda p, b: (200, {"bids": [["1", "1"]], "asks": [["2", "1"]]}),
            "bybit.com": lambda p, b: (200, {"retCode": 10001}),
            "fapi.asterdex.com": lambda p, b: (503, None),
        }
        hub, _ = hub_with(routes)
        books, errors, missing = hub.fetch_all(["binance_f", "bybit", "aster"], "ABCUSDT")
        self.assertEqual(list(books), ["binance_f"])
        self.assertEqual(missing, ["bybit"])
        self.assertIn("aster", errors)


def book_of(bids, asks):
    return ex.Book("x", "ABCUSDT", bids=sorted(bids, reverse=True), asks=sorted(asks))


class WallTest(unittest.TestCase):
    def test_find_walls_applies_size_and_distance(self):
        book = book_of([(99.0, 2000.0), (97.0, 3000.0), (80.0, 9000.0)], [(101.0, 1500.0), (101.5, 5.0)])
        walls = dn.find_walls(book, 100.0, 100_000.0, 5.0)
        self.assertEqual({(w.side, w.price) for w in walls}, {("bid", 99.0), ("bid", 97.0), ("ask", 101.0)})
        self.assertAlmostEqual([w for w in walls if w.side == "bid" and w.price == 99.0][0].usd, 198_000.0)
        self.assertFalse([w for w in dn.find_walls(book, 100.0, 100_000.0, 1.5) if w.price == 97.0])

    def test_neighbouring_levels_are_one_wall(self):
        levels = [(100.00, 100.0), (100.01, 100.0), (100.02, 100.0), (105.0, 1.0)]    # within 0.03% = one wall
        walls = dn.find_walls(book_of([], levels), 99.0, 20_000.0, 10.0)
        self.assertEqual(len(walls), 1)
        self.assertAlmostEqual(walls[0].usd, 100 * 100.0 + 100.01 * 100 + 100.02 * 100)
        self.assertEqual(walls[0].levels, 3)

    def test_bad_input(self):
        self.assertEqual(dn.find_walls(book_of([(1, 1)], []), 0.0, 1.0, 5.0), [])
        self.assertEqual(dn.find_walls(book_of([(1, 1)], []), 1.0, 0.0, 5.0), [])


class TrackerTest(unittest.TestCase):
    def wall(self, usd, price=100.0, side="bid"):
        return dn.RawWall(side, price, usd)

    def test_age_counts_from_first_sight_and_survives_small_moves(self):
        t = dn.DensityTracker(300)
        t.update(1000.0, "okx", [self.wall(200_000)])
        t.update(1060.0, "okx", [self.wall(200_000, price=100.02)])
        (d,) = t.densities(1060.0, 100.0, 100_000)
        self.assertEqual(d.age_sec, 60.0)
        self.assertEqual(d.exchange, "okx")

    def test_min_age_filter(self):
        t = dn.DensityTracker(300)
        t.update(1000.0, "okx", [self.wall(200_000)])
        self.assertEqual(t.densities(1010.0, 100.0, 100_000, min_age_sec=120), [])
        t.update(1060.0, "okx", [self.wall(200_000)])
        t.update(1130.0, "okx", [self.wall(200_000)])
        self.assertEqual(len(t.densities(1130.0, 100.0, 100_000, min_age_sec=120)), 1)

    def test_erosion_percent_and_eta(self):
        t = dn.DensityTracker(300)
        t.update(1000.0, "okx", [self.wall(400_000)])
        t.update(1100.0, "okx", [self.wall(300_000)])
        (d,) = t.densities(1100.0, 100.0, 100_000)
        self.assertAlmostEqual(d.eaten_percent, 25.0)
        self.assertAlmostEqual(d.eta_sec, 300.0)               # 100K per 100 s -> 300K gone in 300 s

    def test_growing_wall_is_not_eroding(self):
        t = dn.DensityTracker(300)
        t.update(1000.0, "okx", [self.wall(200_000)])
        t.update(1100.0, "okx", [self.wall(300_000)])
        (d,) = t.densities(1100.0, 100.0, 100_000)
        self.assertEqual((d.eaten_percent, d.eta_sec), (0.0, None))

    def test_erosion_window_forgets_old_peaks(self):
        t = dn.DensityTracker(60)
        t.update(1000.0, "okx", [self.wall(500_000)])
        t.update(1050.0, "okx", [self.wall(200_000)])
        t.update(1100.0, "okx", [self.wall(200_000)])
        (d,) = t.densities(1100.0, 100.0, 100_000)
        self.assertEqual(d.peak_usd, 200_000)                  # the 500K peak is older than 60 s

    def test_hide_eroded(self):
        t = dn.DensityTracker(300)
        t.update(1000.0, "okx", [self.wall(400_000)])
        t.update(1010.0, "okx", [self.wall(150_000)])
        self.assertEqual(t.densities(1010.0, 100.0, 100_000, hide_eroded_percent=50), [])
        self.assertEqual(len(t.densities(1010.0, 100.0, 100_000, hide_eroded_percent=70)), 1)

    def test_below_display_size_is_tracked_but_not_shown(self):
        t = dn.DensityTracker(300)
        t.update(1000.0, "okx", [self.wall(60_000)])
        self.assertEqual(t.densities(1000.0, 100.0, 100_000), [])
        t.update(1030.0, "okx", [self.wall(150_000)])
        (d,) = t.densities(1030.0, 100.0, 100_000)
        self.assertEqual(d.age_sec, 30.0)

    def test_pulled_wall_disappears_and_exchanges_are_independent(self):
        t = dn.DensityTracker(300)
        t.update(1000.0, "okx", [self.wall(200_000)])
        t.update(1000.0, "bybit", [self.wall(300_000, price=99.0)])
        t.update(1010.0, "okx", [])
        self.assertEqual([d.exchange for d in t.densities(1010.0, 100.0, 100_000)], ["bybit"])

    def test_long_gap_resets_ages(self):
        t = dn.DensityTracker(300)
        t.update(1000.0, "okx", [self.wall(200_000)])
        t.update(1000.0 + dn.RESET_GAP_SEC + 1, "okx", [self.wall(200_000)])
        (d,) = t.densities(1000.0 + dn.RESET_GAP_SEC + 1, 100.0, 100_000)
        self.assertEqual(d.age_sec, 0.0)

    def test_forget_exchange_after_silence(self):
        t = dn.DensityTracker(300)
        t.update(1000.0, "okx", [self.wall(200_000)])
        t.forget_exchange("okx", 1050.0)
        self.assertEqual(len(t.densities(1050.0, 100.0, 100_000)), 1)
        t.forget_exchange("okx", 1000.0 + dn.FORGET_AFTER_SEC + 1)
        self.assertEqual(t.densities(1000.0 + dn.FORGET_AFTER_SEC + 1, 100.0, 100_000), [])


class FormatTest(unittest.TestCase):
    def test_fmt(self):
        self.assertEqual(dn.fmt_usd(50_000), "50K")
        self.assertEqual(dn.fmt_usd(1_250_000), "1.25M")
        self.assertEqual(dn.fmt_usd(2_000_000), "2M")
        self.assertEqual(dn.fmt_age(45), "45с")
        self.assertEqual(dn.fmt_age(14 * 60), "14м")
        self.assertEqual(dn.fmt_age(3600 + 5 * 60), "1ч05м")

    def test_label(self):
        d = dn.Density("okx", "ask", 101.0, 250_000, 1.0, 840.0, 400_000, 37.5, 600.0)
        self.assertEqual(dn.density_label(d, "OKX"), "250K $ OKX · 14м · −38%")
        d.eaten_percent = 2
        self.assertEqual(dn.density_label(d, "OKX"), "250K $ OKX · 14м")


class VatagaUrlTest(unittest.TestCase):
    def test_exchange_specific_urls(self):
        from binance_surge import vataga
        s = Settings()
        base = f"http://localhost:{s.vataga_port}/api/open/{s.vataga_partner_id}/"
        self.assertEqual(vataga.build_api_url(s, "BTCUSDT"), base + f"binance/{s.vataga_type.upper()}/BTCUSDT")
        self.assertEqual(vataga.build_api_url(s, "BTCUSDT", "bybit", "F"), base + "bybit/F/BTCUSDT")
        self.assertEqual(vataga.VATAGA_MARKETS["binance_s"], ("binance", "S"))
        ok, text = vataga.open_symbol("BTCUSDT", s, "kraken")
        self.assertFalse(ok)
        self.assertIn("нет этой биржи", text)


class FakeHub:
    def __init__(self, books, errors=None, missing=None):
        self.books, self.errors, self.missing = books, errors or {}, missing or []

    def fetch_all(self, ids, symbol):
        return {i: b for i, b in self.books.items() if i in ids}, dict(self.errors), list(self.missing)


class FeedTest(unittest.TestCase):
    def make(self, hub, settings, ref=100.0, clock=None):
        return dn.DensityFeed("ABCUSDT", hub, lambda: settings, lambda: ref, clock=clock or (lambda: 1000.0))

    def test_poll_builds_densities_and_status(self):
        s = Settings(dens_min_usd=100_000)
        for info in ex.EXCHANGES:
            setattr(s, f"dens_ex_{info.id}", info.id in ("binance_f", "okx", "gate"))
        hub = FakeHub({"binance_f": book_of([(99.0, 2000.0)], [(101.0, 5.0)]), "okx": book_of([], [(102.0, 1500.0)])},
                      errors={}, missing=["gate"])
        feed = self.make(hub, s)
        result = feed.poll_once()
        self.assertEqual([(d.exchange, d.side) for d in result.densities], [("binance_f", "bid"), ("okx", "ask")])
        text = dn.describe_feed(result)
        self.assertIn("ответили 2 из 3", text)
        self.assertIn("нет монеты: Gate", text)

    def test_max_lines_keeps_the_biggest(self):
        s = Settings(dens_min_usd=1000, dens_max_lines=2)
        for info in ex.EXCHANGES:
            setattr(s, f"dens_ex_{info.id}", info.id == "binance_f")
        bids = [(99.0, 100.0), (98.0, 300.0), (97.0, 200.0)]
        feed = self.make(FakeHub({"binance_f": book_of(bids, [])}), s)
        result = feed.poll_once()
        self.assertEqual([d.price for d in result.densities], [98.0, 97.0])

    def test_ref_price_falls_back_to_book_middle(self):
        s = Settings(dens_min_usd=1000)
        for info in ex.EXCHANGES:
            setattr(s, f"dens_ex_{info.id}", info.id == "binance_f")
        feed = dn.DensityFeed("ABCUSDT", FakeHub({"binance_f": book_of([(99.0, 100.0)], [(101.0, 100.0)])}),
                              lambda: s, lambda: None, clock=lambda: 1000.0)
        self.assertAlmostEqual(feed.poll_once().ref_price, 100.0)

    def test_errors_are_reported_not_raised(self):
        s = Settings()
        feed = self.make(FakeHub({}, errors={"okx": "нет связи"}), s)
        result = feed.poll_once()
        self.assertEqual(result.densities, [])
        self.assertIn("ошибки: OKX (нет связи)", dn.describe_feed(result))

    def test_waiting_text(self):
        self.assertIn("загрузка", dn.describe_feed(dn.FeedResult()))


class SceneTest(unittest.TestCase):
    def test_extra_prices_widen_the_scale_and_y_of_maps_them(self):
        candles = [Candle(i * 60_000, i * 60_000 + 59_999, 100, 101, 99, 100, 1.0, 1) for i in range(30)]
        plain = build_scene(candles, 100.0, 800, 400)
        wide = build_scene(candles, 100.0, 800, 400, extra_prices=[90.0, 110.0])
        self.assertLess(wide.low, 90.0)
        self.assertGreater(wide.high, 110.0)
        self.assertLess(plain.low, 99.0)
        self.assertLess(wide.y_of(110.0), wide.y_of(90.0))          # higher price = smaller y
        self.assertTrue(plain.low <= 100.0 <= plain.high)


if __name__ == "__main__":
    unittest.main()
