import unittest

from binance_surge.analyzer import build_rows, candidate_symbols
from binance_surge.metrics import compute_stats
from binance_surge.pump import PriceTracker, PumpMonitor, volume_ratio
from binance_surge.settings import Settings
from test_logic import quiet_then_surge


class FakeApi:
    def __init__(self):
        self.price_map = {"BTCUSDT": 100.0, "ETHUSDT": 100.0, "XRPUSDT": 100.0}

    def usdt_perpetual_symbols(self):
        return {"BTCUSDT", "ETHUSDT", "XRPUSDT"}

    def quote_volumes(self):
        return {"BTCUSDT": 40e6, "ETHUSDT": 31e6, "XRPUSDT": 5e6}    # XRP is below the 30M filter

    def prices(self):
        return dict(self.price_map)


def make(api, settings, alerts, **kw):
    return PumpMonitor(api, lambda: settings, lambda *a: alerts.append(a), lambda t: None, lambda t: None, **kw)


class PriceTrackerTest(unittest.TestCase):
    def test_change_percent_and_window(self):
        tracker = PriceTracker()
        tracker.add("A", 100.0, now=0, window_sec=300)
        self.assertIsNone(tracker.change_percent("A"))
        tracker.add("A", 105.0, now=100, window_sec=300)
        self.assertAlmostEqual(tracker.change_percent("A"), 5.0)
        tracker.add("A", 105.0, now=500, window_sec=300)     # the first two samples fall out of the window
        self.assertIsNone(tracker.change_percent("A"))

    def test_retain_only(self):
        tracker = PriceTracker()
        tracker.add("A", 1.0, 0, 300)
        tracker.add("B", 1.0, 0, 300)
        tracker.retain_only({"A"})
        tracker.add("B", 2.0, 1, 300)
        self.assertIsNone(tracker.change_percent("B"))


class PumpMonitorTest(unittest.TestCase):
    def test_alert_only_for_high_volume_pumping_coin(self):
        api, alerts, settings = FakeApi(), [], Settings()
        monitor = make(api, settings, alerts)
        monitor.tick(settings, now=1000)
        api.price_map.update({"BTCUSDT": 104.5, "ETHUSDT": 103.0, "XRPUSDT": 150.0})
        monitor.tick(settings, now=1060)
        self.assertEqual([(a[0], round(a[1], 2), a[2]) for a in alerts], [("BTCUSDT", 4.5, 104.5)])

    def test_cooldown_prevents_repeated_alerts(self):
        api, alerts, settings = FakeApi(), [], Settings(pump_cooldown_minutes=15)
        monitor = make(api, settings, alerts)
        monitor.tick(settings, now=1000)
        api.price_map["BTCUSDT"] = 105.0
        monitor.tick(settings, now=1015)
        api.price_map["BTCUSDT"] = 106.0
        monitor.tick(settings, now=1030)
        self.assertEqual(len(alerts), 1)

    def test_volume_setting_is_respected(self):
        api, alerts, settings = FakeApi(), [], Settings(pump_min_volume_million=1.0)
        monitor = make(api, settings, alerts)
        monitor.tick(settings, now=1000)
        api.price_map["XRPUSDT"] = 150.0
        monitor.tick(settings, now=1015)
        self.assertEqual([a[0] for a in alerts], ["XRPUSDT"])

    def test_volume_ratio(self):
        candles = [100.0] * 60 + [300.0] * 5
        self.assertAlmostEqual(volume_ratio(candles, 5), 3.0)
        self.assertIsNone(volume_ratio([100.0] * 6, 5))
        self.assertIsNone(volume_ratio([0.0] * 20, 5))

    def test_spike_filter_skips_then_allows(self):
        class SpikeApi(FakeApi):
            candles = [100.0] * 60 + [110.0] * 5

            def recent_quote_volumes(self, symbol, minutes):
                return self.candles

        api, alerts, settings = SpikeApi(), [], Settings(pump_volume_spike_ratio=2.0)
        monitor = make(api, settings, alerts)
        monitor.tick(settings, now=1000)
        api.price_map["BTCUSDT"] = 105.0
        monitor.tick(settings, now=1060)
        self.assertEqual(alerts, [])                       # +5%, but the volume is only x1.1
        api.candles = [100.0] * 60 + [400.0] * 5
        monitor.tick(settings, now=1100)
        self.assertEqual(len(alerts), 1)
        self.assertAlmostEqual(alerts[0][4], 4.0)

    def test_drop_and_both_modes(self):
        for mode, expected in (("down", ["ETHUSDT"]), ("both", ["BTCUSDT", "ETHUSDT"]), ("up", ["BTCUSDT"])):
            api, alerts, settings = FakeApi(), [], Settings(pump_direction=mode)
            monitor = make(api, settings, alerts)
            monitor.tick(settings, now=1000)
            api.price_map.update({"BTCUSDT": 105.0, "ETHUSDT": 95.0})
            monitor.tick(settings, now=1060)
            self.assertEqual(sorted(a[0] for a in alerts), expected, mode)

    def test_connection_lost_and_restored(self):
        warnings = []
        settings = Settings(pump_stale_warning_sec=60)
        monitor = make(FakeApi(), settings, [], warn=lambda title, text: warnings.append(title))
        monitor._last_ok = 1000
        monitor.check_connection(settings, 1030)
        self.assertEqual(warnings, [])
        monitor.check_connection(settings, 1065)
        monitor.check_connection(settings, 1100)
        self.assertEqual(len(warnings), 1)
        monitor._last_ok = 1100
        monitor.check_connection(settings, 1101)
        self.assertEqual(len(warnings), 2)


class WindowSwitchTest(unittest.TestCase):
    def test_switched_off_windows_produce_nothing(self):
        strong = compute_stats(quiet_then_surge(), 15, 180)
        volumes = {"AAAUSDT": 50e6}
        stats = {"AAAUSDT": strong}
        oi = {"AAAUSDT": 5.0}
        surge, top = build_rows(Settings(), volumes, stats, oi)
        self.assertEqual((len(surge), len(top)), (1, 1))
        surge, top = build_rows(Settings(window1_enabled=False), volumes, stats, oi)
        self.assertEqual((len(surge), len(top)), (0, 1))
        surge, top = build_rows(Settings(window2_enabled=False), volumes, stats, oi)
        self.assertEqual((len(surge), len(top)), (1, 0))

    def test_candidates_follow_the_switches(self):
        volumes = {"AAAUSDT": 20e6, "BBBUSDT": 40e6}
        symbols = set(volumes)
        self.assertEqual(candidate_symbols(Settings(), volumes, symbols), ["AAAUSDT", "BBBUSDT"])    # 15M and 30M limits
        self.assertEqual(candidate_symbols(Settings(window1_enabled=False), volumes, symbols), ["BBBUSDT"])
        self.assertEqual(candidate_symbols(Settings(window1_enabled=False, window2_enabled=False), volumes, symbols), [])

    def test_defaults(self):
        s = Settings()
        self.assertTrue(s.window1_enabled and s.window2_enabled and s.window3_enabled)
        self.assertEqual((s.pump_price_change_percent, s.pump_window_minutes, s.pump_min_volume_million), (4.0, 5, 30.0))


if __name__ == "__main__":
    unittest.main()
