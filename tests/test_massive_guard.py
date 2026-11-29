"""Unit tests for MassiveQuotaGuard call limiter, caching, and Yahoo fallback."""
import json
from pathlib import Path
import tempfile
import unittest

from secu_lense.massive_guard import MassiveQuotaGuard


class TestMassiveQuotaGuard(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.cache_path = Path(self.temp_dir.name)
        # Create a guard with max 2 calls for quick testing
        self.guard = MassiveQuotaGuard(cache_dir=self.cache_path, max_calls=2)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_initial_quota(self):
        status = self.guard.get_quota_status()
        self.assertEqual(status["calls_used"], 0)
        self.assertEqual(status["max_calls"], 2)
        self.assertEqual(status["calls_remaining"], 2)
        self.assertFalse(status["is_exhausted"])
        self.assertEqual(status["cached_tickers_count"], 0)

    def test_cached_response_consumes_zero_calls(self):
        # Pre-seed cache for AAPL
        cache_file = self.cache_path / "massive_AAPL_aggs.json"
        mock_data = [{"ticker": "AAPL", "trade_date": "2026-11-20", "close": 230.5}]
        cache_file.write_text(json.dumps(mock_data), encoding="utf-8")

        res = self.guard.fetch_market_data(ticker="AAPL", api_key="test_key")
        self.assertEqual(res["data_mode"], "disk_cache")
        self.assertEqual(len(res["results"]), 1)
        self.assertEqual(res["results"][0]["ticker"], "AAPL")

        # Quota should still be 0 calls used!
        status = self.guard.get_quota_status()
        self.assertEqual(status["calls_used"], 0)
        self.assertEqual(status["calls_remaining"], 2)

    def test_quota_exhaustion_triggers_fallback_without_calling_massive(self):
        import os
        old_provider = os.environ.get("MARKET_DATA_PROVIDER")
        try:
            os.environ["MARKET_DATA_PROVIDER"] = "massive"
            # Force quota file to say 2 of 2 used
            quota_file = self.cache_path / "massive_quota.json"
            quota_file.write_text(json.dumps({"max_calls": 2, "calls_used": 2, "history": []}), encoding="utf-8")

            res = self.guard.fetch_market_data(ticker="NVDA", api_key="test_key")
            # Should detect exhaustion and fall back safely
            self.assertTrue(res.get("quota_exhausted"))
            self.assertIn("yahoo", res["data_mode"])
            status = self.guard.get_quota_status()
            self.assertTrue(status["is_exhausted"])
            self.assertEqual(status["calls_remaining"], 0)
        finally:
            if old_provider is not None:
                os.environ["MARKET_DATA_PROVIDER"] = old_provider
            else:
                os.environ.pop("MARKET_DATA_PROVIDER", None)


if __name__ == "__main__":
    unittest.main()
