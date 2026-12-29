"""Unit tests for trading-risk-rails. Fully offline — the skill itself is too."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)


def cfg(**overrides):
    from risk_rails import RiskConfig

    allowed = set(RiskConfig.__dataclass_fields__)
    return RiskConfig(**{k: v for k, v in overrides.items() if k in allowed})


def engine(state=None, **cfg_overrides):
    from risk_rails import RiskEngine

    return RiskEngine(
        cfg(**cfg_overrides),
        state or {"orders_today": 0, "daily_pnl_usd": 0.0, "last_entry": {}, "open_symbols": []},
        NOW,
    )


# ── config ─────────────────────────────────────────────────────────────
def test_defaults_when_no_config():
    c, note = cfg_load(None)
    assert c.max_notional_per_trade_usd == 1000.0
    assert "defaults" in note


def cfg_load(path):
    from risk_rails import RiskConfig

    return RiskConfig.load(path)


def test_config_file_filters_unknown_keys(tmp_path):
    f = tmp_path / "r.json"
    f.write_text(json.dumps({"max_leverage": 3, "bogus_key": 1}))
    c, note = cfg_load(str(f))
    assert c.max_leverage == 3
    assert "bogus_key" in note


# ── check verdicts ─────────────────────────────────────────────────────
def test_clean_order_allows():
    r = engine().check("binance", "BTC/USDT", 500)
    assert r["verdict"] == "ALLOW" and r["reasons"] == []


def test_notional_and_pct_and_leverage_all_bind():
    r = engine(account_balance_usd=1000).check("binance", "BTC/USDT", 1500)
    joined = " | ".join(r["reasons"])
    assert r["verdict"] == "DENY"
    assert "cap" in joined and "% of account" in joined and "leverage 1.50x" in joined


def test_zero_and_negative_notional_denied():
    assert engine().check("binance", "BTC/USDT", 0)["verdict"] == "DENY"
    assert any("positive" in x for x in engine().check("binance", "BTC/USDT", -5)["reasons"])


def test_venue_and_quote_allowlists():
    e = engine(allowed_venues=["hyperliquid"], allowed_quote_assets=["USDC"])
    r = e.check("binance", "BTC/USDT:USDT", 100)
    joined = " | ".join(r["reasons"])
    assert "venue 'binance'" in joined and "quote asset 'USDT'" in joined


def test_short_blocked():
    assert any("blocked" in x for x in engine(block_shorts=True).check("binance", "BTC/USDT", 100, "short")["reasons"])


def test_daily_order_limit():
    r = engine(state={"orders_today": 20, "daily_pnl_usd": 0, "last_entry": {}, "open_symbols": []}).check(
        "binance", "BTC/USDT", 100
    )
    assert any("daily order limit" in x for x in r["reasons"])


def test_daily_loss_circuit_breaker():
    r = engine(state={"orders_today": 0, "daily_pnl_usd": -250, "last_entry": {}, "open_symbols": []}).check(
        "binance", "BTC/USDT", 100
    )
    assert any("CIRCUIT BREAKER" in x for x in r["reasons"])


def test_cooldown_blocks_reentry():
    st = {
        "orders_today": 0,
        "daily_pnl_usd": 0,
        "last_entry": {"BTC/USDT": (NOW - timedelta(hours=1)).isoformat()},
        "open_symbols": ["BTC/USDT"],
    }
    r = engine(state=st).check("binance", "BTC/USDT", 100)
    assert any("cooldown" in x for x in r["reasons"])


def test_cooldown_expired_allows():
    st = {
        "orders_today": 0,
        "daily_pnl_usd": 0,
        "last_entry": {"BTC/USDT": (NOW - timedelta(hours=5)).isoformat()},
        "open_symbols": ["BTC/USDT"],
    }
    assert engine(state=st).check("binance", "BTC/USDT", 100)["verdict"] == "ALLOW"  # same symbol = not "new"


def test_max_open_positions_only_for_new_symbols():
    st = {"orders_today": 0, "daily_pnl_usd": 0, "last_entry": {}, "open_symbols": ["A/USDT"]}
    e = engine(state=st, max_open_positions=1)
    assert any("open positions" in x for x in e.check("binance", "NEW/USDT", 100)["reasons"])
    assert e.check("binance", "A/USDT", 100)["verdict"] == "ALLOW"  # adding to existing position OK


def test_leverage_boundary_equal_to_max_passes():
    # isolate the leverage rule: pct + notional caps widened, leverage exactly at max
    r = engine(
        account_balance_usd=1000, max_leverage=1.0, max_position_pct_of_account=100.0, max_notional_per_trade_usd=1000.0
    ).check("binance", "BTC/USDT", 1000)
    assert r["verdict"] == "ALLOW"


# ── state lifecycle ────────────────────────────────────────────────────
def test_daily_rollover_resets_counters_keeps_positions():

    old = {
        "date": "2026-12-28",
        "orders_today": 19,
        "daily_pnl_usd": -180,
        "last_entry": {"X/USDT": "2026-12-28T10:00:00+00:00"},
        "open_symbols": ["BTC/USDT"],
    }
    new = load_state_from(old)
    assert new["date"] == "2026-12-29"
    assert new["orders_today"] == 0 and new["daily_pnl_usd"] == 0.0
    assert new["open_symbols"] == ["BTC/USDT"]
    # regression (audit SDI-4 family): cooldown history survives the UTC rollover
    assert new["last_entry"] == {"X/USDT": "2026-12-28T10:00:00+00:00"}


def load_state_from(stored):
    """Exercise load_state's rollover through a real temp file."""
    import tempfile
    from pathlib import Path

    from risk_rails import load_state

    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "state.json"
        f.write_text(json.dumps(stored))
        return load_state(f, NOW)


def test_corrupt_state_falls_back_to_fresh():
    import tempfile
    from pathlib import Path

    from risk_rails import load_state

    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "state.json"
        f.write_text("{not json")
        assert load_state(f, NOW)["orders_today"] == 0


# ── plan ingestion ─────────────────────────────────────────────────────
def test_order_from_signal_engine_report_shape():
    from risk_rails import order_from_plan

    report = {
        "symbol": "BTC/USDT",
        "market_type": "spot",
        "trade_plan": {"side": "long", "tradeable": True},
        "position_size": {"notional": 632.34},
        "backtest_row": {},
    }
    order, notes = order_from_plan(report)
    assert order == {"venue": "binance", "symbol": "BTC/USDT", "side": "long", "notional_usd": 632.34}
    assert any("assumed 'binance'" in n for n in notes)


def test_order_from_plan_list_and_error_handling():
    from risk_rails import order_from_plan

    good = {"symbol": "ETH/USDT", "trade_plan": {"side": "long"}, "position_size": {"notional": 50}}
    order, _ = order_from_plan([{"symbol": "X", "error": "boom"}, good])
    assert order["symbol"] == "ETH/USDT"
    try:
        order_from_plan({"error": "all failed"})
        raise AssertionError
    except ValueError:
        pass
    try:
        order_from_plan({"symbol": "BTC/USDT", "trade_plan": {}, "position_size": {}})
        raise AssertionError("expected ValueError for missing notional")
    except ValueError as e:
        assert "notional" in str(e)


# ── CLI ────────────────────────────────────────────────────────────────
def test_cli_check_exit_codes(tmp_path, capsys):
    from risk_rails import main

    state = str(tmp_path / "s.json")
    rc = main(["check", "--state", state, "--symbol", "BTC/USDT", "--notional", "500", "-o", "json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "ALLOW"

    rc = main(["check", "--state", state, "--symbol", "BTC/USDT", "--notional", "99999"])
    assert rc == 1
    assert "DENY" in capsys.readouterr().out


def test_cli_plan_file_flows_into_ledger(tmp_path, capsys):
    from risk_rails import main

    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps({"symbol": "BTC/USDT", "trade_plan": {"side": "long"}, "position_size": {"notional": 500}})
    )
    state = str(tmp_path / "s.json")
    assert main(["check", "--state", state, "--plan", str(plan), "-o", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["venue"] == "binance"

    # record the open position, then re-check: cooldown should now deny
    assert main(["record", "--state", state, "--order", "--open", "BTC/USDT"]) == 0
    capsys.readouterr()
    rc = main(["check", "--state", state, "--plan", str(plan), "-o", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 1 and any("cooldown" in r for r in payload["reasons"])

    # closing the position + a loss big enough trips the breaker
    main(["record", "--state", state, "--close", "BTC/USDT", "--pnl", "-500"])
    capsys.readouterr()
    assert main(["check", "--state", state, "--symbol", "SOL/USDT", "--notional", "100"]) == 1
    assert "CIRCUIT BREAKER" in capsys.readouterr().out


def test_cli_status_json(tmp_path, capsys):
    from risk_rails import main

    rc = main(["status", "--state", str(tmp_path / "s.json"), "-o", "json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and "config" in out and "state" in out


def test_cli_usage_errors(tmp_path, capsys):
    from risk_rails import main

    assert main(["check", "--state", str(tmp_path / "s.json")]) == 2  # no symbol/notional/plan
    assert (
        main(
            [
                "check",
                "--state",
                str(tmp_path / "s.json"),
                "--config",
                str(tmp_path / "nope.json"),
                "--symbol",
                "BTC/USDT",
                "--notional",
                "10",
            ]
        )
        == 2
    )
    assert "error loading config" in capsys.readouterr().err


def test_state_write_is_atomic(tmp_path):
    from pathlib import Path

    from risk_rails import save_state

    f = tmp_path / "deep" / "nested" / "state.json"
    save_state(f, {"date": "x"})
    assert f.is_file() and not f.with_suffix(".tmp").exists()
    assert json.loads(Path(f).read_text()) == {"date": "x"}


# ── audit SDI-4 regressions: resets must not silently disarm safeguards ───
def rec(main, args, capsys):
    """Run a record/status command and flush its stdout so the NEXT capture is clean."""
    rc = main(args)
    capsys.readouterr()
    return rc


def run_json(main, args, capsys):
    rc = main(args)
    out = capsys.readouterr().out
    return rc, json.loads(out)


def test_daily_reset_preserves_positions_and_cooldown(tmp_path, capsys):
    from risk_rails import main

    state = str(tmp_path / "s.json")
    rec(main, ["record", "--state", state, "--order", "--open", "BTC/USDT", "--pnl", "-50"], capsys)
    assert rec(main, ["record", "--state", state, "--reset"], capsys) == 0

    _, out = run_json(main, ["status", "--state", state, "-o", "json"], capsys)
    assert out["state"]["orders_today"] == 0 and out["state"]["daily_pnl_usd"] == 0.0

    # enforcement data survived the reset: same-symbol re-entry must still DENY on cooldown
    rc, payload = run_json(
        main, ["check", "--state", state, "--symbol", "BTC/USDT", "--notional", "100", "-o", "json"], capsys
    )
    assert rc == 1 and any("cooldown" in r for r in payload["reasons"])


def test_full_reset_is_the_only_wipe(tmp_path, capsys):
    from risk_rails import main

    state = str(tmp_path / "s.json")
    rec(main, ["record", "--state", state, "--order", "--open", "BTC/USDT"], capsys)
    assert rec(main, ["record", "--state", state, "--full-reset"], capsys) == 0
    _, out = run_json(main, ["status", "--state", state, "-o", "json"], capsys)
    assert out["state"]["open_symbols"] == [] and out["state"]["last_entry"] == {}


def test_max_positions_still_bind_after_daily_reset(tmp_path, capsys):
    """The dangerous scenario: full position book + daily reset must NOT enable overflow."""
    from risk_rails import main

    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"max_open_positions": 2}))
    state = str(tmp_path / "s.json")
    for sym in ("A/USDT", "B/USDT"):
        rec(main, ["record", "--state", state, "--open", sym], capsys)
    rec(main, ["record", "--state", state, "--reset"], capsys)

    rc, payload = run_json(
        main,
        ["check", "--config", str(cfg), "--state", state, "--symbol", "C/USDT", "--notional", "100", "-o", "json"],
        capsys,
    )
    assert rc == 1 and any("open positions at limit" in r for r in payload["reasons"])

    # ...while the already-open symbols remain properly bookable (no phantom limit for them)
    # existing position A/USDT is at its cooldown (just opened) -> denied by COOLDOWN,
    # not silently allowed: proof the safeguard itself survived the reset
    rc, payload = run_json(
        main,
        ["check", "--config", str(cfg), "--state", state, "--symbol", "A/USDT", "--notional", "100", "-o", "json"],
        capsys,
    )
    assert rc == 1 and any("cooldown" in r for r in payload["reasons"])
