"""Unit tests for multi-exchange-portfolio. Hermetic — fake exchanges, no network."""

from __future__ import annotations

from conftest import FakeExchange


def balances_exchange():
    return FakeExchange(
        raw={
            "fetch_balance": {
                "BTC": {"free": 0.5, "used": "0.1", "total": 0.6},
                "USDT": {"free": 1000.0},
                "ETH": {"free": "1.5", "total": "1.5"},
                "DOGE": {"free": 0},
                "timestamp": 123,  # junk key a service must tolerate
            },
            "fetch_positions": [
                {
                    "symbol": "BTC/USDT:USDT",
                    "side": "long",
                    "contracts": 0.2,
                    "contractSize": 1,
                    "notional": 9000.0,
                    "markPrice": 45000,
                    "entryPrice": "44000",
                    "unrealizedPnl": 200.0,
                    "leverage": 3,
                },
                {  # zero position must be filtered out
                    "symbol": "ETH/USDT:USDT",
                    "side": None,
                    "contracts": 0,
                    "notional": None,
                    "markPrice": None,
                    "entryPrice": None,
                    "unrealizedPnl": None,
                    "contractSize": None,
                },
            ],
        }
    )


def make_service(bal_exc=None, pricer=None):
    from portfolio import PortfolioService

    return PortfolioService({"binance": bal_exc}, pricer=pricer)


def test_balances_normalize_strings_and_drop_zero():
    svc = make_service(balances_exchange())
    out = svc.balances("binance")
    assert out["error"] is None
    assets = {a["code"]: a for a in out["data"]["assets"]}
    assert assets["BTC"] == {"code": "BTC", "free": 0.5, "used": 0.1, "total": 0.6}
    assert assets["USDT"]["total"] == 1000.0  # total inferred from free
    assert "DOGE" not in assets  # zero balance dropped
    assert "timestamp" not in assets  # non-dict junk skipped


def test_positions_normalize_and_filter_zero():
    out = make_service(balances_exchange()).positions("binance")
    assert out["error"] is None
    assert len(out["data"]) == 1
    pos = out["data"][0]
    assert pos["symbol"] == "BTC/USDT:USDT" and pos["side"] == "long"
    assert pos["entry_price"] == 44000.0 and pos["uPnl"] == 200.0
    assert pos["notional_usd"] == 9000.0


def test_snapshot_totals_priced_and_unpriced():
    pricer = FakeExchange(raw={"fetch_ticker": {"BTC/USDT": {"last": 45000.0}, "ETH/USDT": {"last": 3000.0}}})
    svc = make_service(balances_exchange(), pricer=pricer)
    snap = svc.snapshot(["binance"])
    assert snap["degraded"] is False
    totals = snap["summary"]["asset_totals_usd"]
    assert totals["BTC"] == 0.6 * 45000.0
    assert totals["USDT"] == 1000.0
    assert totals["ETH"] == 1.5 * 3000.0
    assert snap["summary"]["positions"][0]["notional_usd"] == 9000.0
    assert snap["summary"]["unpriced_assets"] == []


def test_snapshot_without_pricer_flags_degraded():
    svc = make_service(balances_exchange())
    snap = svc.snapshot(["binance"])
    assert snap["degraded"] is True
    assert snap["summary"]["total_assets_usd"] is None
    assert sorted(snap["summary"]["unpriced_assets"]) == ["BTC", "ETH", "USDT"]


def test_snapshot_error_row_for_unconfigured_exchange():
    svc = make_service(balances_exchange())
    snap = svc.snapshot(["binance", "bybit"])
    assert snap["exchanges"][1]["error"] == "not configured (missing credentials)"
    assert snap["degraded"] is True


def test_balances_error_isolation():
    from portfolio import PortfolioService

    svc = PortfolioService({"binance": FakeExchange(raw={"fetch_balance": RuntimeError("down")})})
    row = svc.balances("binance")
    assert row["error"].startswith("RuntimeError")


def test_load_credentials_maps_env_per_exchange():
    from portfolio import load_credentials

    env = {
        "BINANCE_API_KEY": "k",
        "BINANCE_API_SECRET": "s",
        "OKX_API_KEY": "k2",
        "OKX_API_SECRET": "s2",
        "OKX_API_PASSPHRASE": "p2",
        "HYPERLIQUID_PRIVATE_KEY": "0xabc",
    }
    creds = load_credentials(env)
    assert creds["binance"]["apiKey"] == "k" and creds["binance"]["secret"] == "s"
    assert creds["okx"]["password"] == "p2"
    assert creds["hyperliquid"]["privateKey"] == "0xabc"
    assert "bybit" not in creds  # incomplete pair -> absent
    assert "options" in creds["binance"]  # portfolio defaults to spot+future visibility


def test_load_credentials_empty_env():
    from portfolio import load_credentials

    assert load_credentials({}) == {}


def test_cli_snapshot_json_end_to_end(monkeypatch, capsys):
    import json as jsonlib

    import portfolio

    monkeypatch.setattr(portfolio, "EXCHANGE_CLASSES", {"binance": lambda cfg: balances_exchange()})
    monkeypatch.setattr(portfolio, "load_credentials", lambda env=None: {"binance": {}})
    monkeypatch.setattr(portfolio.os, "environ", {})
    rc = portfolio.main(["snapshot", "-o", "json"])
    payload = jsonlib.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["meta"]["op"] == "snapshot"
    assert payload["exchanges"][0]["exchange"] == "binance"


def test_cli_no_credentials_exits_1(monkeypatch, capsys):
    import portfolio

    monkeypatch.setattr(portfolio, "load_credentials", lambda env=None: {})
    rc = portfolio.main(["snapshot"])
    assert rc == 2
    assert "No exchange credentials" in capsys.readouterr().err
