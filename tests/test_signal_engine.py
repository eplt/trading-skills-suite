"""Unit tests for binance-signal-engine (ported v1.0.5).

Strategy: every scored/planned/sized decision is exercised on hand-built
DataFrames — no network, no ccxt calls except pure classes (NetworkError,
exchanges list). Scorer/planner/sizer logic is the contract the ClawHub
listing promises, so that is what gets pinned.
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest


def ohlcv_frame(n=120, start=100.0, drift=0.3, seed=7):
    rng = np.random.default_rng(seed)
    closes = start + np.cumsum(rng.normal(drift, 0.6, n))
    opens = np.concatenate([[closes[0]], closes[:-1]])
    highs = np.maximum(opens, closes) + rng.uniform(0.1, 1.2, n)
    lows = np.minimum(opens, closes) - rng.uniform(0.1, 1.2, n)
    vols = rng.uniform(50, 500, n)
    idx = pd.date_range("2026-12-01", periods=n, freq="1h", tz="UTC")
    return pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes, "volume": vols}, index=idx)


def one_row_df(**overrides) -> pd.DataFrame:
    base = {
        "open": 100.0,
        "high": 102.0,
        "low": 98.0,
        "close": 100.0,
        "volume": 100.0,
        "ema_fast": 95.0,
        "ema_slow": 85.0,
        "ema_trend": 90.0,
        "macd": 1.0,
        "macd_signal": 0.5,
        "macd_hist": 0.5,
        "adx": 30.0,
        "di_plus": 25.0,
        "di_minus": 15.0,
        "rsi": 50.0,
        "stoch_k": 50.0,
        "stoch_d": 50.0,
        "bb_lower": 95.0,
        "bb_upper": 105.0,
        "bb_mid": 100.0,
        "bb_width": 0.1,
        "atr": 1.0,
        "vol_ma": 100.0,
        "vol_ratio": 1.0,
        "sr_support": 95.0,
        "sr_resistance": 105.0,
        "dist_to_support_atr": 1.0,
        "dist_to_resistance_atr": 1.0,
    }
    base.update(overrides)
    return pd.DataFrame([base], index=pd.date_range("2026-12-01", periods=1, freq="1h", tz="UTC"))


def two_row_df(prev: dict, last: dict) -> pd.DataFrame:
    """Two rows on top of the full one_row_df defaults, so every column the
    scorers touch exists; tests override only what they exercise."""
    r0 = one_row_df(**prev).iloc[0].to_dict()
    r1 = one_row_df(**last).iloc[0].to_dict()
    return pd.DataFrame([r0, r1], index=pd.date_range("2026-12-01", periods=2, freq="1h", tz="UTC"))


# ── indicators ─────────────────────────────────────────────────────────
def test_enrich_adds_all_indicator_columns():
    from binance_signal_engine import Config, Indicators

    out = Indicators(Config()).enrich(ohlcv_frame())
    for col in (
        "ema_fast",
        "ema_slow",
        "ema_trend",
        "rsi",
        "adx",
        "atr",
        "bb_lower",
        "stoch_k",
        "vol_ratio",
        "sr_support",
        "sr_resistance",
    ):
        assert col in out.columns
    assert not out.isna().any().any()
    assert len(out) < 120  # warmup NaN rows dropped


# ── open candle drop ───────────────────────────────────────────────────
def _bare_client():
    from binance_signal_engine import ExchangeClient

    client = ExchangeClient.__new__(ExchangeClient)

    class FakeX:
        def parse_timeframe(self, tf):
            return 3600

    client.exchange = FakeX()
    return client


def test_open_candle_dropped_completed_kept():
    client = _bare_client()
    now = pd.Timestamp.now(tz="UTC")

    # last candle's close time lands in the future -> still open -> dropped
    idx = pd.date_range(end=now + pd.Timedelta(minutes=30), periods=3, freq="1h")
    df = pd.DataFrame({"close": [1, 2, 3]}, index=idx)
    assert len(client._drop_open_candle(df, "1h")) == 2

    # fully closed window -> untouched
    idx2 = pd.date_range(end=now - pd.Timedelta(hours=2), periods=3, freq="1h")
    df2 = pd.DataFrame({"close": [1, 2, 3]}, index=idx2)
    assert len(client._drop_open_candle(df2, "1h")) == 3


# ── divergence ─────────────────────────────────────────────────────────
def _div_frame(closes, rsis):
    return pd.DataFrame({"close": closes, "rsi": rsis})


def test_divergence_bullish_fires():
    from binance_signal_engine import DivergenceDetector

    closes = [100, 99, 98, 97, 95, 97, 98, 97, 96, 95, 96, 97, 96, 95, 94, 95, 96, 95, 94, 93]
    rsis = [50, 48, 46, 44, 30, 40, 45, 46, 44, 42, 44, 46, 45, 44, 42, 44, 46, 45, 44, 50]
    kind, desc = DivergenceDetector().detect(_div_frame(closes, rsis))
    assert kind == "bullish"
    assert "Bullish RSI divergence" in desc


def test_divergence_bearish_fires():
    from binance_signal_engine import DivergenceDetector

    closes = [100, 101, 102, 103, 108, 104, 103, 104, 105, 104, 103, 104, 105, 106, 107, 106, 105, 106, 107, 109]
    rsis = [50, 52, 54, 56, 70, 60, 58, 57, 58, 57, 56, 57, 58, 59, 58, 57, 58, 57, 58, 55]
    kind, desc = DivergenceDetector().detect(_div_frame(closes, rsis))
    assert kind == "bearish"


def test_divergence_no_new_extreme_is_none():
    from binance_signal_engine import DivergenceDetector

    closes = [100, 99, 98, 97, 96, 97, 98, 97, 96, 95, 96, 97, 96, 95, 94, 95, 96, 95, 94, 96]
    kind, desc = DivergenceDetector().detect(_div_frame(closes, [50.0] * 20))
    assert kind is None and desc == "No divergence detected"


def test_divergence_insufficient_data():
    from binance_signal_engine import DivergenceDetector

    kind, desc = DivergenceDetector().detect(_div_frame([1, 2, 3], [1, 2, 3]))
    assert kind is None and "Insufficient" in desc


# ── scoring ────────────────────────────────────────────────────────────
def test_score_trend_full_bullish():
    from binance_signal_engine import Config, SignalEngine

    score, reasons = SignalEngine(Config()).score_trend(one_row_df())
    assert score == 35.0
    assert any("Price > EMA50" in r for r in reasons)
    assert any("ADX=30.0 strong bullish" in r for r in reasons)


def test_score_trend_full_bearish():
    from binance_signal_engine import Config, SignalEngine

    df = one_row_df(close=80.0, ema_fast=81.0, ema_slow=85.0, ema_trend=90.0, di_plus=10.0, di_minus=28.0)
    score, _ = SignalEngine(Config()).score_trend(df)
    assert score == -35.0


def test_score_momentum_bullish_including_stoch():
    from binance_signal_engine import Bias, Config, Regime, SignalEngine

    prev = one_row_df().iloc[0].to_dict() | {"stoch_k": 20.0, "stoch_d": 25.0, "macd_hist": 0.2}
    df = pd.DataFrame(
        [prev, one_row_df(stoch_k=28.0, stoch_d=25.0).iloc[0].to_dict()],
        index=pd.date_range("2026-12-01", periods=2, freq="h", tz="UTC"),
    )
    score, reasons = SignalEngine(Config()).score_momentum(df, Regime.BULLISH)
    assert score == 10.0 + 5.0 + 8.0  # macd cross + hist + stoch primary
    assert any("Stoch bullish cross" in r for r in reasons)
    assert Bias.NEUTRAL  # keep import used in other modules


def test_score_trigger_rsi_reclaim_bullish_regime():
    from binance_signal_engine import Config, Regime, SignalEngine

    df = two_row_df({"rsi": 30.0}, {"rsi": 36.0})
    score, reasons = SignalEngine(Config()).score_trigger(df, Regime.BULLISH)
    assert score >= 15.0
    assert any("RSI reclaimed" in r for r in reasons)


def test_score_trigger_volume_spike_signed():
    from binance_signal_engine import Config, Regime, SignalEngine

    df = two_row_df({"rsi": 50.0}, {"rsi": 50.0, "vol_ratio": 2.2, "close": 101.0, "open": 100.0})
    score, reasons = SignalEngine(Config()).score_trigger(df, Regime.BULLISH)
    assert score == 5.0
    assert any("Bullish volume spike" in r for r in reasons)


def test_evaluate_strong_bullish_spot():
    from binance_signal_engine import Config, SignalEngine

    sig = SignalEngine(Config()).evaluate(
        one_row_df(), two_row_df({"rsi": 30.0}, {"rsi": 36.0}), two_row_df({"rsi": 30.0}, {"rsi": 36.0})
    )
    assert sig["bias"] == "STRONG BULLISH"
    assert sig["action"] == "BUY"
    assert sig["entry_ready"] is True
    assert sig["regime"] == "bullish"


def test_evaluate_spot_bearish_is_exit_only():
    from binance_signal_engine import Config, SignalEngine

    bear_high = one_row_df(close=80.0, ema_fast=81.0, ema_slow=85.0, ema_trend=90.0, di_plus=10.0, di_minus=28.0)
    sig = SignalEngine(Config()).evaluate(
        bear_high,  # trend: -35
        two_row_df({"macd": -1.0, "macd_signal": 0.0}, {"macd": -1.0, "macd_signal": 0.0}),  # momentum: -15
        two_row_df({}, {}),  # trigger: 0
    )
    assert sig["bias"] == "STRONG BEARISH"
    assert sig["action"] == "SELL / EXIT"
    assert sig["entry_ready"] is False


# ── trade planner ──────────────────────────────────────────────────────
LONG_READY = {"close": 100.0, "atr": 1.0, "sr_support": 99.5, "sr_resistance": 110.0}
SIG_READY = {"bias": "STRONG BULLISH", "entry_ready": True}
SIG_SHORT_READY = {"bias": "STRONG BEARISH", "entry_ready": True}


def test_plan_neutral_side_none():
    from binance_signal_engine import Config, TradePlanner

    plan = TradePlanner(Config()).plan(one_row_df(), {"bias": "NEUTRAL", "entry_ready": False})
    assert plan["plan_status"] == "none"
    assert plan["side"] is None and plan["tradeable"] is False


def test_plan_long_ready_market():
    from binance_signal_engine import Config, TradePlanner

    plan = TradePlanner(Config()).plan(one_row_df(**LONG_READY), SIG_READY)
    assert plan["plan_status"] == "ready"
    assert plan["entry_type"] == "market"
    assert plan["stop_loss"] < plan["entry"] < plan["take_profit"]
    assert plan["effective_risk_reward"] >= 1.2


def test_plan_long_far_from_support_waits_with_limit():
    from binance_signal_engine import Config, TradePlanner

    plan = TradePlanner(Config()).plan(
        one_row_df(close=100.0, atr=1.0, sr_support=95.0, sr_resistance=110.0), SIG_READY
    )
    assert plan["plan_status"] == "waiting"
    assert plan["entry_type"] == "limit"
    assert plan["tradeable"] is True


def test_plan_rejects_tight_resistance():
    from binance_signal_engine import Config, TradePlanner

    plan = TradePlanner(Config()).plan(
        one_row_df(close=100.0, atr=1.0, sr_support=99.5, sr_resistance=100.2), SIG_READY
    )
    assert plan["plan_status"] == "reject"
    assert plan["tradeable"] is False
    assert any("RR" in n for n in plan["notes"])


def test_plan_invalid_zero_atr():
    from binance_signal_engine import Config, TradePlanner

    plan = TradePlanner(Config()).plan(one_row_df(atr=0.0), SIG_READY)
    assert plan["plan_status"] == "invalid"


def test_plan_short_futures_ready():
    from binance_signal_engine import Config, TradePlanner

    cfg = Config(market_type="futures")
    plan = TradePlanner(cfg).plan(
        one_row_df(close=100.0, atr=1.0, sr_support=95.0, sr_resistance=100.5), SIG_SHORT_READY
    )
    assert plan["side"] == "short"
    assert plan["plan_status"] == "ready"
    assert plan["stop_loss"] > plan["entry"] > plan["take_profit"]


def test_plan_bearish_spot_has_no_short():
    from binance_signal_engine import Config, TradePlanner

    plan = TradePlanner(Config()).plan(one_row_df(), SIG_SHORT_READY)  # spot default
    assert plan["side"] is None and plan["plan_status"] == "none"


# ── position sizer ─────────────────────────────────────────────────────
PLAN_OK = {"tradeable": True, "entry": 100.0, "stop_loss": 98.0, "take_profit": 104.0}


def test_sizer_risk_budget_wins():
    from binance_signal_engine import Config, PositionSizer

    out = PositionSizer(Config()).size(dict(PLAN_OK))
    assert out["units"] == pytest.approx(50.0)  # $100 risk / $2 stop distance
    assert out["capped_by_notional_limit"] is False
    assert out["actual_risk"] == pytest.approx(100.0)
    assert out["potential_reward"] == pytest.approx(200.0)


def test_sizer_notional_cap_binds():
    from binance_signal_engine import Config, PositionSizer

    out = PositionSizer(Config(account_balance=1000.0)).size(
        {"tradeable": True, "entry": 100.0, "stop_loss": 99.9, "take_profit": 104.0}
    )
    assert out["units"] == pytest.approx(10.0)  # cap = 1000/100, risk units = 100
    assert out["capped_by_notional_limit"] is True


def test_sizer_lot_rounding_is_not_a_cap():
    """Regression (1.0.4 fix): truncation to exchange step must not flag the cap."""
    from binance_signal_engine import Config, PositionSizer

    class FakeClient:
        def apply_lot_size(self, symbol, units):
            return float(int(units * 1000) / 1000) - 0.001  # shave below risk units

        def get_min_notional(self, symbol):
            return None

    out = PositionSizer(Config(), exchange=FakeClient()).size(dict(PLAN_OK), "BTC/USDT")
    assert out["units"] < 50.0  # rounding happened
    assert out["capped_by_notional_limit"] is False  # but NOT because of the cap


def test_sizer_not_tradeable_all_none():
    from binance_signal_engine import Config, PositionSizer

    out = PositionSizer(Config()).size({"tradeable": False})
    assert all(v is None for v in out.values())


# ── helpers / config / guard ───────────────────────────────────────────
def test_sanitize_for_json_types():
    from binance_signal_engine import Bias, sanitize_for_json

    class E:  # non-serializable object
        def __repr__(self):
            return "E-obj"

    out = sanitize_for_json(
        {
            "ts": pd.Timestamp("2026-12-23 08:00", tz="UTC"),
            "f": np.float64("nan"),
            "i": np.int64(7),
            "bias": Bias.BULLISH,
            "nested": [np.float32(1.5), E()],
        }
    )
    assert out["ts"].startswith("2026-12-23T08:00")
    assert out["f"] is None
    assert out["i"] == 7 and isinstance(out["i"], int)
    assert out["bias"] == "BULLISH"
    assert out["nested"] == [1.5, "E-obj"]


def test_config_from_json_filters_unknown_keys(tmp_path):
    from binance_signal_engine import Config

    f = tmp_path / "c.json"
    f.write_text(json.dumps({"account_balance": 500.0, "totally_bogus": 1}))
    cfg = Config.from_json(str(f))
    assert cfg.account_balance == 500.0
    assert not hasattr(cfg, "totally_bogus")


def test_exchange_client_rejects_unknown_exchange_id():
    from binance_signal_engine import Config, ExchangeClient

    with pytest.raises(ValueError, match="Unknown exchange"):
        ExchangeClient(Config(exchange_id="definitely-not-a-real-venue"))


def test_fetch_ohlcv_retries_network_error(monkeypatch):
    import ccxt
    from binance_signal_engine import Config, ExchangeClient

    monkeypatch.setattr("time.sleep", lambda s: None)
    base_ms = 1_766_000_000_000
    raw = [[base_ms + i * 60_000, 1, 2, 0.5, 1.5, 10] for i in range(5)]

    class FlakyX:
        def __init__(self):
            self.calls = 0

        def parse_timeframe(self, tf):
            return 60

        def fetch_ohlcv(self, symbol, timeframe, limit=None):
            self.calls += 1
            if self.calls == 1:
                raise ccxt.NetworkError("boom")
            return [list(r) for r in raw]

    client = ExchangeClient.__new__(ExchangeClient)
    client.exchange = FlakyX()
    client.max_retries = 3
    client.cfg = Config()
    df = client.fetch_ohlcv("BTC/USDT", "1m", 5)
    assert len(df) == 5 and client.exchange.calls == 2


def test_fetch_ohlcv_raises_after_retries(monkeypatch):
    import ccxt
    from binance_signal_engine import Config, ExchangeClient

    monkeypatch.setattr("time.sleep", lambda s: None)

    class DeadX:
        def parse_timeframe(self, tf):
            return 60

        def fetch_ohlcv(self, *a, **kw):
            raise ccxt.NetworkError("still down")

    client = ExchangeClient.__new__(ExchangeClient)
    client.exchange = DeadX()
    client.max_retries = 2
    client.cfg = Config()
    with pytest.raises(ConnectionError):
        client.fetch_ohlcv("BTC/USDT", "1m", 5)


# ── summary rendering ──────────────────────────────────────────────────
def test_print_summary_full_report(capsys):
    from binance_signal_engine import Config, PositionSizer, TradePlanner, print_summary

    cfg = Config()
    signal = {
        "score": 70.0,
        "trend_score": 35.0,
        "momentum_score": 15.0,
        "trigger_score": 20.0,
        "bias": "STRONG BULLISH",
        "action": "BUY",
        "entry_ready": True,
        "regime": "bullish",
        "reasons": ["Price > EMA50 (1D)"],
    }
    plan = TradePlanner(cfg).plan(one_row_df(**LONG_READY), signal)
    size = PositionSizer(cfg).size(plan)
    report = {"symbol": "BTC/USDT", "market_type": "spot", "signal": signal, "trade_plan": plan, "position_size": size}
    print_summary(report)
    out = capsys.readouterr().out
    assert "BTC/USDT" in out and "STRONG BULLISH" in out
    assert "Trade Plan (READY)" in out and "Position Size" in out


def test_print_summary_error_report(capsys):
    from binance_signal_engine import print_summary

    print_summary({"symbol": "FOO/USDT", "error": "no such market"})
    assert "ERROR: no such market" in capsys.readouterr().out
