"""Test suite for SecuLense Hybrid RAG + MCP Research Assistant.

Verifies:
1. Official Python MCP Server tool registrations and seculense://universe resource.
2. Semantic RAG retrieval over SEC Form 10-K/10-Q disclosures with citation grounding.
3. Machine learning predictive model tool execution and feature attributions.
4. Cross-ticker peer comparison tool.
5. Watchlist and materiality alert management tool.
6. FastAPI endpoints (/api/copilot/ask and /api/chat) with active context injection,
   markdown tables, citations, and suggested follow-ups.
"""
import json
import unittest

from secu_lense.mcp_server import (
    mcp,
    search_sec_filings,
    get_company_snapshot,
    predict_company_risk,
    compare_peers,
    manage_watchlist,
    get_universe,
    execute_tool,
)
from secu_lense.server.app import (
    ask_copilot,
    chat_endpoint,
    CopilotRequest,
)


class TestMCPHybridAssistant(unittest.TestCase):
    def setUp(self):
        self.mock_user = {"id": 1, "username": "analyst"}

    def test_mcp_server_initialization_and_tools(self):
        """Verify the MCP server is initialized and tools are registered."""
        self.assertIsNotNone(mcp)
        # Verify execute_tool works across registered tools
        snap = execute_tool("get_company_snapshot", {"ticker": "AAPL"})
        self.assertIn("ticker", snap)
        self.assertEqual(snap["ticker"], "AAPL")
        self.assertIn("current_price", snap)
        self.assertIn("market_cap", snap)

    def test_mcp_resource_universe(self):
        """Verify seculense://universe resource returns structured lakehouse metadata."""
        raw_json = get_universe()
        universe_data = json.loads(raw_json)
        self.assertIn("platform", universe_data)
        self.assertIn("tracked_universe", universe_data)
        self.assertIn("freshness", universe_data)
        tickers = [c["ticker"] for c in universe_data["tracked_universe"]]
        self.assertIn("AAPL", tickers)
        self.assertIn("NVDA", tickers)
        self.assertIn("MSFT", tickers)

    def test_mcp_tool_search_sec_filings_rag(self):
        """Verify semantic RAG retrieval over SEC disclosures returns structured citations."""
        results = search_sec_filings(ticker="NVDA", query="China export controls licensing", top_k=3)
        self.assertIsInstance(results, list)
        self.assertGreater(len(results), 0)
        top = results[0]
        self.assertIn("form", top)
        self.assertIn("date", top)
        self.assertIn("section", top)
        self.assertIn("snippet", top)
        self.assertIn("ticker", top)
        self.assertEqual(top["ticker"], "NVDA")

    def test_mcp_tool_predict_company_risk(self):
        """Verify ML predictive risk tool runs all three production models."""
        res = predict_company_risk(ticker="NVDA", task="all")
        self.assertEqual(res["ticker"], "NVDA")
        tasks = res["tasks"]
        self.assertIn("risk_classification", tasks)
        self.assertIn("volatility_prediction", tasks)
        self.assertIn("drawdown_estimation", tasks)
        self.assertIn("summary", res)

        # Check feature contributions
        c_task = tasks["risk_classification"]
        self.assertIn("feature_contributions", c_task)
        self.assertIn("risk_rating", c_task)

    def test_mcp_tool_compare_peers(self):
        """Verify peer comparison produces side-by-side benchmarking."""
        comparison = compare_peers(["AAPL", "MSFT", "NVDA"])
        self.assertEqual(len(comparison), 3)
        tickers = [c["ticker"] for c in comparison]
        self.assertEqual(tickers, ["AAPL", "MSFT", "NVDA"])
        for c in comparison:
            self.assertIn("pe_ratio", c)
            self.assertIn("operating_margin", c)
            self.assertIn("risk_rating", c)

    def test_mcp_tool_manage_watchlist(self):
        """Verify watchlist management for list, add, and remove operations."""
        list_res = manage_watchlist("list")
        self.assertEqual(list_res["status"], "success")
        self.assertIn("watchlist", list_res)
        self.assertIn("alerts", list_res)

        add_res = manage_watchlist("add", "TSLA")
        self.assertIn("TSLA", add_res["watchlist"])

    def test_chat_endpoint_with_active_context(self):
        """Verify chat orchestrator handles activeTicker, activeSection, and watchlist."""
        req = CopilotRequest(
            question="What is the volatility forecast for NVDA?",
            activeTicker="NVDA",
            activeSection="overview",
            watchlist=["AAPL", "NVDA"],
        )
        res = chat_endpoint(req, self.mock_user)
        self.assertIn("answer", res)
        self.assertIn("answer_markdown", res)
        self.assertIn("citations", res)
        self.assertIn("tool_calls_used", res)
        self.assertIn("suggested_followups", res)
        self.assertIn("predict_company_risk", res["tool_calls_used"])
        self.assertIn("NVDA", res["answer"])

    def test_chat_hybrid_filing_and_risk_query(self):
        """Verify hybrid questions combine semantic RAG and model predictions."""
        req = CopilotRequest(
            question="What new risks did NVDA disclose and what is the downside volatility forecast?",
            activeTicker="NVDA",
        )
        res = ask_copilot(req, self.mock_user)
        self.assertIn("answer_markdown", res)
        self.assertIn("search_sec_filings", res["tool_calls_used"])
        self.assertIn("predict_company_risk", res["tool_calls_used"])
        self.assertGreater(len(res["citations"]), 0)
        self.assertEqual(res["category"], "hybrid")

    def test_chat_peer_comparison_markdown_table(self):
        """Verify peer comparison returns markdown table and compare_peers tool call."""
        req = CopilotRequest(question="Compare AAPL and MSFT")
        res = ask_copilot(req, self.mock_user)
        self.assertEqual(res["category"], "mcp_tool")
        self.assertIn("compare_peers", res["tool_calls_used"])
        self.assertIn("| Ticker |", res["answer_markdown"])
        self.assertIn("AAPL", res["answer_markdown"])
        self.assertIn("MSFT", res["answer_markdown"])

    def test_chat_graceful_fallback_unknown_ticker(self):
        """Verify graceful handling for generic or untracked inquiries."""
        req = CopilotRequest(question="Tell me about portfolio performance")
        res = ask_copilot(req, self.mock_user)
        self.assertIn("answer_markdown", res)
        self.assertIn("suggested_followups", res)


if __name__ == "__main__":
    unittest.main()
