"""Unit tests for market-data-unified. No network — FakeExchange only."""

from __future__ import annotations

import json

import pytest


def test_ticker_normalizes_strings_to_floats(service):
    row = service.ticker("binance", "BTC/USDT")
    assert row["error"] is None
    d = row["data"]
    assert d["last"] == pytest.approx(97432.1)
    assert d["volume_base_24h"] == pytest.approx(1234.5)


def test_ticker_spread_computed(service):
    d = service.ticker("binance", "BTC/USDT")["data"]
    expected = (97435.5 - 97430.0) / ((97435.5 + 97430.0) / 2.0) * 100.0
    assert d["spread_pct"] == pytest.approx(expected, abs=1e-3)


def test_ticker_missing_fields_are_none_not_crash(rich_exchange):
    from market_data import MarketDataService

    bare = MarketDataService({"x": type("E", (), {"fetch_ticker": staticmethod(lambda s: {})})()})
    d = bare.ticker("x", "BTC/USDT")
    assert d["error"] is None
    assert d["data"]["last"] is None
    assert d["data"]["spread_pct"] is None


def test_unknown_exchange_returns_error_row(service):
    row = service.ticker("mexc", "BTC/USDT")
    assert row["data"] is None
    assert "unsupported exchange" in row["error"]


def test_exchange_exception_isolated(rich_exchange):
    import ccxt
    from market_data import MarketDataService

    broken = MarketDataService({"binance": FakeTickerBoom()})
    row = broken.ticker("binance", "BTC/USDT")
    assert row["data"] is None
    assert "ExchangeNotAvailable" in row["error"]
    assert ccxt  # keep import meaningful


class FakeTickerBoom:
    def fetch_ticker(self, symbol):
        import ccxt

        raise ccxt.ExchangeNotAvailable("venue down")


def test_orderbook_depth_clamp_and_casts(service):
    d = service.orderbook("binance", "BTC/USDT", depth=2)["data"]
    assert len(d["bids"]) == 2 and len(d["asks"]) == 2
    assert d["bids"][0] == [97430.0, 0.5]
    assert d["best_ask"] == pytest.approx(97435.5)
    assert d["mid"] == pytest.approx((97430.0 + 97435.5) / 2.0)


def test_ohlcv_iso_timestamps_and_meta(service):
    d = service.ohlcv("binance", "BTC/USDT", "1h", 10)["data"]
    assert d["count"] == 2
    assert d["rows"][0][0] == "2025-12-23T08:00:00+00:00"
    assert d["last_close"] == pytest.approx(97432.1)
    assert d["timeframe"] == "1h"


def test_funding_rate_pct_conversion(service):
    d = service.funding("binance", "BTC/USDT:USDT")["data"]
    assert d["funding_rate"] == pytest.approx(0.0001)
    assert d["funding_rate_pct"] == pytest.approx(0.01)
    assert d["mark_price"] == pytest.approx(97400.25)
    assert d["next_funding_time"] == "2025-12-23T09:00:00+00:00"


def test_nan_and_junk_values_become_none(rich_exchange):
    from market_data import fnum

    assert fnum(float("nan")) is None
    assert fnum(float("inf")) is None
    assert fnum("not-a-number") is None
    assert fnum(None) is None
    assert fnum("3.5") == 3.5


# ── compare ────────────────────────────────────────────────────────────
def test_compare_picks_best_bid_ask(rich_exchange):
    from conftest import FakeExchange
    from market_data import MarketDataService

    worse = FakeExchange(ticker={"bid": 97400.0, "ask": 97500.0, "last": 97450.0})
    svc = MarketDataService({"binance": rich_exchange, "bybit": worse})
    out = svc.compare_tickers("BTC/USDT", ["binance", "bybit"])
    s = out["summary"]
    assert s["best_bid"] == pytest.approx(97430.0) and s["best_bid_exchange"] == "binance"
    assert s["best_ask"] == pytest.approx(97435.5) and s["best_ask_exchange"] == "binance"
    assert s["tickers_ok"] == 2 and s["tickers_failed"] == 0


def test_compare_survives_dead_venue(rich_exchange):
    from conftest import FakeExchange
    from market_data import MarketDataService

    dead = FakeExchange(raises={"ticker": RuntimeError("boom")})
    svc = MarketDataService({"binance": rich_exchange, "okx": dead})
    out = svc.compare_tickers("BTC/USDT", ["binance", "okx"])
    assert out["summary"]["tickers_ok"] == 1 and out["summary"]["tickers_failed"] == 1
    assert out["results"][1]["error"].startswith("RuntimeError")


# ── CLI ────────────────────────────────────────────────────────────────
def _patch_registry(monkeypatch, fake):
    import market_data

    monkeypatch.setattr(market_data, "EXCHANGE_CLASSES", {"binance": lambda *a, **kw: fake})
    return market_data


def test_cli_json_output_structure(monkeypatch, rich_exchange, capsys):
    _patch_registry(monkeypatch, rich_exchange)
    from market_data import main

    rc = main(["ticker", "BTC/USDT", "ETH/USDT", "-x", "binance", "-o", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["meta"]["op"] == "ticker"
    assert [r["symbol"] for r in payload["results"]] == ["BTC/USDT", "ETH/USDT"]


def test_cli_exit_code_one_on_error_rows(monkeypatch, rich_exchange, capsys):
    market_data = _patch_registry(monkeypatch, rich_exchange)
    rc = market_data.main(["ticker", "BTC/USDT", "-x", "nope", "-o", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert payload["results"][0]["error"] is not None


def test_cli_rejects_bad_timeframe(monkeypatch, rich_exchange):
    market_data = _patch_registry(monkeypatch, rich_exchange)
    assert market_data.main(["ohlcv", "BTC/USDT", "-tf", "7s"]) == 2


def test_cli_rejects_multi_symbol_compare(monkeypatch, rich_exchange):
    market_data = _patch_registry(monkeypatch, rich_exchange)
    assert market_data.main(["compare", "BTC/USDT", "ETH/USDT"]) == 2


def test_cli_table_output_smoke(monkeypatch, rich_exchange, capsys):
    market_data = _patch_registry(monkeypatch, rich_exchange)
    rc = market_data.main(["ticker", "BTC/USDT", "-x", "binance"])
    out = capsys.readouterr().out
    assert rc == 0 and "binance" in out and "last=" in out


def test_build_service_passes_config_positionally(monkeypatch):
    """Regression: ccxt takes ONE positional config dict, not **kwargs."""
    import market_data

    seen = {}

    def spy(config=None, **kw):
        seen["config"] = config
        seen["kwargs"] = kw
        return rich_stub()

    monkeypatch.setattr(market_data, "EXCHANGE_CLASSES", {"binance": spy, "bybit": spy, "okx": spy, "hyperliquid": spy})
    market_data.build_service("spot", None)
    assert seen["kwargs"] == {}, "config must not be passed as kwargs"
    assert seen["config"].get("enableRateLimit") is True


def rich_stub():
    from conftest import FakeExchange

    return FakeExchange()
