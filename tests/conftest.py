"""Shared fixtures: put the skill script on sys.path and provide a fake exchange.

Skill bundles are self-contained folders (ClawHub ships the folder, nothing
else), so tests import the real script file that ships in the bundle — no
installed package, no shared runtime library.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

# Keep the skill bundle clean: pytest imports the shipped script in-place,
# and stray __pycache__ dirs inside skills/ would fail tools/check_bundle.py.
sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "skills" / "market-data-unified" / "scripts"))
sys.path.insert(0, str(ROOT / "skills" / "binance-signal-engine" / "scripts"))


class FakeExchange:
    """Duck-typed stand-in for a ccxt exchange. `raises` maps op -> exception."""

    def __init__(
        self,
        ticker: dict[str, Any] | None = None,
        book: dict[str, Any] | None = None,
        ohlcv: list | None = None,
        funding: dict[str, Any] | None = None,
        raises: dict[str, Exception] | None = None,
    ):
        self._ticker = ticker or {}
        self._book = book or {}
        self._ohlcv = ohlcv or []
        self._funding = funding or {}
        self._raises = raises or {}
        self.calls: list = []

    def _guard(self, op: str) -> None:
        self.calls.append(op)
        if op in self._raises:
            raise self._raises[op]

    def fetch_ticker(self, symbol: str) -> dict[str, Any]:
        self._guard("ticker")
        return dict(self._ticker)

    def fetch_order_book(self, symbol: str, limit: int | None = None) -> dict[str, Any]:
        self._guard("book")
        return dict(self._book)

    def fetch_ohlcv(self, symbol: str, timeframe: str = "1h", limit: int | None = None) -> list:
        self._guard("ohlcv")
        return [list(r) for r in self._ohlcv]

    def fetch_funding_rate(self, symbol: str) -> dict[str, Any]:
        self._guard("funding")
        return dict(self._funding)


BASE_TS = int(datetime(2025, 12, 23, 8, 0, tzinfo=UTC).timestamp() * 1000)
NEXT_TS = int(datetime(2025, 12, 23, 9, 0, tzinfo=UTC).timestamp() * 1000)


@pytest.fixture()
def rich_exchange() -> FakeExchange:
    return FakeExchange(
        ticker={
            "last": "97432.1",
            "bid": 97430.0,
            "ask": "97435.5",
            "percentage": 2.41,
            "high": 98000.0,
            "low": 95000.5,
            "volume": "1234.5",
            "quoteVolume": 1.2e8,
        },
        book={
            "bids": [["97430", "0.5"], [97429.0, 1.25], [97428.0, 2.0]],
            "asks": [("97435.5", 0.75), (97436.0, 1.0)],
        },
        ohlcv=[
            [BASE_TS, 97000, 97200, 96900, 97150, 120],
            [NEXT_TS, 97150, 97500, 97100, 97432.1, 210],
        ],
        funding={"fundingRate": "0.0001", "markPrice": 97400.25, "fundingTimestamp": NEXT_TS},
    )


@pytest.fixture()
def service(rich_exchange):
    from market_data import MarketDataService

    return MarketDataService({"binance": rich_exchange, "okx": rich_exchange})
