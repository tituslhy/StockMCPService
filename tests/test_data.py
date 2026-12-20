"""Unit tests for `tools._data`.

All yfinance access is mocked via `unittest.mock.patch` on
`tools._data.yf.Ticker`. No network calls are made.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest
import requests
from yfinance.exceptions import YFPricesMissingError, YFRateLimitError

from tools._data import (
    OHLCV_COLUMNS,
    DataValidationError,
    InvalidDateRangeError,
    InvalidPeriodError,
    InvalidTickerError,
    NetworkError,
    TickerNotFoundError,
    fetch_ohlcv,
    validate_date_range,
    validate_period,
    validate_ticker,
)

# --------------------------------------------------------------------------- #
# validate_ticker
# --------------------------------------------------------------------------- #


def test_validate_ticker_lowercase_is_normalized() -> None:
    assert validate_ticker("aapl") == "AAPL"


def test_validate_ticker_with_dot_is_preserved() -> None:
    assert validate_ticker("brk.b") == "BRK.B"


def test_validate_ticker_strips_whitespace() -> None:
    assert validate_ticker("  msft  ") == "MSFT"


def test_validate_ticker_empty_raises() -> None:
    with pytest.raises(InvalidTickerError):
        validate_ticker("")


def test_validate_ticker_whitespace_only_raises() -> None:
    with pytest.raises(InvalidTickerError):
        validate_ticker("   ")


def test_validate_ticker_too_long_raises() -> None:
    with pytest.raises(InvalidTickerError):
        validate_ticker("ABCDEFGHIJK")


def test_validate_ticker_invalid_chars_raises() -> None:
    with pytest.raises(InvalidTickerError):
        validate_ticker("AAP$L")


def test_validate_ticker_internal_space_raises() -> None:
    with pytest.raises(InvalidTickerError):
        validate_ticker("AA PL")


def test_validate_ticker_leading_dot_raises() -> None:
    with pytest.raises(InvalidTickerError):
        validate_ticker(".AAPL")


# --------------------------------------------------------------------------- #
# validate_date_range
# --------------------------------------------------------------------------- #


def test_validate_date_range_valid_strings() -> None:
    today = date.today()
    start = (today - timedelta(days=10)).isoformat()
    end = (today - timedelta(days=1)).isoformat()

    result = validate_date_range(start, end)

    assert result == (date.fromisoformat(start), date.fromisoformat(end))


def test_validate_date_range_start_after_end_raises() -> None:
    today = date.today()
    start = (today - timedelta(days=1)).isoformat()
    end = (today - timedelta(days=10)).isoformat()

    with pytest.raises(InvalidDateRangeError):
        validate_date_range(start, end)


def test_validate_date_range_start_equal_end_raises() -> None:
    today = date.today()
    same_day = (today - timedelta(days=5)).isoformat()

    with pytest.raises(InvalidDateRangeError):
        validate_date_range(same_day, same_day)


def _frozen_utc_now(now: datetime) -> type[datetime]:
    """Return a `datetime` subclass whose `now()` is pinned to `now`."""

    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:  # type: ignore[override]
            return now

    return _FrozenDatetime


def test_validate_date_range_end_more_than_a_day_past_utc_today_raises() -> None:
    utc_today = datetime.now(timezone.utc).date()
    start = (utc_today - timedelta(days=5)).isoformat()
    too_far = (utc_today + timedelta(days=2)).isoformat()

    with pytest.raises(InvalidDateRangeError, match="cannot be in the future"):
        validate_date_range(start, too_far)


def test_validate_date_range_allows_end_one_day_past_utc_today() -> None:
    utc_today = datetime.now(timezone.utc).date()
    start = utc_today - timedelta(days=5)
    end = utc_today + timedelta(days=1)

    assert validate_date_range(start.isoformat(), end.isoformat()) == (start, end)


def test_validate_date_range_accepts_local_today_ahead_of_utc() -> None:
    # 07:19 on 20 Dec in Singapore (UTC+8) is still 19 Dec in UTC. A client
    # asking for data "up to today" sends end=2026-12-20; that must not be
    # rejected as a future date.
    utc_now = datetime(2026, 12, 19, 23, 19, tzinfo=timezone.utc)

    with patch("tools._data.datetime", _frozen_utc_now(utc_now)):
        start_date, end_date = validate_date_range("2026-06-20", "2026-12-20")

    assert start_date == date(2026, 6, 20)
    assert end_date == date(2026, 12, 20)


def test_validate_date_range_bad_format_raises() -> None:
    with pytest.raises(InvalidDateRangeError):
        validate_date_range("2024/01/01", "2024/02/01")


# --------------------------------------------------------------------------- #
# validate_period
# --------------------------------------------------------------------------- #


def test_validate_period_valid() -> None:
    assert validate_period("1mo", "1d") == ("1mo", "1d")


def test_validate_period_invalid_period_raises() -> None:
    with pytest.raises(InvalidPeriodError):
        validate_period("2wk", "1d")


def test_validate_period_invalid_interval_raises() -> None:
    with pytest.raises(InvalidPeriodError):
        validate_period("1mo", "3d")


def test_validate_period_case_insensitive() -> None:
    assert validate_period("1MO", "1D") == ("1mo", "1d")


# --------------------------------------------------------------------------- #
# fetch_ohlcv
# --------------------------------------------------------------------------- #


def _make_mock_history_df() -> pd.DataFrame:
    """Build a mixed-case mock yfinance history DataFrame."""
    index = pd.date_range(end=date.today() - timedelta(days=1), periods=3, freq="D")
    return pd.DataFrame(
        {
            "Open": [100.0, 101.0, 102.0],
            "High": [105.0, 106.0, 107.0],
            "Low": [99.0, 100.0, 101.0],
            "Close": [104.0, 105.0, 106.0],
            "Volume": [1_000, 1_100, 1_200],
            "Dividends": [0.0, 0.0, 0.0],
            "Stock Splits": [0.0, 0.0, 0.0],
        },
        index=index,
    )


@patch("tools._data.yf.Ticker")
def test_fetch_ohlcv_valid_period_returns_expected_columns(
    mock_ticker_cls: MagicMock,
) -> None:
    mock_ticker = MagicMock()
    mock_ticker.history.return_value = _make_mock_history_df()
    mock_ticker_cls.return_value = mock_ticker

    df = fetch_ohlcv("AAPL", period="1mo", interval="1d")

    assert list(df.columns) == list(OHLCV_COLUMNS)
    assert len(df) == 3
    assert isinstance(df.index, pd.DatetimeIndex)


@patch("tools._data.yf.Ticker")
def test_fetch_ohlcv_invalid_ticker_does_not_call_yfinance(
    mock_ticker_cls: MagicMock,
) -> None:
    with pytest.raises(InvalidTickerError):
        fetch_ohlcv("AAP$L", period="1mo")

    mock_ticker_cls.assert_not_called()


@patch("tools._data.yf.Ticker")
def test_fetch_ohlcv_empty_dataframe_raises_ticker_not_found(
    mock_ticker_cls: MagicMock,
) -> None:
    mock_ticker = MagicMock()
    mock_ticker.history.return_value = pd.DataFrame()
    mock_ticker_cls.return_value = mock_ticker

    with pytest.raises(TickerNotFoundError) as exc_info:
        fetch_ohlcv("AAPL", period="1mo")

    assert "AAPL" in exc_info.value.user_message


@patch("tools._data.yf.Ticker")
def test_fetch_ohlcv_partial_columns_raises_ticker_not_found(
    mock_ticker_cls: MagicMock,
) -> None:
    index = pd.date_range(end=date.today() - timedelta(days=1), periods=3, freq="D")
    mock_ticker = MagicMock()
    mock_ticker.history.return_value = pd.DataFrame(
        {
            "Open": [100.0, 101.0, 102.0],
            "Close": [104.0, 105.0, 106.0],
        },
        index=index,
    )
    mock_ticker_cls.return_value = mock_ticker

    with pytest.raises(TickerNotFoundError) as exc_info:
        fetch_ohlcv("AAPL", period="1mo")

    assert "AAPL" in exc_info.value.user_message


@patch("tools._data.yf.Ticker")
def test_fetch_ohlcv_missing_data_exception_raises_ticker_not_found(
    mock_ticker_cls: MagicMock,
) -> None:
    mock_ticker = MagicMock()
    mock_ticker.history.side_effect = YFPricesMissingError("AAPL", "")
    mock_ticker_cls.return_value = mock_ticker

    with pytest.raises(TickerNotFoundError):
        fetch_ohlcv("AAPL", period="1mo")


@patch("tools._data.yf.Ticker")
def test_fetch_ohlcv_connection_error_raises_network_error(
    mock_ticker_cls: MagicMock,
) -> None:
    mock_ticker = MagicMock()
    mock_ticker.history.side_effect = requests.exceptions.ConnectTimeout("timed out")
    mock_ticker_cls.return_value = mock_ticker

    with pytest.raises(NetworkError):
        fetch_ohlcv("AAPL", period="1mo")


@patch("tools._data.yf.Ticker")
def test_fetch_ohlcv_connection_error_generic_raises_network_error(
    mock_ticker_cls: MagicMock,
) -> None:
    mock_ticker = MagicMock()
    mock_ticker.history.side_effect = requests.exceptions.ConnectionError(
        "connection refused"
    )
    mock_ticker_cls.return_value = mock_ticker

    with pytest.raises(NetworkError):
        fetch_ohlcv("AAPL", period="1mo")


@patch("tools._data.yf.Ticker")
def test_fetch_ohlcv_rate_limit_raises_network_error(
    mock_ticker_cls: MagicMock,
) -> None:
    mock_ticker = MagicMock()
    mock_ticker.history.side_effect = YFRateLimitError()
    mock_ticker_cls.return_value = mock_ticker

    with pytest.raises(NetworkError):
        fetch_ohlcv("AAPL", period="1mo")


def test_fetch_ohlcv_requires_period_xor_date_range_neither() -> None:
    with pytest.raises(DataValidationError):
        fetch_ohlcv("AAPL")


def test_fetch_ohlcv_requires_period_xor_date_range_both() -> None:
    today = date.today()
    start = (today - timedelta(days=10)).isoformat()
    end = (today - timedelta(days=1)).isoformat()

    with pytest.raises(DataValidationError):
        fetch_ohlcv("AAPL", start=start, end=end, period="1mo")


def test_fetch_ohlcv_only_start_given_raises() -> None:
    today = date.today()
    start = (today - timedelta(days=10)).isoformat()

    with pytest.raises(DataValidationError):
        fetch_ohlcv("AAPL", start=start)


def test_fetch_ohlcv_only_end_given_raises() -> None:
    today = date.today()
    end = (today - timedelta(days=1)).isoformat()

    with pytest.raises(DataValidationError):
        fetch_ohlcv("AAPL", end=end)


@patch("tools._data.yf.Ticker")
def test_fetch_ohlcv_period_path_calls_history_with_period(
    mock_ticker_cls: MagicMock,
) -> None:
    mock_ticker = MagicMock()
    mock_ticker.history.return_value = _make_mock_history_df()
    mock_ticker_cls.return_value = mock_ticker

    fetch_ohlcv("AAPL", period="1mo", interval="1d", timeout=5.0)

    mock_ticker.history.assert_called_once()
    _, kwargs = mock_ticker.history.call_args

    assert kwargs["period"] == "1mo"
    assert kwargs["interval"] == "1d"
    assert kwargs["timeout"] == 5.0
    assert "start" not in kwargs
    assert "end" not in kwargs


@patch("tools._data.yf.Ticker")
def test_fetch_ohlcv_date_range_path_calls_history_with_start_end(
    mock_ticker_cls: MagicMock,
) -> None:
    mock_ticker = MagicMock()
    mock_ticker.history.return_value = _make_mock_history_df()
    mock_ticker_cls.return_value = mock_ticker

    today = date.today()
    start = (today - timedelta(days=10)).isoformat()
    end = (today - timedelta(days=1)).isoformat()

    fetch_ohlcv("AAPL", start=start, end=end, interval="1d")

    mock_ticker.history.assert_called_once()
    _, kwargs = mock_ticker.history.call_args

    assert kwargs["start"] == date.fromisoformat(start)
    assert kwargs["end"] == date.fromisoformat(end)
    assert kwargs["interval"] == "1d"
    assert "period" not in kwargs


# --------------------------------------------------------------------------- #
# Additional tests for uncovered lines
# --------------------------------------------------------------------------- #


@patch("tools._data.yf.Ticker")
def test_fetch_ohlcv_coerce_to_date_with_datetime(
    mock_ticker_cls: MagicMock,
) -> None:
    """Test _coerce_to_date converts datetime to date (lines 205-206)."""
    from datetime import datetime

    mock_ticker = MagicMock()
    mock_ticker.history.return_value = _make_mock_history_df()
    mock_ticker_cls.return_value = mock_ticker

    today = date.today()
    start_dt = datetime(today.year, today.month, today.day - 10)
    end_dt = datetime(today.year, today.month, today.day - 1)

    result = fetch_ohlcv("AAPL", start=start_dt, end=end_dt)

    assert result is not None
    assert len(result) == 3


@patch("tools._data.yf.Ticker")
def test_fetch_ohlcv_coerce_to_date_with_date_object(
    mock_ticker_cls: MagicMock,
) -> None:
    """Test _coerce_to_date handles date objects (line 207-208)."""
    mock_ticker = MagicMock()
    mock_ticker.history.return_value = _make_mock_history_df()
    mock_ticker_cls.return_value = mock_ticker

    today = date.today()
    start = today - timedelta(days=10)
    end = today - timedelta(days=1)

    result = fetch_ohlcv("AAPL", start=start, end=end)

    assert result is not None


@patch("tools._data.yf.Ticker")
def test_fetch_ohlcv_missing_ohlcv_columns_raises_ticker_not_found(
    mock_ticker_cls: MagicMock,
) -> None:
    """Test KeyError → TickerNotFoundError mapping (line 364-365)."""
    mock_ticker = MagicMock()
    index = pd.date_range(end=date.today() - timedelta(days=1), periods=3, freq="D")
    mock_ticker.history.return_value = pd.DataFrame(
        {
            "Open": [100.0, 101.0, 102.0],
            "High": [105.0, 106.0, 107.0],
        },
        index=index,
    )
    mock_ticker_cls.return_value = mock_ticker

    with pytest.raises(TickerNotFoundError) as exc_info:
        fetch_ohlcv("AAPL", period="1mo")

    assert "missing expected OHLCV columns" in exc_info.value.user_message


@patch("tools._data.yf.Ticker")
def test_fetch_ohlcv_both_start_end_must_be_provided_together(
    mock_ticker_cls: MagicMock,
) -> None:
    """Test validation that start and end must be paired (lines 304-307)."""
    today = date.today()

    with pytest.raises(DataValidationError) as exc_info:
        fetch_ohlcv("AAPL", start=(today - timedelta(days=10)).isoformat())

    assert "Both" in exc_info.value.user_message

    mock_ticker_cls.assert_not_called()


@patch("tools._data.yf.Ticker")
def test_fetch_ohlcv_cannot_mix_period_and_date_range(
    mock_ticker_cls: MagicMock,
) -> None:
    """Test that period and date range are mutually exclusive (lines 309-312)."""
    today = date.today()

    with pytest.raises(DataValidationError) as exc_info:
        fetch_ohlcv(
            "AAPL",
            start=(today - timedelta(days=10)).isoformat(),
            end=today.isoformat(),
            period="1mo",
        )

    assert "not both" in exc_info.value.user_message

    mock_ticker_cls.assert_not_called()


@patch("tools._data.yf.Ticker")
def test_fetch_ohlcv_must_provide_date_range_or_period(
    mock_ticker_cls: MagicMock,
) -> None:
    """Test that at least one of period/date-range must be provided (lines 314-317)."""
    with pytest.raises(DataValidationError) as exc_info:
        fetch_ohlcv("AAPL")

    assert "either" in exc_info.value.user_message.lower()

    mock_ticker_cls.assert_not_called()
