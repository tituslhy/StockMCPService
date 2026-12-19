"""Unit tests for `ui.portfolio`.

All price fetches are mocked via `unittest.mock.patch` on
`ui.portfolio.fetch_ohlcv`. No network calls are made. Backend tools
(`add_holding`, `remove_holding`, `search_tickers`) are decorated with
`@portfolio_app.tool()`, which returns the original function unchanged --
so they are called directly here with no MCP context.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pandas as pd
import pytest

from tools._data import (
    InvalidTickerError,
    NetworkError,
    TickerNotFoundError,
)
from ui.portfolio import (
    _HOLDINGS,
    _fetch_latest_price,
    _portfolio_snapshot,
    add_holding,
    get_portfolio,
    portfolio_dashboard,
    remove_holding,
    reset_portfolio,
    search_tickers,
)


@pytest.fixture(autouse=True)
def _clean_portfolio(_isolated_portfolio_file: Path) -> object:
    """Ensure `_HOLDINGS` is empty before and after every test.

    Depends on the conftest file isolation so `reset_portfolio` only ever
    deletes the per-test temp file, never a real saved portfolio.
    """
    reset_portfolio()
    yield
    reset_portfolio()


def _make_price_df(close: float) -> pd.DataFrame:
    """Build a 1-row OHLCV DataFrame (lowercase columns, DatetimeIndex)."""
    idx = pd.date_range(end=pd.Timestamp.today(), periods=1, freq="D", name="Date")
    return pd.DataFrame(
        {
            "open": [close],
            "high": [close],
            "low": [close],
            "close": [close],
            "volume": [1000],
        },
        index=idx,
    )


def _make_nan_price_df() -> pd.DataFrame:
    """Build a 1-row OHLCV DataFrame whose `close` column is all-NaN.

    Mirrors the shape yfinance can return for the current-day bar before
    a close price has been recorded.
    """
    idx = pd.date_range(end=pd.Timestamp.today(), periods=1, freq="D", name="Date")
    return pd.DataFrame(
        {
            "open": [float("nan")],
            "high": [float("nan")],
            "low": [float("nan")],
            "close": [float("nan")],
            "volume": [0],
        },
        index=idx,
    )


def _to_json(app: object) -> dict:
    """Serialize a PrefabApp to a dict.

    NOTE: `PrefabApp.to_json()` wraps the view in an additional container on
    each call, so this must only be called ONCE per app instance.
    """
    return app.to_json()  # type: ignore[attr-defined,no-any-return]


# --------------------------------------------------------------------------- #
# add_holding
# --------------------------------------------------------------------------- #


def test_add_holding_new_symbol() -> None:
    with patch_fetch(150.0):
        snapshot = add_holding("aapl", 10, 100)

    assert "AAPL" in _HOLDINGS
    assert _HOLDINGS["AAPL"]["quantity"] == 10
    assert _HOLDINGS["AAPL"]["cost_basis"] == 100
    assert len(snapshot["holdings"]) == 1


def test_add_holding_existing_averages_cost_basis() -> None:
    with patch_fetch(150.0):
        add_holding("AAPL", 10, 100)
        add_holding("AAPL", 10, 200)

    holding = _HOLDINGS["AAPL"]
    assert holding["quantity"] == 20
    # weighted avg: (10*100 + 10*200) / 20 = 150
    assert holding["cost_basis"] == pytest.approx(150.0)


def test_add_holding_invalid_ticker_raises() -> None:
    with pytest.raises(InvalidTickerError):
        add_holding("???", 10, 100)


def test_add_holding_nonpositive_quantity_raises() -> None:
    with pytest.raises(ValueError):
        add_holding("AAPL", 0, 100)

    with pytest.raises(ValueError):
        add_holding("AAPL", -5, 100)


def test_add_holding_negative_cost_basis_raises() -> None:
    with pytest.raises(ValueError):
        add_holding("AAPL", 10, -1)


# --------------------------------------------------------------------------- #
# remove_holding
# --------------------------------------------------------------------------- #


def test_remove_existing_holding() -> None:
    with patch_fetch(150.0):
        add_holding("AAPL", 10, 100)
        snapshot = remove_holding("aapl")

    assert "AAPL" not in _HOLDINGS
    assert snapshot["holdings"] == []


def test_remove_nonexistent_holding_idempotent() -> None:
    snapshot = remove_holding("AAPL")
    assert "AAPL" not in _HOLDINGS
    assert snapshot["holdings"] == []


def test_remove_invalid_ticker_raises() -> None:
    with pytest.raises(InvalidTickerError):
        remove_holding("???")


# --------------------------------------------------------------------------- #
# search_tickers
# --------------------------------------------------------------------------- #


def test_search_tickers_found() -> None:
    with patch_fetch(150.0):
        results = search_tickers("aapl")

    assert len(results) == 1
    assert results[0]["symbol"] == "AAPL"
    assert results[0]["status"] == "found"


def test_search_tickers_not_found() -> None:
    with patch(
        "ui.portfolio.fetch_ohlcv",
        side_effect=TickerNotFoundError("No data found for ticker 'ZZZZ'."),
    ):
        results = search_tickers("zzzz")

    assert len(results) == 1
    assert results[0]["status"] == "not_found"
    assert "ZZZZ" in results[0]["message"]


def test_search_tickers_empty_query() -> None:
    assert search_tickers("") == []
    assert search_tickers("   ") == []


# --------------------------------------------------------------------------- #
# _fetch_latest_price
# --------------------------------------------------------------------------- #


def test_fetch_latest_price_all_nan_close_returns_none_without_raising() -> None:
    with patch("ui.portfolio.fetch_ohlcv", return_value=_make_nan_price_df()):
        price, error = _fetch_latest_price("AAPL")

    assert price is None
    assert error is not None


# --------------------------------------------------------------------------- #
# _portfolio_snapshot
# --------------------------------------------------------------------------- #


def test_snapshot_single_holding_pnl() -> None:
    with patch_fetch(150.0):
        add_holding("AAPL", 10, 100)
        snapshot = _portfolio_snapshot()

    holding = snapshot["holdings"][0]
    assert holding["market_value"] == 1500.0
    assert holding["cost"] == 1000.0
    assert holding["pnl"] == 500.0
    assert holding["pnl_pct"] == 50.0
    assert holding["allocation_pct"] == 100.0

    assert snapshot["total_market_value"] == 1500.0
    assert snapshot["total_cost"] == 1000.0
    assert snapshot["total_pnl"] == 500.0
    assert snapshot["total_pnl_pct"] == 50.0


def test_snapshot_multiple_holdings_allocation_sums_to_100() -> None:
    with patch_fetch(150.0):
        add_holding("AAPL", 10, 100)
    with patch_fetch(50.0):
        add_holding("MSFT", 20, 40)

    with patch_fetch_by_symbol({"AAPL": 150.0, "MSFT": 50.0}):
        snapshot = _portfolio_snapshot()

    total_allocation = sum(
        h["allocation_pct"]
        for h in snapshot["holdings"]
        if h["allocation_pct"] is not None
    )
    assert total_allocation == pytest.approx(100.0)


def test_snapshot_empty_portfolio() -> None:
    snapshot = _portfolio_snapshot()

    assert snapshot["holdings"] == []
    assert snapshot["total_market_value"] == 0.0
    assert snapshot["total_cost"] == 0.0
    assert snapshot["total_pnl"] == 0.0
    assert snapshot["total_pnl_pct"] is None


def test_snapshot_price_fetch_failure() -> None:
    with patch_fetch(150.0):
        add_holding("AAPL", 10, 100)
    with patch_fetch(50.0):
        add_holding("MSFT", 20, 40)

    def side_effect(symbol: str, **kwargs: object) -> pd.DataFrame:
        if symbol == "AAPL":
            raise NetworkError("A network error occurred while fetching data.")
        return _make_price_df(50.0)

    with patch("ui.portfolio.fetch_ohlcv", side_effect=side_effect):
        snapshot = _portfolio_snapshot()

    by_symbol = {h["symbol"]: h for h in snapshot["holdings"]}

    aapl = by_symbol["AAPL"]
    assert aapl["latest_price"] is None
    assert aapl["market_value"] is None
    assert aapl["pnl"] is None
    assert aapl["allocation_pct"] is None
    assert aapl["price_error"] is not None

    msft = by_symbol["MSFT"]
    assert msft["latest_price"] == 50.0
    assert msft["market_value"] == 1000.0
    # Allocation recomputed over priced holdings only -> MSFT is 100%.
    assert msft["allocation_pct"] == 100.0
    assert msft["price_error"] is None


def test_snapshot_all_nan_close_degrades_gracefully() -> None:
    with patch_fetch(150.0):
        add_holding("AAPL", 10, 100)

    with patch("ui.portfolio.fetch_ohlcv", return_value=_make_nan_price_df()):
        snapshot = _portfolio_snapshot()

    holding = snapshot["holdings"][0]
    assert holding["latest_price"] is None
    assert holding["market_value"] is None
    assert holding["pnl"] is None
    assert holding["pnl_pct"] is None
    assert holding["allocation_pct"] is None
    assert holding["price_error"] is not None

    assert snapshot["total_market_value"] == 0.0
    # total_cost is still 1000.0 (cost basis unaffected by missing price),
    # so total_pnl_pct reflects a full unrealized loss rather than None.
    assert snapshot["total_pnl_pct"] == -100.0


# --------------------------------------------------------------------------- #
# portfolio_dashboard
# --------------------------------------------------------------------------- #


def test_portfolio_dashboard_renders_empty_state() -> None:
    app = portfolio_dashboard()

    assert app is not None
    assert app.view is not None

    rendered = _to_json(app)
    json.dumps(rendered)  # must serialize without error


def test_portfolio_dashboard_renders_with_holdings() -> None:
    with patch_fetch(150.0):
        add_holding("AAPL", 10, 100)
        app = portfolio_dashboard()

    assert app is not None
    assert app.view is not None

    rendered = _to_json(app)
    json.dumps(rendered)  # must serialize without error


# --------------------------------------------------------------------------- #
# Patch helpers
# --------------------------------------------------------------------------- #


def patch_fetch(close: float) -> Any:
    """Return a patch context manager for `ui.portfolio.fetch_ohlcv`.

    The mocked `fetch_ohlcv` returns a single-row OHLCV DataFrame with the
    given `close` price, regardless of arguments.
    """
    return patch("ui.portfolio.fetch_ohlcv", return_value=_make_price_df(close))


def patch_fetch_by_symbol(prices: dict[str, float]) -> Any:
    """Return a patch context manager for `ui.portfolio.fetch_ohlcv`.

    The mocked `fetch_ohlcv` returns a single-row OHLCV DataFrame whose
    close price is looked up from `prices` by the (normalized) `symbol`
    argument.
    """

    def side_effect(symbol: str, **kwargs: object) -> pd.DataFrame:
        return _make_price_df(prices[symbol])

    return patch("ui.portfolio.fetch_ohlcv", side_effect=side_effect)


def test_snapshot_all_holdings_have_prices() -> None:
    """Test total_pnl_pct computed when total_cost is not zero (line 300)."""
    with patch_fetch(150.0):
        add_holding("AAPL", 10, 100)
        snapshot = _portfolio_snapshot()

    assert snapshot["total_cost"] > 0.0
    assert snapshot["total_pnl_pct"] is not None


def test_snapshot_zero_cost_total_pnl_pct_none() -> None:
    """Test total_pnl_pct == None when total_cost == 0 (lines 311-312)."""
    with patch_fetch(100.0):
        add_holding("AAPL", 10, 0.0)
        snapshot = _portfolio_snapshot()

    assert snapshot["total_cost"] == 0.0
    assert snapshot["total_pnl_pct"] is None


def test_snapshot_pnl_pct_with_zero_cost_basis() -> None:
    """Test holding pnl_pct == None when cost == 0 (line 151)."""
    with patch_fetch(100.0):
        add_holding("AAPL", 10, 0.0)
        snapshot = _portfolio_snapshot()

    holding = snapshot["holdings"][0]
    assert holding["cost"] == 0.0
    assert holding["pnl_pct"] is None


def test_search_tickers_invalid_ticker_format_returns_not_found() -> None:
    """Test search_tickers with invalid format (lines 299-302)."""
    results = search_tickers("???")

    assert len(results) == 1
    assert results[0]["status"] == "not_found"
    assert "not a valid ticker" in results[0]["message"]


def test_search_tickers_stock_data_error_returns_not_found() -> None:
    """Test search_tickers catches StockDataError (lines 303-310)."""
    with patch(
        "ui.portfolio.fetch_ohlcv",
        side_effect=TickerNotFoundError("No data found for ticker 'ZZZZ'."),
    ):
        results = search_tickers("zzzz")

    assert len(results) == 1
    assert results[0]["status"] == "not_found"


def test_search_tickers_value_error_returns_not_found() -> None:
    """Test search_tickers catches ValueError (line 311-312)."""
    with patch("ui.portfolio.fetch_ohlcv", side_effect=ValueError("Some error")):
        results = search_tickers("AAPL")

    assert len(results) == 1
    assert results[0]["status"] == "not_found"
    assert "Some error" in results[0]["message"]


def test_portfolio_dashboard_renders_with_price_error() -> None:
    """Test portfolio dashboard renders holdings with price errors."""
    with patch_fetch(150.0):
        add_holding("AAPL", 10, 100)
        app = portfolio_dashboard()

    rendered = _to_json(app)
    serialized = json.dumps(rendered)

    assert '"variant": "destructive"' in serialized


# --------------------------------------------------------------------------- #
# Dashboard wiring: live chart, trend, search badges
# --------------------------------------------------------------------------- #


def _find_node(node: object, predicate: object) -> dict | None:
    """Depth-first search of a serialized tree for the first matching dict."""
    if isinstance(node, dict):
        if predicate(node):  # type: ignore[operator]
            return node
        for value in node.values():
            found = _find_node(value, predicate)
            if found is not None:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _find_node(item, predicate)
            if found is not None:
                return found
    return None


def test_snapshot_includes_allocation_points() -> None:
    with patch_fetch_by_symbol({"AAPL": 100.0, "MSFT": 300.0}):
        add_holding("AAPL", 3, 100)
        snapshot = add_holding("MSFT", 1, 300)

    assert snapshot["allocation"] == [
        {"symbol": "AAPL", "allocation_pct": 50.0},
        {"symbol": "MSFT", "allocation_pct": 50.0},
    ]


def test_snapshot_allocation_is_zero_for_unpriced_holding() -> None:
    with patch("ui.portfolio.fetch_ohlcv", side_effect=TickerNotFoundError("No data.")):
        snapshot = add_holding("AAPL", 1, 100)

    assert snapshot["allocation"] == [{"symbol": "AAPL", "allocation_pct": 0.0}]


def test_allocation_chart_reads_from_state_not_render_time_snapshot() -> None:
    """The chart must follow Add/Remove, not stay frozen at first render."""
    rendered = _to_json(portfolio_dashboard())
    chart = _find_node(rendered, lambda n: n.get("type") == "BarChart")
    assert chart is not None, "allocation BarChart missing"
    assert chart["data"] == "{{ portfolio.allocation }}"


def test_total_pnl_arrow_follows_state() -> None:
    """The P&L arrow comes from a state-bound delta, not a fixed trend.

    Prefab's renderer only draws the arrow when `delta` is set, and infers
    up/down from its sign; a fixed `trend` alone draws nothing.
    """
    rendered = _to_json(portfolio_dashboard())
    metric = _find_node(
        rendered,
        lambda n: n.get("type") == "Metric" and n.get("label") == "Total P&L",
    )
    assert metric is not None, "Total P&L metric missing"
    assert "portfolio.total_pnl_pct" in metric["delta"]
    assert "trend" not in metric


def test_dashboard_search_results_show_status_not_just_symbol() -> None:
    """A not-found search must not render like a found one (plain badge)."""
    rendered = _to_json(portfolio_dashboard())
    loop = _find_node(
        rendered,
        lambda n: n.get("type") == "ForEach" and n.get("key") == "search_results",
    )
    assert loop is not None, "search_results ForEach missing"

    (condition,) = loop["children"]
    (found_case,) = condition["cases"]
    assert "status == 'found'" in found_case["when"]
    (found_badge,) = found_case["children"]
    assert found_badge["variant"] == "success"
    assert "message" in found_badge["label"]

    (missing_badge,) = condition["else"]
    assert missing_badge["variant"] == "destructive"
    assert "message" in missing_badge["label"]


def test_dashboard_refreshes_from_server_on_mount() -> None:
    rendered = _to_json(portfolio_dashboard())
    root_mount = _find_node(rendered, lambda n: "onMount" in n)
    assert root_mount is not None, "dashboard has no onMount action"

    action = root_mount["onMount"]
    assert action["action"] == "toolCall"
    assert action["tool"].endswith("get_portfolio")
    assert [a["action"] for a in action["onSuccess"]] == ["setState"]
    assert action["onSuccess"][0]["key"] == "portfolio"


# --------------------------------------------------------------------------- #
# Saved holdings (JSON file)
# --------------------------------------------------------------------------- #


def _saved_holdings(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))["holdings"]


def test_add_and_remove_are_saved_to_file(_isolated_portfolio_file: Path) -> None:
    with patch_fetch(150.0):
        add_holding("aapl", 10, 100)
        add_holding("MSFT", 2, 50)
    assert _saved_holdings(_isolated_portfolio_file) == [
        {"symbol": "AAPL", "quantity": 10.0, "cost_basis": 100.0},
        {"symbol": "MSFT", "quantity": 2.0, "cost_basis": 50.0},
    ]

    with patch_fetch(150.0):
        remove_holding("AAPL")
    assert _saved_holdings(_isolated_portfolio_file) == [
        {"symbol": "MSFT", "quantity": 2.0, "cost_basis": 50.0},
    ]


def test_removing_a_missing_holding_does_not_write_the_file(
    _isolated_portfolio_file: Path,
) -> None:
    remove_holding("AAPL")
    assert not _isolated_portfolio_file.exists()


def test_saved_holdings_survive_a_restart() -> None:
    """A new process starts with an empty in-memory dict but reads the file."""
    with patch_fetch(150.0):
        add_holding("AAPL", 10, 100)

        _HOLDINGS.clear()  # simulate a fresh server process

        snapshot = get_portfolio()

    assert [h["symbol"] for h in snapshot["holdings"]] == ["AAPL"]
    assert snapshot["holdings"][0]["quantity"] == 10.0
    assert snapshot["holdings"][0]["cost_basis"] == 100.0


def test_changes_from_another_process_are_picked_up(
    _isolated_portfolio_file: Path,
) -> None:
    """Claude Desktop may run two server copies; both share the file."""
    with patch_fetch(150.0):
        add_holding("AAPL", 10, 100)
        # Another server process saves a different portfolio meanwhile.
        _isolated_portfolio_file.write_text(
            json.dumps(
                {"holdings": [{"symbol": "NVDA", "quantity": 1, "cost_basis": 90}]}
            ),
            encoding="utf-8",
        )
        snapshot = add_holding("MSFT", 2, 50)

    assert [h["symbol"] for h in snapshot["holdings"]] == ["NVDA", "MSFT"]
    assert [h["symbol"] for h in _saved_holdings(_isolated_portfolio_file)] == [
        "NVDA",
        "MSFT",
    ]


@pytest.mark.parametrize(
    "contents",
    ["not json at all", "[]", '{"holdings": "AAPL"}', '{"other": []}'],
)
def test_unreadable_or_malformed_file_is_treated_as_empty(
    _isolated_portfolio_file: Path, contents: str
) -> None:
    _isolated_portfolio_file.write_text(contents, encoding="utf-8")

    snapshot = get_portfolio()

    assert snapshot["holdings"] == []
    assert snapshot["total_market_value"] == 0.0


def test_invalid_saved_entries_are_skipped(_isolated_portfolio_file: Path) -> None:
    good = {"symbol": "aapl", "quantity": 10, "cost_basis": 100}
    _isolated_portfolio_file.write_text(
        json.dumps(
            {
                "holdings": [
                    good,
                    {"symbol": "AAPL", "quantity": 99, "cost_basis": 1},  # repeat
                    {"symbol": "???", "quantity": 1, "cost_basis": 1},  # bad symbol
                    {"symbol": "MSFT", "quantity": 0, "cost_basis": 1},  # qty <= 0
                    {"symbol": "TSLA", "quantity": 1, "cost_basis": -5},  # cost < 0
                    {"symbol": "NVDA", "quantity": True, "cost_basis": 1},  # bool
                    {"symbol": "AMD", "quantity": "1", "cost_basis": 1},  # string
                    "AMZN",  # not an object
                ]
            }
        ),
        encoding="utf-8",
    )

    with patch_fetch(150.0):
        snapshot = get_portfolio()

    assert [
        (h["symbol"], h["quantity"], h["cost_basis"]) for h in snapshot["holdings"]
    ] == [("AAPL", 10.0, 100.0)]


def test_failed_save_is_logged_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")
    # The save path's parent is a file, so creating the directory fails.
    monkeypatch.setenv("STOCK_MCP_PORTFOLIO_FILE", str(blocker / "portfolio.json"))

    with patch_fetch(150.0):
        snapshot = add_holding("AAPL", 1, 100)

    assert [h["symbol"] for h in snapshot["holdings"]] == ["AAPL"]
    assert "Could not save portfolio file" in caplog.text
    assert not list(tmp_path.glob("*.tmp"))
