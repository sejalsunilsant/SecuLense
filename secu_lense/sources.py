"""Replaceable market-data adapter with resilient Yahoo Finance and fallback support."""
from __future__ import annotations

import logging
from pathlib import Path
import time
from typing import Sequence

import pandas as pd
import requests

log = logging.getLogger("secu_lense.sources")


def fetch_yahoo_chart_api(ticker: str, range_str: str = "5y") -> pd.DataFrame:
    """Fetch historical daily price bars directly from Yahoo Finance v8 chart endpoint."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker.upper()}?range={range_str}&interval=1d"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        res = requests.get(url, headers=headers, timeout=15)
        if res.status_code != 200:
            log.warning("Yahoo chart API returned %s for %s", res.status_code, ticker)
            return pd.DataFrame()
        payload = res.json().get("chart", {}).get("result", [])
        if not payload:
            return pd.DataFrame()
        result = payload[0]
        timestamps = result.get("timestamp", [])
        quote = result.get("indicators", {}).get("quote", [{}])[0]
        adj = result.get("indicators", {}).get("adjclose", [{}])[0].get("adjclose", quote.get("close", []))

        dates = pd.to_datetime(timestamps, unit="s").strftime("%Y-%m-%d")
        df = pd.DataFrame({
            "ticker": ticker.upper(),
            "trade_date": dates,
            "open": quote.get("open", []),
            "high": quote.get("high", []),
            "low": quote.get("low", []),
            "close": quote.get("close", []),
            "adjusted_close": adj if adj is not None else quote.get("close", []),
            "volume": quote.get("volume", []),
            "data_source": "yahoo_chart_api",
        }).dropna(subset=["close"]).reset_index(drop=True)
        return df
    except Exception as exc:
        log.warning("Error fetching Yahoo chart API for %s: %s", ticker, exc)
        return pd.DataFrame()


def fetch_yfinance(tickers: Sequence[str], start: str = "2020-01-01", end: str | None = None) -> pd.DataFrame:
    """Fetch daily market prices for a list of tickers via yfinance or direct Yahoo chart API."""
    rows = []
    # 1. Try yfinance if installed
    try:
        import yfinance as yf
        for ticker in tickers:
            frame = yf.download(ticker, start=start, end=end, auto_adjust=False, progress=False)
            if not frame.empty:
                if isinstance(frame.columns, pd.MultiIndex):
                    frame.columns = frame.columns.get_level_values(0)
                frame = frame.reset_index()
                frame["ticker"] = ticker.upper()
                frame["data_source"] = "yfinance"
                frame = frame.rename(columns={
                    "Date": "trade_date",
                    "Adj Close": "adjusted_close",
                    "Open": "open",
                    "High": "high",
                    "Low": "low",
                    "Close": "close",
                    "Volume": "volume",
                })
                rows.append(frame[["ticker", "trade_date", "open", "high", "low", "close", "adjusted_close", "volume", "data_source"]])
    except (ImportError, Exception):
        # 2. Resilient fallback to direct Yahoo chart REST API
        for ticker in tickers:
            df = fetch_yahoo_chart_api(ticker)
            if not df.empty:
                if start:
                    df = df[df["trade_date"] >= start]
                if end:
                    df = df[df["trade_date"] <= end]
                rows.append(df)
            time.sleep(0.05)

    if rows:
        combined = pd.concat(rows, ignore_index=True)
        combined["trade_date"] = pd.to_datetime(combined["trade_date"]).dt.strftime("%Y-%m-%d")
        return combined.sort_values(["ticker", "trade_date"]).reset_index(drop=True)

    return pd.DataFrame()


def write_table(df: pd.DataFrame, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        df.to_parquet(path, index=False)
    except (ImportError, Exception):
        df.to_json(path.with_suffix(".jsonl"), orient="records", lines=True)


def read_table(path: Path) -> pd.DataFrame:
    if path.exists():
        try:
            return pd.read_parquet(path)
        except Exception:
            pass
    json_path = path.with_suffix(".jsonl")
    return pd.read_json(json_path, lines=True) if json_path.exists() else pd.DataFrame()
