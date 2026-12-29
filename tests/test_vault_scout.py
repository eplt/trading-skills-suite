"""Unit tests for hyperliquid-vault-scout. Response shapes captured from live
api.hyperliquid.xyz probing on 2026-12-29; only transport is faked."""

from __future__ import annotations

import json
import urllib.error
from datetime import UTC, datetime, timedelta

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
ADDR = "0x88806a71d74ad0a510b350545c9ae490912f0888"


def ms(days_ago: float) -> int:
    return int((NOW - timedelta(days=days_ago)).timestamp() * 1000)


def fixtures():
    return {
        "clearinghouseState": {
            "assetPositions": [
                {
                    "position": {
                        "coin": "BTC",
                        "szi": "0.5",
                        "entryPx": "44000",
                        "positionValue": "23742.4",
                        "unrealizedPnl": "1742.4",
                        "leverage": {"type": "isolated", "value": 10},
                        "liquidationPx": "40100",
                    }
                },
                {
                    "position": {
                        "coin": "ETH",
                        "szi": "-4.0",
                        "entryPx": "2400",
                        "positionValue": "-9200.0",
                        "unrealizedPnl": "-200.0",
                        "leverage": {"type": "cross", "value": 3},
                        "liquidationPx": "2900",
                    }
                },
                {"position": {"coin": "FLAT", "szi": "0", "positionValue": "0"}},
            ],
            "marginSummary": {"accountValue": "100000", "totalMarginUsed": "3000"},
            "withdrawable": "5000",
        },
        "spotClearinghouseState": {
            "balances": [
                {"coin": "USDC", "total": "1204000", "hold": "100"},
                {"coin": "HYPE", "total": "500"},
                {"coin": "ZERO", "total": "0"},
            ]
        },
        "userFills": [
            {"time": ms(0.5), "coin": "BTC", "side": "B", "px": "47000", "sz": "0.2", "dir": "Open"},
            {"time": ms(10), "coin": "ETH", "side": "A", "px": "2500", "sz": "1", "dir": "Close"},
            {"time": ms(60), "coin": "OLD", "side": "B", "px": "1", "sz": "1", "dir": "Open"},
        ],
        "userRole": {
            "userType": "vault",
            "extraAgents": [{"address": "0xa"}, {"address": "0xb"}],
            "subAccounts": [{"address": "0xc"}],
        },
        "vaultDetails": {"name": "ScoutVault", "withdrawable": "123.4"},
        "perpDexs": [
            None,
            {
                "name": "xyz",
                "fullName": "XYZ",
                "deployer": ADDR,
                "feeRecipient": ADDR,
                "assetToStreamingOiCap": [["xyz:AAOI", "25000000.0"], ["xyz:AAPL", "200000000.0"]],
            },
        ],
    }


def make_fetch(data=None, raises=None):
    def f(payload):
        t = payload["type"]
        if raises and t in raises:
            raise raises[t]
        return (data or fixtures()).get(t)

    return f


def profile(data=None, raises=None):
    from vault_scout import profile_wallet

    return profile_wallet(make_fetch(data, raises), ADDR, NOW)


# ── wallet profiling ───────────────────────────────────────────────────
def test_positions_sorted_by_abs_notional_desc():
    perps = profile()["perps"]
    coins = [p["coin"] for p in perps["positions"]]
    assert coins == ["BTC", "ETH"]
    assert perps["positions"][1]["side"] == "short"
    assert perps["gross_notional_usd"] == 23742.4 + 9200.0


def test_wallet_totals_and_spot():
    prof = profile()
    assert prof["perps"]["account_value_usd"] == 100000.0
    assert prof["perps"]["withdrawable_usd"] == 5000.0
    assert [b["coin"] for b in prof["spot"]["balances"]] == ["USDC", "HYPE"]  # zero filtered


def test_activity_window_and_side_mapping():
    act = profile()["activity"]
    assert act["n_trades"] == 2  # 60-day-old fill excluded
    assert act["unique_coins"] == ["BTC", "ETH"]
    assert act["recent_fills"][0]["side"] == "buy"
    assert act["recent_fills"][1]["side"] == "sell"


def test_identity_vault_and_agents():
    ident = profile()["identity"]
    assert ident["is_vault"] is True
    assert ident["n_extra_agents"] == 2
    assert ident["n_sub_accounts"] == 1


def test_per_request_error_isolation():
    prof = profile(raises={"userRole": urllib.error.URLError("down")})
    assert "userRole" in prof["errors"]
    assert prof["perps"]["n_positions"] == 2  # everything else still populated


# ── vault scouting ─────────────────────────────────────────────────────
def test_scout_vault_passes_details():
    from vault_scout import scout_vault

    out = scout_vault(make_fetch(), ADDR, NOW)
    assert out["vault"]["name"] == "ScoutVault"
    assert "vault account" in out["verdict_hint"]


def test_scout_non_vault_address_says_so():
    from vault_scout import scout_vault

    data = fixtures()
    data["vaultDetails"] = {}
    out = scout_vault(make_fetch(data), ADDR, NOW)
    assert out["vault"] is None
    assert "not (or no longer) a public vault" in out["verdict_hint"]


# ── dexs ───────────────────────────────────────────────────────────────
def test_map_dexs_skips_null_and_totals_caps():
    from vault_scout import map_dexs

    out = map_dexs(make_fetch())
    assert len(out["dexs"]) == 1
    d = out["dexs"][0]
    assert d["name"] == "xyz" and d["n_assets"] == 2
    assert d["total_oi_cap_usd"] == 225000000.0


# ── CLI + validation ───────────────────────────────────────────────────
def test_cli_rejects_bad_address(capsys):
    from vault_scout import main

    assert main(["wallet", "not-an-address"]) == 2
    assert main(["wallet", "0xdeadbeef"]) == 2  # too short
    capsys.readouterr()


def test_cli_wallet_json(tmp_path, capsys):
    from vault_scout import main

    rc = main(["wallet", ADDR, "-o", "json"], fetch=make_fetch())
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["perps"]["n_positions"] == 2
    assert payload["meta"]["cmd"] == "wallet"


def test_cli_vault_table(capsys):
    from vault_scout import main

    rc = main(["vault", ADDR], fetch=make_fetch())
    out = capsys.readouterr().out
    assert rc == 0
    assert "VAULT" in out and "30d activity" in out


def test_cli_all_endpoints_dead_exits_1(capsys):
    from vault_scout import main

    err = urllib.error.URLError("all down")
    rc = main(
        ["wallet", ADDR],
        fetch=make_fetch(
            raises=dict.fromkeys(["clearinghouseState", "spotClearinghouseState", "userFills", "userRole"], err)
        ),
    )
    assert rc == 1
    capsys.readouterr()


def test_cli_dexs_json(capsys):
    from vault_scout import main

    rc = main(["dexs", "-o", "json"], fetch=make_fetch())
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["dexs"][0]["name"] == "xyz"


def test_vault_details_422_means_not_a_vault():
    """Live-probed: HL answers HTTP 422 for vaultDetails on plain addresses."""
    from vault_scout import scout_vault

    err422 = urllib.error.HTTPError("u", 422, "Unprocessable Entity", {}, None)
    out = scout_vault(make_fetch(raises={"vaultDetails": err422}), ADDR, NOW)
    assert out["vault"] is None
    assert "vaultDetails" not in out["errors"]
    assert "not (or no longer) a public vault" in out["verdict_hint"]


def test_empty_user_role_maps_to_default():
    data = fixtures()
    data["userRole"] = {}
    ident = profile(data)["identity"]
    assert ident["user_type"] == "default" and ident["is_vault"] is False
