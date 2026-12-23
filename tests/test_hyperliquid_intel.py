"""Unit tests for hyperliquid-market-intel. Fixtures use field shapes captured
live from api.hyperliquid.xyz on 2026-12-23; only transport is faked."""

from __future__ import annotations

import json
import urllib.error


def live_shaped_payload():
    meta = {
        "universe": [
            {"szDecimals": 5, "name": "BTC", "maxLeverage": 40, "marginTableId": 56},
            {"szDecimals": 4, "name": "ETH", "maxLeverage": 25},
            {"szDecimals": 1, "name": "kPEPE", "maxLeverage": 10},
            {"szDecimals": 0, "name": "DUST", "maxLeverage": 5},
        ]
    }
    ctxs = [
        {
            "funding": "0.0000125",
            "openInterest": "46472.043",
            "prevDayPx": "44876.0",
            "dayNtlVlm": "4515338305.06",
            "markPx": "47484.8",
            "oraclePx": "47499.0",
            "midPx": "47494.5",
            "premium": "-0.0000842",
            "impactPxs": ["47494.0", "47495.0"],
        },
        {
            "funding": "-0.000325",
            "openInterest": "510000",
            "prevDayPx": "2450.0",
            "dayNtlVlm": "1200000000.0",
            "markPx": "2300.0",
            "oraclePx": "2299.0",
            "midPx": "2300.5",
            "premium": "0.0004",
        },
        {
            "funding": "0.000025",
            "openInterest": "9e9",
            "prevDayPx": "0.55",
            "dayNtlVlm": "80000000.0",
            "markPx": "0.66",
            "oraclePx": "0.655",
        },
        {  # illiquid — must be filtered by movers default
            "funding": "0.0015",
            "openInterest": "10",
            "prevDayPx": "1.0",
            "dayNtlVlm": "350.0",
            "markPx": "9.0",
            "oraclePx": "9.1",
        },
    ]
    return [meta, ctxs]


def fake_fetch(payload=None, error=None):
    def _f(req_payload):
        _f.requests.append(req_payload)
        if error:
            raise error
        return payload if payload is not None else live_shaped_payload()

    _f.requests = []
    return _f


def rows():
    from hyperliquid_intel import build_rows

    return build_rows(live_shaped_payload())


def test_funding_math_hourly_and_annualized():
    btc = next(r for r in rows() if r["coin"] == "BTC")
    assert btc["funding_hourly_pct"] == 0.00125
    assert btc["funding_annualized_pct"] == round(0.0000125 * 24 * 365 * 100, 3)  # ~1.095


def test_derived_fields():
    eth = next(r for r in rows() if r["coin"] == "ETH")
    assert eth["open_interest_usd"] == round(510000 * 2300.0, 2)
    assert eth["change_24h_pct"] == round((2300.0 / 2450.0 - 1) * 100, 3)
    assert eth["premium_pct"] == 0.04


def test_missing_fields_degrade_to_none():
    broken = [{"universe": [{"name": "X"}]}, [{}]]
    from hyperliquid_intel import build_rows

    r = build_rows(broken)[0]
    assert r["mark_px"] is None and r["funding_annualized_pct"] is None and r["coin"] == "X"


def test_bad_payload_raises():
    from hyperliquid_intel import build_rows

    try:
        build_rows({"not": "a list"})
        raise AssertionError("expected ValueError")
    except ValueError:
        pass


def test_summarize_totals_and_extremes():
    from hyperliquid_intel import summarize

    s = summarize(rows())
    assert s["markets"] == 4
    assert s["total_open_interest_usd"] > 1e9
    assert s["most_negative_funding"]["coin"] == "ETH"  # -0.000325/hr is the deepest negative
    assert s["most_positive_funding"]["coin"] == "DUST"  # 0.0015/hr beats kPEPE's 0.000025


def test_overview_sorts_by_abs_funding_and_limits_top():
    from hyperliquid_intel import op_overview

    out = op_overview(rows(), top=2, sort="funding")
    # abs annualized: DUST 1314% > ETH 284.7% > kPEPE 21.9% > BTC 10.95%
    assert [m["coin"] for m in out["markets"]] == ["DUST", "ETH"]
    assert "summary" in out


def test_asset_lookup_and_suggestions():
    from hyperliquid_intel import op_asset

    hit = op_asset(rows(), "btc")
    assert hit["asset"]["coin"] == "BTC"
    miss = op_asset(rows(), "PEP")
    assert "not in Hyperliquid perp universe" in miss["error"]
    assert "kPEPE" in miss["candidates"]


def test_movers_filters_illiquid():
    from hyperliquid_intel import op_movers

    out = op_movers(rows(), min_volume_usd=100_000.0)
    coins = {m["coin"] for m in out["gainers"]} | {m["coin"] for m in out["losers"]}
    assert "DUST" not in coins  # $350 volume filtered out
    assert {"BTC", "ETH", "kPEPE"} <= coins


def test_post_info_constructs_request(monkeypatch):
    import hyperliquid_intel as h

    captured = {}

    class Resp:
        def read(self):
            return b'[{"universe": []}, []]'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data)
        captured["ctype"] = req.get_header("Content-type")
        return Resp()

    monkeypatch.setattr(h.urllib.request, "urlopen", fake_urlopen)
    out = h.post_info({"type": "metaAndAssetCtxs"})
    assert captured["url"] == "https://api.hyperliquid.xyz/info"
    assert captured["body"] == {"type": "metaAndAssetCtxs"}
    assert captured["ctype"] == "application/json"
    assert out == [{"universe": []}, []]


def test_cli_overview_json(monkeypatch, capsys):
    import hyperliquid_intel as h

    fetch = fake_fetch()
    rc = h.main(["overview", "-o", "json", "--top", "3"], fetch=fetch)
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["meta"]["op"] == "overview"
    assert fetch.requests == [{"type": "metaAndAssetCtxs"}]
    assert len(payload["markets"]) == 3


def test_cli_asset_table_and_error_exit(monkeypatch, capsys):
    import hyperliquid_intel as h

    rc = h.main(["asset", "BTC"], fetch=fake_fetch())
    out = capsys.readouterr().out
    assert rc == 0 and "BTC" in out and "mark_px" in out

    rc = h.main(["asset", "NOPE", "-o", "json"], fetch=fake_fetch())
    payload = json.loads(capsys.readouterr().out)
    assert rc == 1 and payload["error"]


def test_cli_network_failure_exits_1(capsys):
    import hyperliquid_intel as h

    def dead(req_payload):
        raise urllib.error.URLError("connection refused")

    rc = h.main(["overview"], fetch=dead)
    assert rc == 1
    assert "connection refused" in capsys.readouterr().err


def test_cli_requires_coin_for_asset(capsys):
    import hyperliquid_intel as h

    rc = h.main(["asset"], fetch=fake_fetch())
    assert rc == 2
    assert "requires a COIN" in capsys.readouterr().err
