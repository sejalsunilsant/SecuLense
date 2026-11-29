"""Comprehensive tests for Automatic Dynamic Company Discovery, Ingestion, and MCP Integration."""
import json
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from secu_lense import config
from secu_lense.dynamic_fetcher import CompanyResolver, DynamicDataFetcher
from secu_lense.lakehouse import get_lakehouse_engine
from secu_lense.mcp_server import get_company_snapshot, compare_peers, predict_company_risk
from secu_lense.server.app import (
    app,
    load_all_datasets,
    invalidate_dataset_cache,
    GLOBAL_INGESTION_LOCK,
    INGESTING_TICKERS,
    INGESTION_STATUS,
)


class TestDynamicDiscoveryAndIngestion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        from secu_lense.server.app import auth_store
        with auth_store.connect() as db:
            row = db.execute("SELECT id FROM users LIMIT 1").fetchone()
            if row:
                user_id = row[0]
            else:
                user = auth_store.create_first_user("test_analyst", "strong_password_123")
                user_id = user["id"]
        token, _ = auth_store.create_session(user_id)
        cls.headers = {"Authorization": f"Bearer {token}"}
        cls.client.cookies.set("seculense_session", token)

    def test_01_dynamic_discovery_resolver(self):
        """Test resolving diverse companies: INTC (US Tech), JPM (US Financials), and RELIANCE.NS (Non-SEC)."""
        resolver = CompanyResolver()

        # 1. INTC (US Tech)
        intc_res = resolver.resolve("INTC")
        self.assertEqual(intc_res["ticker"], "INTC")
        self.assertTrue(intc_res["sec_applicable"])
        self.assertEqual(intc_res["cik"], "0000050863")

        # 2. JPM (US Financials)
        jpm_res = resolver.resolve("JPM")
        self.assertEqual(jpm_res["ticker"], "JPM")
        self.assertTrue(jpm_res["sec_applicable"])
        self.assertEqual(jpm_res["cik"], "0000019617")

        # 3. RELIANCE.NS (Non-SEC foreign equity)
        rel_res = resolver.resolve("RELIANCE.NS")
        self.assertEqual(rel_res["ticker"], "RELIANCE.NS")
        self.assertFalse(rel_res["sec_applicable"])
        self.assertIsNone(rel_res["cik"])

        # 4. Search endpoint
        search_intc = resolver.search("INTC", limit=5)
        self.assertTrue(any(c["ticker"] == "INTC" for c in search_intc))

    def test_02_dynamic_fetcher_retrieval(self):
        """Test data fetching across diverse cases including non-SEC graceful degradation."""
        fetcher = DynamicDataFetcher()

        # Test INTC
        intc_data = fetcher.fetch_company_data("INTC")
        self.assertEqual(intc_data["company"]["ticker"], "INTC")
        self.assertTrue(intc_data["sec_applicable"])
        self.assertGreater(len(intc_data["filings"]), 0)
        self.assertGreater(len(intc_data["daily_prices"]), 0)

        # Test JPM (Financials: different XBRL taxonomy where gross profit is appropriately None)
        jpm_data = fetcher.fetch_company_data("JPM")
        self.assertEqual(jpm_data["company"]["ticker"], "JPM")
        self.assertTrue(jpm_data["sec_applicable"])
        self.assertGreater(len(jpm_data["filings"]), 0)
        # Verify fundamentals don't crash
        self.assertIsInstance(jpm_data["fundamentals"], list)

        # Test RELIANCE.NS (Non-SEC ticker: verify graceful sec_applicable = False handling without crashes)
        rel_data = fetcher.fetch_company_data("RELIANCE.NS")
        self.assertEqual(rel_data["company"]["ticker"], "RELIANCE.NS")
        self.assertFalse(rel_data["sec_applicable"])
        self.assertEqual(len(rel_data["filings"]), 0)  # No SEC filings for Indian NSE ticker
        self.assertEqual(len(rel_data["filing_diffs"]), 0)
        self.assertGreater(len(rel_data["daily_prices"]), 0)  # OHLCV retrieved
        self.assertGreater(len(rel_data["risk_scores"]), 0)  # Risk generated without assuming SEC

    def test_03_lakehouse_incremental_merge(self):
        """Test merging INTC, JPM, and RELIANCE.NS into Bronze -> Silver -> Gold."""
        engine = get_lakehouse_engine()
        fetcher = DynamicDataFetcher()

        for ticker in ["INTC", "JPM", "RELIANCE.NS"]:
            data = fetcher.fetch_company_data(ticker)
            merge_res = engine.merge_company_data(data)
            self.assertEqual(merge_res["status"], "success")
            self.assertEqual(merge_res["ticker"], ticker)

        invalidate_dataset_cache()
        fresh_data = load_all_datasets()
        companies = {c["ticker"] for c in fresh_data.get("companies", [])}

        self.assertIn("INTC", companies)
        self.assertIn("JPM", companies)
        self.assertIn("RELIANCE.NS", companies)

    def test_04_per_ticker_lock_guard_and_idempotent_refetch(self):
        """Test per-ticker lock to prevent concurrent duplicate jobs and test idempotent re-fetch."""
        # 1. Idempotent re-fetch for already ingested company (INTC)
        resp = self.client.post(
            "/api/companies/ingest",
            json={"ticker": "INTC", "force_refresh": False},
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "ready")
        self.assertTrue(body.get("cached", False))

        # 2. Per-ticker lock guard: simulate ticker actively ingesting
        with GLOBAL_INGESTION_LOCK:
            INGESTING_TICKERS.add("TEST_TICKER")

        resp_dup = self.client.post(
            "/api/companies/ingest",
            json={"ticker": "TEST_TICKER", "force_refresh": False},
            headers=self.headers,
        )
        self.assertEqual(resp_dup.status_code, 202)
        body_dup = resp_dup.json()
        self.assertEqual(body_dup["status"], "ingesting")
        self.assertTrue(body_dup.get("already_running", False))

        with GLOBAL_INGESTION_LOCK:
            INGESTING_TICKERS.discard("TEST_TICKER")

    def test_05_secuai_mcp_tools_dynamic_gold_integration(self):
        """Verify SecuAI MCP tools pick up newly ingested companies from refreshed Gold cache."""
        invalidate_dataset_cache()

        # 1. get_company_snapshot for INTC
        snap_intc = get_company_snapshot("INTC")
        self.assertEqual(snap_intc["ticker"], "INTC")
        self.assertIn("Intel", snap_intc["company_name"])
        self.assertEqual(snap_intc["cik"], "0000050863")
        self.assertGreater(snap_intc["current_price"], 0.0)

        # 2. get_company_snapshot for JPM (Bank with different accounting taxonomy)
        snap_jpm = get_company_snapshot("JPM")
        self.assertEqual(snap_jpm["ticker"], "JPM")
        self.assertEqual(snap_jpm["cik"], "0000019617")
        self.assertGreater(snap_jpm["current_price"], 0.0)

        # 3. get_company_snapshot for RELIANCE.NS (Non-SEC ticker)
        snap_rel = get_company_snapshot("RELIANCE.NS")
        self.assertEqual(snap_rel["ticker"], "RELIANCE.NS")
        self.assertFalse(snap_rel["sec_applicable"])
        self.assertIn("Non-SEC", snap_rel["cik"])
        self.assertGreater(snap_rel["current_price"], 0.0)

        # 4. compare_peers across both hardcoded and dynamically discovered companies
        peers = compare_peers(["AAPL", "INTC", "JPM", "RELIANCE.NS"])
        self.assertEqual(len(peers), 4)
        peer_tickers = [p["ticker"] for p in peers]
        self.assertEqual(peer_tickers, ["AAPL", "INTC", "JPM", "RELIANCE.NS"])


if __name__ == "__main__":
    unittest.main()
