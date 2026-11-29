"""Massive API Rate Limiter, Permanent Cache, and Safety Quota Guard.

Protects limited Massive API keys (e.g. 5 calls total) with:
1. Hard quota ceiling (default 5 calls) tracked in persistent JSON storage.
2. Permanent on-disk response caching per ticker to eliminate duplicate calls.
3. Seamless zero-cost fallback to Yahoo Finance (free, unlimited) when quota is reached.
4. Quota status monitoring API for transparency.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from typing import Any

from secu_lense import config
from secu_lense.sources import fetch_yahoo_chart_api

log = logging.getLogger("secu_lense.massive_guard")

DEFAULT_MAX_CALLS = int(os.environ.get("MAX_MASSIVE_CALLS", "5"))


class MassiveQuotaGuard:
    """Thread-safe persistent manager for Massive API call quota and local cache."""

    def __init__(self, cache_dir: Path | None = None, max_calls: int = DEFAULT_MAX_CALLS):
        self.cache_dir = cache_dir or (config.DATA_DIR / "cache")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.quota_file = self.cache_dir / "massive_quota.json"
        self.max_calls = max_calls
        self._lock = threading.RLock()
        self._ensure_quota_file()

    def _ensure_quota_file(self) -> None:
        with self._lock:
            if not self.quota_file.exists():
                initial = {
                    "max_calls": self.max_calls,
                    "calls_used": 0,
                    "history": [],
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }
                self.quota_file.write_text(json.dumps(initial, indent=2), encoding="utf-8")

    def _read_quota_data(self) -> dict[str, Any]:
        with self._lock:
            try:
                if self.quota_file.exists():
                    return json.loads(self.quota_file.read_text(encoding="utf-8"))
            except Exception as exc:
                log.warning("Could not read massive_quota.json: %s", exc)
            return {"max_calls": self.max_calls, "calls_used": 0, "history": []}

    def _record_call(self, ticker: str, endpoint: str, results_count: int) -> int:
        with self._lock:
            data = self._read_quota_data()
            new_count = data.get("calls_used", 0) + 1
            data["calls_used"] = new_count
            data["max_calls"] = self.max_calls
            history = data.get("history", [])
            history.append({
                "call_number": new_count,
                "ticker": ticker,
                "endpoint": endpoint,
                "results_count": results_count,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
            data["history"] = history
            data["updated_at"] = datetime.now(timezone.utc).isoformat()
            self.quota_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
            log.info("Massive API call recorded: %s (call %d/%d)", ticker, new_count, self.max_calls)
            return new_count

    def get_quota_status(self) -> dict[str, Any]:
        """Returns the current quota consumption, remaining budget, and cached tickers."""
        data = self._read_quota_data()
        calls_used = data.get("calls_used", 0)
        remaining = max(0, self.max_calls - calls_used)
        
        # Discover cached tickers on disk
        cached_files = list(self.cache_dir.glob("massive_*_aggs.json"))
        cached_tickers = [f.stem.replace("massive_", "").replace("_aggs", "").upper() for f in cached_files]

        return {
            "calls_used": calls_used,
            "max_calls": self.max_calls,
            "calls_remaining": remaining,
            "is_exhausted": calls_used >= self.max_calls,
            "cached_tickers_count": len(cached_tickers),
            "cached_tickers": cached_tickers,
            "history": data.get("history", []),
        }

    def _get_ticker_cache_file(self, ticker: str) -> Path:
        return self.cache_dir / f"massive_{ticker.upper()}_aggs.json"

    def fetch_market_data(
        self,
        ticker: str,
        api_key: str | None = None,
        force_yahoo: bool = False,
        days: int = 370,
    ) -> dict[str, Any]:
        """Fetches daily prices for a ticker using Massive API with quota protection and Yahoo fallback."""
        ticker = ticker.strip().upper()
        cache_file = self._get_ticker_cache_file(ticker)

        # 1. Check permanent local disk cache first (0 calls consumed)
        if cache_file.exists():
            try:
                cached_results = json.loads(cache_file.read_text(encoding="utf-8"))
                if cached_results:
                    log.info("Serving Massive daily prices for %s from local disk cache (0 calls used).", ticker)
                    status_info = self.get_quota_status()
                    return {
                        "provider_configured": True,
                        "source": "Massive API (Local Cache - 0 Quota Used)",
                        "data_mode": "disk_cache",
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                        "quota_status": {
                            "calls_used": status_info["calls_used"],
                            "calls_remaining": status_info["calls_remaining"],
                        },
                        "results": cached_results,
                    }
            except Exception as exc:
                log.warning("Could not read disk cache for %s: %s", ticker, exc)

        # 2. Check provider mode and fallback conditions
        provider_mode = os.environ.get("MARKET_DATA_PROVIDER", "yfinance").lower()
        if force_yahoo or provider_mode == "yfinance" or not api_key:
            return self._fetch_yahoo_fallback(ticker, reason="Yahoo Finance primary provider active")

        # 3. Check quota ceiling before making any live call
        status_info = self.get_quota_status()
        if status_info["is_exhausted"]:
            log.warning(
                "Massive API quota ceiling (%d/%d) reached! Protecting key and using Yahoo Finance.",
                status_info["calls_used"],
                self.max_calls,
            )
            return self._fetch_yahoo_fallback(
                ticker,
                reason=f"Massive API {self.max_calls}-call limit reached — quota safely protected",
                quota_exhausted=True,
            )

        # 4. Make live Massive API call with error handling
        today = datetime.now(ZoneInfo("America/New_York")).date()
        start = today - timedelta(days=days)
        query = urlencode({"adjusted": "true", "sort": "asc", "limit": "5000"})
        url = f"https://api.massive.com/v2/aggs/ticker/{ticker}/range/1/day/{start.isoformat()}/{today.isoformat()}?{query}"
        req = Request(
            url,
            headers={
                "Accept": "application/json",
                "User-Agent": "SecuLense Financial Lakehouse Dashboard",
                "Authorization": f"Bearer {api_key}",
            },
        )

        try:
            with urlopen(req, timeout=12) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, Exception) as exc:
            log.error("Massive API network request failed for %s: %s. Falling back to Yahoo Finance.", ticker, exc)
            return self._fetch_yahoo_fallback(
                ticker,
                reason=f"Massive API unavailable ({type(exc).__name__}) — fell back to Yahoo Finance",
            )

        if payload.get("status") not in {"OK", "DELAYED"}:
            log.warning("Massive API returned non-OK status: %s. Falling back to Yahoo Finance.", payload.get("status"))
            return self._fetch_yahoo_fallback(
                ticker,
                reason=f"Massive status '{payload.get('status')}' — fell back to Yahoo Finance",
            )

        # Parse valid Massive payload
        results = []
        for row in payload.get("results", []):
            try:
                stamp = datetime.fromtimestamp(float(row["t"]) / 1000, tz=timezone.utc).astimezone(ZoneInfo("America/New_York"))
                results.append({
                    "ticker": ticker,
                    "trade_date": stamp.date().isoformat(),
                    "open": row.get("o"),
                    "high": row.get("h"),
                    "low": row.get("l"),
                    "close": row.get("c"),
                    "adjusted_close": row.get("c"),
                    "volume": row.get("v"),
                    "data_source": "Massive real market data",
                    "is_synthetic": False,
                })
            except (KeyError, TypeError, ValueError, OSError):
                continue

        if not results:
            return self._fetch_yahoo_fallback(ticker, reason="Massive returned 0 price observations")

        # Record call into persistent quota storage
        new_call_count = self._record_call(ticker, url, len(results))

        # Save to permanent disk cache to prevent any future calls for this ticker
        try:
            cache_file.write_text(json.dumps(results, indent=2), encoding="utf-8")
        except Exception as exc:
            log.warning("Could not write cache file for %s: %s", ticker, exc)

        return {
            "provider_configured": True,
            "source": f"Massive API (Call {new_call_count} of {self.max_calls})",
            "data_mode": "live_provider",
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "quota_status": {
                "calls_used": new_call_count,
                "calls_remaining": max(0, self.max_calls - new_call_count),
            },
            "results": results,
        }

    def _fetch_yahoo_fallback(
        self,
        ticker: str,
        reason: str = "Yahoo Finance",
        quota_exhausted: bool = False,
    ) -> dict[str, Any]:
        """Free, unlimited fallback using Yahoo Finance chart API."""
        df = fetch_yahoo_chart_api(ticker, range_str="2y")
        status_info = self.get_quota_status()
        if not df.empty:
            results = json.loads(df.to_json(orient="records", date_format="iso"))
            return {
                "provider_configured": True,
                "source": f"Yahoo Finance ({reason})",
                "data_mode": "yahoo_fallback",
                "quota_exhausted": quota_exhausted,
                "quota_status": {
                    "calls_used": status_info["calls_used"],
                    "calls_remaining": status_info["calls_remaining"],
                },
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "results": results,
            }
        return {
            "provider_configured": True,
            "source": f"Yahoo Finance ({reason})",
            "data_mode": "unavailable",
            "quota_exhausted": quota_exhausted,
            "quota_status": {
                "calls_used": status_info["calls_used"],
                "calls_remaining": status_info["calls_remaining"],
            },
            "results": [],
            "error": f"No pricing data found for {ticker}.",
        }


# Global singleton instance
massive_guard = MassiveQuotaGuard()
