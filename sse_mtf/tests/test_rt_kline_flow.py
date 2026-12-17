"""「买入决策」实时K线(1m/5m/1D)、资金流、大单与1~1.5分±2%异动探测单元测试"""
import unittest
import pandas as pd

import engine


class TestRealTimeKlineAndFlow(unittest.TestCase):
    def test_01_rapid_60_90s_2pct_surge_and_drop_anomalies(self):
        k1m_up = {"prices": [10.00, 10.05, 10.27], "vwap": [10.00, 10.02, 10.10], "dates": ["10:01", "10:02", "10:03"]}
        ans_up = engine.detect_rt_anomalies(k1m_up, None, None, live_quote={"price": 10.27, "time": "10:03:00"})
        self.assertTrue(any(a["kind"] == "rapid_surge" and a["level"] == "buy" for a in ans_up))

        k1m_dn = {"prices": [10.50, 10.42, 10.20], "vwap": [10.45, 10.44, 10.35], "dates": ["10:10", "10:11", "10:12"]}
        ans_dn = engine.detect_rt_anomalies(k1m_dn, None, None, live_quote={"price": 10.20, "time": "10:12:00"})
        self.assertTrue(any(a["kind"] == "rapid_drop" and a["level"] == "sell" for a in ans_dn))

    def test_02_large_order_50w_100w_anomalies(self):
        ticks_buy = {"available": True, "big_buy_cnt": 4, "big_sell_cnt": 1, "super_buy_cnt": 2, "super_sell_cnt": 0, "net_big_wan": 420.0}
        ans = engine.detect_rt_anomalies(None, None, ticks_buy, live_quote={"price": 20.0, "time": "09:45:00"})
        self.assertTrue(any(a["kind"] == "big_sweep" and a["level"] == "buy" for a in ans))

        ticks_sell = {"available": True, "big_buy_cnt": 0, "big_sell_cnt": 3, "super_buy_cnt": 0, "super_sell_cnt": 1, "net_big_wan": -260.0}
        ans2 = engine.detect_rt_anomalies(None, None, ticks_sell, live_quote={"price": 19.5, "time": "14:15:00"})
        self.assertTrue(any(a["kind"] == "big_dump" and a["level"] == "sell" for a in ans2))

    def test_03_fflow_top_divergence_and_vwap_reclaim(self):
        k1m = {"prices": [10.0, 9.94, 9.93, 9.96, 10.03], "vwap": [10.0, 9.99, 9.99, 9.99, 10.00], "dates": ["09:40", "09:41", "09:42", "09:43", "09:44"]}
        ff = {"available": True, "peak_main_wan": 800.0, "latest_main_wan": 320.0}
        ans = engine.detect_rt_anomalies(k1m, ff, None, live_quote={"price": 10.03, "high": 10.08, "pct": 3.5, "time": "09:44:00"}, ref_levels={"prev_mid": 9.90})
        kinds = {a["kind"] for a in ans}
        self.assertIn("vwap_reclaim", kinds)
        self.assertIn("fflow_div", kinds)

    def test_04_patch_latest_5m_and_1d_candle_with_live_quote(self):
        df_5m = pd.DataFrame([
            {"day": "2026-12-11 14:45:00", "open": 28.5, "high": 28.7, "low": 28.4, "close": 28.6, "volume": 1000},
            {"day": "2026-12-11 14:50:00", "open": 28.6, "high": 28.8, "low": 28.55, "close": 28.7, "volume": 1200},
            {"day": "2026-12-11 14:55:00", "open": 28.7, "high": 28.8, "low": 28.65, "close": 28.75, "volume": 900},
        ])
        k5, _ = engine._patch_and_build_kline("5m", df_5m, live_quote={"date": "2026-12-11", "price": 29.10, "pre_close": 28.2})
        self.assertEqual(k5["ohlc"][-1][1], 29.10)  # close patched
        self.assertEqual(k5["ohlc"][-1][3], 29.10)  # high expanded

        df_1d = pd.DataFrame([
            {"date": "2026-12-10", "open": 28.0, "high": 28.6, "low": 27.9, "close": 28.5, "volume": 10000},
            {"date": "2026-12-11", "open": 28.5, "high": 28.9, "low": 28.3, "close": 28.8, "volume": 11000},
        ])
        k1d, ref = engine._patch_and_build_kline("1D", df_1d, live_quote={"date": "2026-12-11", "open": 28.5, "price": 29.2, "high": 29.3, "low": 28.3, "vol": 15000})
        self.assertEqual(k1d["ohlc"][-1][1], 29.2)
        self.assertEqual(ref["prev_mid"], 28.25)

    def test_05_tx_tick_parser_and_filter(self):
        raw = 'v_detail_data_sz002261=[66,"100/14:55:01/28.80/0.00/100/288000/B|101/14:55:04/28.81/0.01/220/633820/B|102/14:55:07/28.79/-0.02/400/1151600/S|103/14:55:09/28.80/0.01/200/576000/M"];'
        rows = engine._parse_tx_tick_rows(raw)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[1]["side"], "buy")
        self.assertEqual(rows[1]["amt_wan"], 63.4)
        self.assertEqual(rows[2]["side"], "sell")
        self.assertEqual(rows[2]["amt_wan"], 115.2)
        self.assertEqual(rows[3]["side"], "neutral")
        large_only = [r for r in rows if r["amt_wan"] >= 50.0]
        self.assertEqual(len(large_only), 3)
        super_only = [r for r in large_only if r["amt_wan"] >= 100.0]
        self.assertEqual(len(super_only), 1)

    def test_06_active_fflow_fallback_from_1m(self):
        df_1m = pd.DataFrame([
            {"day": "2026-12-11 09:31:00", "open": 28.50, "high": 28.80, "low": 28.45, "close": 28.75, "volume": 100000, "amount": 28600000.0},
            {"day": "2026-12-11 09:32:00", "open": 28.75, "high": 28.90, "low": 28.70, "close": 28.88, "volume": 120000, "amount": 34600000.0},
            {"day": "2026-12-11 09:33:00", "open": 28.88, "high": 28.90, "low": 28.60, "close": 28.65, "volume": 80000, "amount": 23000000.0},
        ])
        pk = {"buy_big": 0.45, "buy_small": 0.15, "sell_big": 0.25, "sell_small": 0.15}
        ff = engine._build_active_fflow_from_1m(df_1m, pk_ratios=pk, live_quote={"date": "2026-12-11", "pre_close": 28.50, "amount": 100000000.0})
        self.assertTrue(ff["available"])
        self.assertEqual(ff["source"], "tx_active_flow")
        self.assertEqual(len(ff["times"]), 3)
        self.assertEqual(len(ff["main_wan"]), 3)
        self.assertEqual(len(ff["super_wan"]), 3)
        # 终点精准对齐 (0.45 - 0.25) * 10000万 = 2000.0万
        self.assertAlmostEqual(ff["latest_main_wan"], 2000.0, delta=0.2)


if __name__ == "__main__":
    unittest.main()
