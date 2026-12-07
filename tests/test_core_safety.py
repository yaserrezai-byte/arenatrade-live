import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import numpy as np
import pandas as pd
from pydantic import ValidationError

from agents.orchestrator_agent import ma20_60_allows_entry
from agents.sr_agent import SupportResistanceAgent
from agents.trend_agent import TrendDetectionAgent
from agents.telegram_agent import TelegramNotifierAgent
from agents.self_evaluation_agent import SelfEvaluationAgent
from core.database import Database
from core.models import FuturesSignal
from data_sources.market_data import MarketDataHub
from services.scanner_service import MarketScannerService
from services.signal_validation_service import SignalValidationService


def valid_signal(**updates):
    data = {
        "signal_id": "T-1",
        "timestamp_iso": "2026-11-04 08:30:00 UTC",
        "symbol": "BTC",
        "pair": "BTCUSDT.P",
        "timeframe": "1h",
        "direction": "LONG",
        "actionable": True,
        "signal_source": "MARKET_ANALYSIS",
        "confidence": 75.0,
        "composite_score": 35.0,
        "current_price": 100.0,
        "entry_low": 99.5,
        "entry_high": 100.5,
        "stop_loss": 95.0,
        "tp1": 106.0,
        "tp2": 110.0,
        "tp3": 115.0,
        "risk_reward_tp2": 2.0,
        "recommended_leverage": 3,
        "executive_summary_fa": "test",
        "invalidation_note_fa": "test",
        "ai_engine_used": "test",
    }
    data.update(updates)
    return data


class SignalInvariantTests(unittest.TestCase):
    def test_valid_long_is_accepted(self):
        self.assertEqual(FuturesSignal(**valid_signal()).direction, "LONG")

    def test_invalid_long_geometry_is_rejected(self):
        with self.assertRaises(ValidationError):
            FuturesSignal(**valid_signal(stop_loss=101.0))

    def test_invalid_short_geometry_is_rejected(self):
        bad = valid_signal(
            direction="SHORT", composite_score=-40, stop_loss=105,
            tp1=94, tp2=90, tp3=85,
        )
        self.assertEqual(FuturesSignal(**bad).direction, "SHORT")
        bad["tp2"] = 97
        with self.assertRaises(ValidationError):
            FuturesSignal(**bad)

    def test_unknown_pipeline_source_is_rejected(self):
        with self.assertRaises(ValidationError):
            FuturesSignal(**valid_signal(signal_source="MIXED_PIPELINE"))


class OhlcvQualityTests(unittest.TestCase):
    def test_validation_sorts_and_deduplicates(self):
        rows = []
        for i in range(55):
            rows.append({
                "timestamp": i,
                "open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0,
                "volume": 10.0, "quote_volume": 1000.0,
            })
        rows.append(dict(rows[-1]))
        df = MarketDataHub._validate_ohlcv(pd.DataFrame(list(reversed(rows))), "BTC", "1h")
        self.assertEqual(len(df), 55)
        self.assertTrue(df["timestamp"].is_monotonic_increasing)

    def test_validation_rejects_insufficient_data(self):
        df = pd.DataFrame([{
            "timestamp": 1, "open": 100, "high": 90, "low": 80, "close": 95,
            "volume": 1, "quote_volume": 95,
        }])
        with self.assertRaises(ValueError):
            MarketDataHub._validate_ohlcv(df, "BTC", "1h")


class SummaryIntegrityTests(unittest.TestCase):
    def test_compact_signal_contains_only_fast_execution_levels(self):
        text = TelegramNotifierAgent().format_compact_trade_message(valid_signal(symbol="ETH"))
        self.assertIn("#ETH", text)
        self.assertIn("ورود", text)
        self.assertIn("اهرم پیشنهادی", text)
        self.assertIn("3x", text)
        self.assertIn("TP1", text)
        self.assertIn("TP2", text)
        self.assertIn("TP3", text)
        self.assertIn("STOP", text)
        self.assertNotIn("RSI", text)
        self.assertNotIn("امتیاز", text)

    def test_summary_reads_real_metric_keys(self):
        service = MarketScannerService()
        sig = valid_signal()
        sig.update({
            "previous_comparison": {
                "has_previous": True, "price_change_pct": 1.25, "previous_score": 30.0,
                "htf_4h_regime": "BULLISH", "safety_veto_reasons": [],
            },
            "agent_reports": [
                {"agent_id": "money_flow", "metrics": {"net_inflow_1h_usd": 1_500_000}},
                {"agent_id": "indicators", "metrics": {"rsi_1h": 57.4, "ma_status_fa": "بالای MA50"}},
                {"agent_id": "support_resistance", "metrics": {"s1": 95.0, "r1": 110.0}},
            ],
        })
        text = service._format_auto_scan_report_html([{"signal": sig}], ["BTC"])
        self.assertIn("+1.50M USD", text)
        self.assertIn("57.4", text)
        self.assertIn("S1:<code>95", text)
        self.assertIn("Δقیمت:<code>+1.25%", text)
        self.assertIn("روند 4H: <b>صعودی", text)


class FibonacciTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def frame(up: bool, n: int = 210):
        close = np.linspace(100.0, 150.0, n) if up else np.linspace(150.0, 100.0, n)
        return pd.DataFrame({
            "timestamp": np.arange(n) * 3_600_000,
            "open": close - (0.2 if up else -0.2),
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
            "volume": np.full(n, 100.0),
            "quote_volume": np.full(n, 100_000.0),
        })

    async def test_bullish_fibonacci_geometry(self):
        df = self.frame(True)
        rep = await SupportResistanceAgent().analyze(
            "BTC", {"df_primary": df, "df_htf": df.tail(160).reset_index(drop=True), "derivatives": {}}
        )
        fib = rep.metrics["fibonacci"]
        self.assertEqual(fib["impulse_direction"], "BULLISH")
        self.assertGreater(fib["levels"]["23.6%"], fib["levels"]["78.6%"])
        self.assertGreater(fib["extension_1.618"], fib["swing_high"])

    async def test_bearish_fibonacci_geometry(self):
        df = self.frame(False)
        rep = await SupportResistanceAgent().analyze(
            "BTC", {"df_primary": df, "df_htf": df.tail(160).reset_index(drop=True), "derivatives": {}}
        )
        fib = rep.metrics["fibonacci"]
        self.assertEqual(fib["impulse_direction"], "BEARISH")
        self.assertLess(fib["levels"]["23.6%"], fib["levels"]["78.6%"])
        self.assertLess(fib["extension_1.618"], fib["swing_low"])


class MandatoryMaAlignmentTests(unittest.IsolatedAsyncioTestCase):
    def test_entry_gate_requires_exact_directional_alignment(self):
        self.assertTrue(ma20_60_allows_entry("LONG", "BULLISH"))
        self.assertTrue(ma20_60_allows_entry("SHORT", "BEARISH"))
        self.assertFalse(ma20_60_allows_entry("LONG", "MIXED"))
        self.assertFalse(ma20_60_allows_entry("SHORT", "BULLISH"))

    @staticmethod
    def frame(start: float, end: float, n: int = 210, step_ms: int = 900_000):
        close = np.linspace(start, end, n)
        return pd.DataFrame({
            "timestamp": np.arange(n) * step_ms,
            "open": close,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
            "volume": np.full(n, 100.0),
            "quote_volume": np.full(n, 100_000.0),
        })

    async def test_ma20_ma60_is_calculated_for_15m_and_5m(self):
        up_15m = self.frame(100, 150)
        up_5m = self.frame(120, 160, step_ms=300_000)
        report = await TrendDetectionAgent().analyze("BTC", {
            "df_primary": up_15m,
            "df_htf": up_15m,
            "df_ltf": up_15m,
            "df_5m": up_5m,
        })
        self.assertEqual(report.metrics["ma20_60_alignment"], "BULLISH")
        self.assertGreater(report.metrics["ma20_15m"], report.metrics["ma60_15m"])
        self.assertGreater(report.metrics["ma20_5m"], report.metrics["ma60_5m"])

    async def test_opposite_5m_and_15m_is_mixed_not_entry_aligned(self):
        up_15m = self.frame(100, 150)
        down_5m = self.frame(160, 100, step_ms=300_000)
        report = await TrendDetectionAgent().analyze("BTC", {
            "df_primary": up_15m,
            "df_htf": up_15m,
            "df_ltf": up_15m,
            "df_5m": down_5m,
        })
        self.assertEqual(report.metrics["ma20_60_alignment"], "MIXED")
        self.assertTrue(report.metrics["ma_15m_bullish"])
        self.assertTrue(report.metrics["ma_5m_bearish"])


class ForwardValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_bar_tp_and_sl_is_scored_as_stop(self):
        with tempfile.TemporaryDirectory() as td:
            test_db = Database(db_path=Path(td) / "validation.db")
            sig = valid_signal(
                signal_id="VAL-1",
                strategy_version="TEST_V1",
                research_snapshot={"htf_aligned": True},
                entry_low=99.0,
                entry_high=100.0,
                stop_loss=95.0,
                tp1=104.0,
                tp2=110.0,
                tp3=115.0,
            )
            test_db.save_signal(sig)
            row = test_db.list_open_signal_outcomes()[0]
            first_ms = SignalValidationService._first_evaluation_bar_ms(row["signal_created_at"])
            candles = []
            for i in range(12):
                candles.append({
                    "timestamp": first_ms + i * 900_000,
                    "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
                    "volume": 1.0, "quote_volume": 100.0,
                })
            candles[0].update({"high": 111.0, "low": 94.0})
            frame = pd.DataFrame(candles)
            service = SignalValidationService()
            with patch("services.signal_validation_service.db", test_db), patch(
                "services.signal_validation_service.market_hub.fetch_ohlcv",
                new=AsyncMock(return_value=frame),
            ):
                result = await service.evaluate_one(row)
            self.assertEqual(result["result"], "SL")
            saved = test_db.get_validation_stats("TEST_V1")
            self.assertEqual(saved["stops"], 1)
            self.assertEqual(saved["ambiguous_bars"], 1)
            self.assertLess(saved["expectancy_r"], -1.0)

    async def test_untouched_entry_expires_as_no_entry(self):
        with tempfile.TemporaryDirectory() as td:
            test_db = Database(db_path=Path(td) / "validation.db")
            sig = valid_signal(
                signal_id="VAL-2", strategy_version="TEST_V1",
                entry_low=99.0, entry_high=100.0,
            )
            test_db.save_signal(sig)
            row = test_db.list_open_signal_outcomes()[0]
            first_ms = SignalValidationService._first_evaluation_bar_ms(row["signal_created_at"])
            frame = pd.DataFrame([
                {
                    "timestamp": first_ms + i * 900_000,
                    "open": 105.0, "high": 106.0, "low": 104.0, "close": 105.0,
                    "volume": 1.0, "quote_volume": 100.0,
                }
                for i in range(12)
            ])
            service = SignalValidationService()
            with patch("services.signal_validation_service.db", test_db), patch(
                "services.signal_validation_service.market_hub.fetch_ohlcv",
                new=AsyncMock(return_value=frame),
            ), patch("services.signal_validation_service.settings.get", side_effect=lambda k, d=None: 8 if k == "VALIDATION_ENTRY_WINDOW_BARS" else d):
                result = await service.evaluate_one(row)
            self.assertEqual(result["status"], "NO_ENTRY")
            self.assertEqual(test_db.get_validation_stats("TEST_V1")["no_entry"], 1)


class EvidenceV2DatabaseTests(unittest.TestCase):
    def test_primary_candle_events_are_deduplicated_and_sent_signal_is_linked(self):
        with tempfile.TemporaryDirectory() as td:
            test_db = Database(db_path=Path(td) / "events.db")
            base = valid_signal(
                strategy_version="MA_V2_EVIDENCE_2026_11_15",
                research_snapshot={"primary_candle_timestamp_ms": 1234560000},
            )
            first = dict(base, signal_id="EV-1", telegram_sent=False)
            second = dict(base, signal_id="EV-2", telegram_sent=False)
            test_db.save_signal(first)
            test_db.save_signal(second)
            self.assertEqual(len(test_db.list_open_signal_outcomes()), 1)
            test_db.mark_signal_telegram_sent("EV-2")
            linked = test_db.list_open_signal_outcomes()[0]
            self.assertEqual(linked["signal_id"], "EV-2")
            self.assertTrue(test_db.has_active_sent_market_signal("BTC", "MA_V2_EVIDENCE_2026_11_15"))

    def test_performance_safety_breaker_trips_on_harmful_delivered_cohort(self):
        with tempfile.TemporaryDirectory() as td:
            test_db = Database(db_path=Path(td) / "breaker.db")
            version = "BAD_TEST_VERSION"
            for i in range(20):
                sig = valid_signal(
                    signal_id=f"BR-{i}",
                    strategy_version=version,
                    telegram_sent=True,
                    research_snapshot={"primary_candle_timestamp_ms": i},
                )
                test_db.save_signal(sig)
                test_db.update_signal_outcome(
                    sig["signal_id"], status="CLOSED", result="SL",
                    net_r=-1.1, exit_at=1000 + i,
                )
            state = test_db.get_market_signal_safety_state(version)
            self.assertTrue(state["tripped"])
            self.assertEqual(state["sample"], 20)
            self.assertEqual(state["stop_rate_pct"], 100.0)

    def test_performance_safety_breaker_ignores_small_sample(self):
        with tempfile.TemporaryDirectory() as td:
            test_db = Database(db_path=Path(td) / "breaker-small.db")
            version = "SMALL_TEST_VERSION"
            for i in range(5):
                sig = valid_signal(
                    signal_id=f"SM-{i}", strategy_version=version, telegram_sent=True,
                    research_snapshot={"primary_candle_timestamp_ms": i},
                )
                test_db.save_signal(sig)
                test_db.update_signal_outcome(
                    sig["signal_id"], status="CLOSED", result="SL", net_r=-1.1, exit_at=1000 + i,
                )
            self.assertFalse(test_db.get_market_signal_safety_state(version)["tripped"])

    def test_copy_close_watermark_persists(self):
        with tempfile.TemporaryDirectory() as td:
            test_db = Database(db_path=Path(td) / "copy.db")
            test_db.upsert_trader({
                "address": "0xabc", "label": "T", "rank": 1, "status": "ACTIVE"
            })
            test_db.update_trader_state("0xabc", last_close_time_ms=987654321)
            self.assertEqual(test_db.get_active_trader()["last_close_time_ms"], 987654321)


class SelfEvaluationTests(unittest.TestCase):
    def test_silence_diagnostics_count_real_blockers(self):
        with tempfile.TemporaryDirectory() as td:
            test_db = Database(db_path=Path(td) / "self-eval.db")
            sig = valid_signal(
                signal_id="SE-1", actionable=False, telegram_sent=False,
                previous_comparison={"safety_veto_reasons": [
                    "فیلتر اجباری MA20/MA60: تست",
                    "مدارشکن ایمنی عملکرد فعال است: تست",
                ]},
                agent_reports=[{"agent_id": str(i)} for i in range(8)],
            )
            test_db.save_signal(sig)
            diag = test_db.get_signal_silence_diagnostics()
            self.assertEqual(diag["observations"], 1)
            self.assertEqual(diag["complete_agent_observations"], 1)
            self.assertEqual(diag["reasons"]["ma20_60"], 1)
            self.assertEqual(diag["reasons"]["performance_breaker"], 1)

    def test_self_evaluation_report_is_explicitly_not_a_signal(self):
        diag = {
            "silence_sec": 90000, "scan_batches": 96, "observations": 768,
            "complete_agent_observations": 768,
            "reasons": {"performance_breaker": 768, "ma20_60": 100,
                        "htf_4h": 0, "structural_rr": 0, "chase": 0,
                        "neutral": 10, "low_raw_score": 10, "agent_or_other": 0},
            "top_candidates": [{"symbol": "BTC", "direction": "SHORT", "confidence": 70,
                                "rr": 2.5, "blockers": 1}],
        }
        text = SelfEvaluationAgent().build_report(diag)
        self.assertIn("چرا بیش از ۲۴ ساعت", text)
        self.assertIn("سیگنال ورود نیستند", text)
        self.assertIn("مدارشکن", text)


class TelegramTargetTests(unittest.TestCase):
    def test_signal_only_target_persists_and_can_be_disabled(self):
        with tempfile.TemporaryDirectory() as td:
            test_db = Database(db_path=Path(td) / "targets.db")
            test_db.upsert_telegram_delivery_target("-100123", title="Signals")
            self.assertEqual(test_db.list_telegram_delivery_targets(), ["-100123"])
            test_db.disable_telegram_delivery_target("-100123")
            self.assertEqual(test_db.list_telegram_delivery_targets(), [])


class PendingDeliveryTests(unittest.TestCase):
    def test_pending_copy_signal_is_deduplicated_by_whale_position(self):
        with tempfile.TemporaryDirectory() as td:
            db = Database(db_path=Path(td) / "test.db")
            sig = valid_signal(
                signal_id="COPY-1", signal_source="COPY_TRADER",
                copied_trader_address="0xabc", symbol="SOL",
            )
            db.save_signal(sig)
            pending = db.get_pending_copy_signal("0xabc", "SOL", "LONG")
            self.assertIsNotNone(pending)
            self.assertEqual(pending["signal_id"], "COPY-1")
            self.assertIsNone(db.get_pending_copy_signal("0xother", "SOL", "LONG"))


if __name__ == "__main__":
    unittest.main()
