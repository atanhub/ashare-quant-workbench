"""「买入决策」核心规则单元测试：昨涨停赚钱效应 / 10%~15%弹性止损 / 换手与强庄分歧 / 上证多周期红灯联动"""
import unittest

import engine


def _base_ctx(code="002261", market="A"):
    return {
        "code": code,
        "market": market,
        "is_20cm": engine._is_20cm_target(code, market),
        "price": 20.0,
        "pre_close": 19.2,
        "prev_high": 19.8,
        "latest_low": 18.8,
        "latest_high": 20.2,
        "day_ret_pct": 4.17,
        "upper_shadow_pct": 1.0,
        "turnover_pct": 11.5,
        "prev_turnover_pct": 9.8,
        "turnover_ratio": 1.17,
        "stock_div_age": 1,
        "stock_div_low": 18.7,
        "stock_div_recover_px": 19.7,
        "ma5": 19.3,
        "ma10": 18.2,
        "run_pct": 16.0,
        "vol_ratio": 1.25,
        "role_type": "leader",
        "role_label": "核心龙头",
        "run_rank": 1,
        "amt_rank": 2,
        "peer_n": 30,
        "cut_in_warn": False,
        "corr20": 0.72,
        "peer_up_ratio": 62.0,
        "peer_lt5": 1,
        "peer_zt": 4,
        "gap": 2.5,
        "div_count": 2,
        "last_div_age": 1,
        "div_low": 18.7,
        "div_recover_px": 102.0,
        "board_last_px": 103.5,
        "lhb_one_day_dom": False,
        "prev_zt_effect": {"cnt": 3, "avg_pct": 3.4, "red_ratio": 66.7, "kill_ratio": 0.0, "leader_pct": 5.1, "leader_ok": True},
        "sentiment": {"zt": 68, "dt": 4, "zb_rate": 24.0, "prev_avg_pct": 1.8},
        "intraday": {"open_pct": 0.5, "intraday_low": 18.9, "above_vwap_now": True, "above_vwap_pct": 75.0, "first15_red": True, "first30_amt_ratio": 32.0},
    }


class TestBuyDecisionEngine(unittest.TestCase):
    def test_01_healthy_money_effect_triggers_green(self):
        dec = engine.compute_buy_signals(_base_ctx(), sse_gate={"available": False})
        self.assertEqual(dec["overall"], "green")
        self.assertFalse(dec["vetoes"])
        self.assertTrue(any(m["status"] == "triggered" for m in dec["modes"]))

    def test_02_prev_zt_nuclear_kill_vetoes_red(self):
        ctx = _base_ctx()
        ctx["prev_zt_effect"] = {"cnt": 4, "avg_pct": -3.1, "red_ratio": 0.0, "kill_ratio": 75.0, "leader_pct": -5.8, "leader_ok": False}
        dec = engine.compute_buy_signals(ctx, sse_gate={"available": False})
        self.assertEqual(dec["overall"], "red")
        self.assertTrue(any("板块昨日涨停亏钱效应" in v for v in dec["vetoes"]))

    def test_03_20cm_wide_stop_up_to_15pct_trial(self):
        # 科创板 20cm 默认最大止损 15%，当前止损空间约 -11% 应允许进入轻仓试错而非被 5% 卡死
        ctx = _base_ctx(code="688981", market="A")
        ctx["is_20cm"] = True
        ctx["price"] = 20.0
        ctx["ma5"] = 18.2
        ctx["ma10"] = 17.6
        ctx["div_low"] = 17.8
        ctx["stock_div_low"] = 17.8
        ctx["intraday"]["intraday_low"] = 17.9
        dec = engine.compute_buy_signals(ctx, sse_gate={"available": False})
        self.assertEqual(dec["params"]["max_stop_pct"], 15.0)
        self.assertEqual(dec["overall"], "blue")
        self.assertTrue(any(m["status"] == "trial" for m in dec["modes"]))

    def test_04_strong_zhuang_low_vol_vs_death_turnover_veto(self):
        # 强庄缩量锁筹沿MA5推进 + 第3次分歧，不再误杀
        ctx_sz = _base_ctx()
        ctx_sz["div_count"] = 3
        ctx_sz["last_div_age"] = None
        ctx_sz["stock_div_age"] = 1
        ctx_sz["turnover_pct"] = 4.8
        ctx_sz["vol_ratio"] = 0.85
        dec_sz = engine.compute_buy_signals(ctx_sz, sse_gate={"available": False})
        self.assertIn(dec_sz["overall"], ("green", "blue"))
        self.assertEqual(dec_sz["turnover_diag"]["tag"], "强庄缩量锁筹")

        # 高位大涨 + 天量换手 + 跌破长阴/大上影 → 必须触发死亡换手一票否决
        ctx_dead = _base_ctx()
        ctx_dead["run_pct"] = 58.0
        ctx_dead["pre_close"] = 21.0
        ctx_dead["turnover_pct"] = 31.0
        ctx_dead["turnover_ratio"] = 2.4
        ctx_dead["day_ret_pct"] = -4.76
        ctx_dead["intraday"]["above_vwap_now"] = False
        dec_dead = engine.compute_buy_signals(ctx_dead, sse_gate={"available": False})
        self.assertEqual(dec_dead["overall"], "red")
        self.assertTrue(any("高位天量派发" in v for v in dec_dead["vetoes"]))

    def test_05_sse_gate_linkage_red_veto_and_caution_downgrade(self):
        ctx = _base_ctx()
        # 上证退潮核按钮 -> 直接硬否决
        dec_red = engine.compute_buy_signals(ctx, sse_gate={
            "available": True, "referee_tier": "orange_warn", "sent_stage": "nuclear_ebb",
            "sent_label": "退潮核按钮", "buy_action": "禁止买入", "final_pos_cap_label": "空仓或 ≤1 成",
        })
        self.assertEqual(dec_red["overall"], "red")
        self.assertTrue(any("上证多周期红灯联动否决" in v for v in dec_red["vetoes"]))

        # 上证偏高警惕(禁止买入但非退潮核按钮) -> 强买点降级为 blue 轻仓试错
        dec_caut = engine.compute_buy_signals(ctx, sse_gate={
            "available": True, "referee_tier": "orange_warn", "sent_stage": "repair",
            "sent_label": "温和修复/轮动", "buy_action": "禁止买入", "final_pos_cap_label": "≤2 成",
        })
        self.assertEqual(dec_caut["overall"], "blue")
        self.assertIn("≤2 成", dec_caut["overall_label"])


if __name__ == "__main__":
    unittest.main()
