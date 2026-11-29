"""Unit test suite for SecuAI LLM-based Chatbot with RAG & MCP.

Tests:
1. System prompt configuration matching exact institutional research specifications.
2. Groq_API_Key resolution from .env and environment variables.
3. Out-of-domain / non-finance query guardrail (sports, recipes, trivia, coding).
4. Coverage notice for tickers outside the trained institutional universe.
5. Context awareness with activeTicker default fallback for follow-up questions.
6. Hybrid RAG + MCP tool integration with structured outputs and citations.
"""
import unittest

from secu_lense.copilot import (
    SECUAI_SYSTEM_PROMPT,
    TRACKED_UNIVERSE,
    get_groq_api_key,
    is_out_of_domain,
    build_out_of_domain_response,
    is_beginner_or_workflow_question,
    build_beginner_workflow_response,
    should_trigger_company_snapshot,
    get_groq_tools_for_query,
    lint_markdown_nested_lists,
)
from secu_lense.server.app import (
    CopilotRequest,
    ask_copilot,
    chat_endpoint,
)


class TestSecuAILLM(unittest.TestCase):
    def setUp(self):
        self.mock_user = {"id": 1, "username": "quant_analyst"}

    def test_system_prompt_structure_and_guardrails(self):
        """Verify the exact SecuAI system prompt contains all required sections."""
        self.assertIn("You are SecuAI, the intelligent financial research assistant", SECUAI_SYSTEM_PROMPT)
        self.assertIn("## Core Objectives", SECUAI_SYSTEM_PROMPT)
        self.assertIn("## Context Awareness", SECUAI_SYSTEM_PROMPT)
        self.assertIn("## Tool & Retrieval Rules (Hybrid RAG + MCP)", SECUAI_SYSTEM_PROMPT)
        self.assertIn("## Response Formatting & Guardrails", SECUAI_SYSTEM_PROMPT)
        self.assertIn("## Non-Finance / Out-of-Domain Queries", SECUAI_SYSTEM_PROMPT)
        self.assertIn("search_sec_filings", SECUAI_SYSTEM_PROMPT)
        self.assertIn("predict_company_risk", SECUAI_SYSTEM_PROMPT)

    def test_groq_api_key_resolution(self):
        """Verify Groq_API_Key is resolved from .env or environment."""
        key = get_groq_api_key()
        self.assertIsNotNone(key)
        self.assertTrue(len(key) > 10, "Groq API key should be present in .env or environment")
        self.assertTrue(key.startswith("gsk_"), "Groq API key should follow standard gsk_ prefix")

    def test_out_of_domain_detection(self):
        """Verify non-finance topics are caught by the guardrail."""
        self.assertTrue(is_out_of_domain("Give me a recipe for chocolate chip pancakes"))
        self.assertTrue(is_out_of_domain("Who won the last Super Bowl?"))
        self.assertTrue(is_out_of_domain("What is the capital of Australia?"))
        self.assertTrue(is_out_of_domain("Write a python function for quicksort"))
        self.assertTrue(is_out_of_domain("What is my horoscope for today?"))

        # Finance and market queries must NOT be marked out-of-domain
        self.assertFalse(is_out_of_domain("What new risks did NVDA disclose?"))
        self.assertFalse(is_out_of_domain("What is the PE ratio and market cap of Apple?"))
        self.assertFalse(is_out_of_domain("What was the gross margin trajectory for AAPL?"))
        self.assertFalse(is_out_of_domain("What are the event returns for MSFT?"))

    def test_out_of_domain_response_behavior(self):
        """Verify out-of-domain questions return a friendly refusal + activeTicker suggestions."""
        req = CopilotRequest(
            question="Can you give me a recipe for apple pie?",
            activeTicker="AAPL",
        )
        res = ask_copilot(req, self.mock_user)
        self.assertEqual(res["category"], "out_of_domain")
        self.assertIn("SEC EDGAR filing intelligence", res["answer"])
        self.assertIn("AAPL", res["answer"])
        self.assertGreater(len(res["suggested_followups"]), 0)

    def test_coverage_notice_for_untracked_ticker(self):
        """Verify queries for tickers outside the trained universe return a coverage notice."""
        req = CopilotRequest(
            question="What is the volatility and risk score for XYZCORP?",
            activeTicker="AAPL",
        )
        res = ask_copilot(req, self.mock_user)
        self.assertEqual(res["category"], "coverage_notice")
        self.assertIn("Coverage Notice", res["answer"])
        self.assertIn("XYZCORP", res["answer"])
        for ticker in TRACKED_UNIVERSE:
            self.assertIn(ticker, res["answer"])

    def test_context_awareness_active_ticker_fallback(self):
        """Verify follow-up queries without a named ticker use activeTicker."""
        req = CopilotRequest(
            question="What is the volatility forecast?",
            activeTicker="NVDA",
            activeSection="overview",
        )
        res = chat_endpoint(req, self.mock_user)
        self.assertIn("answer_markdown", res)
        # Should evaluate NVDA since activeTicker was injected
        self.assertIn("NVDA", res["answer_markdown"])
        self.assertIn("predict_company_risk", res["tool_calls_used"])

    def test_beginner_workflow_guidance(self):
        """Verify beginner / how-to-research inquiries return structured steps."""
        self.assertTrue(is_beginner_or_workflow_question("How should I research a stock for trading?"))
        self.assertTrue(is_beginner_or_workflow_question("How do I use this platform?"))

        res = build_beginner_workflow_response("NVDA", "overview")
        self.assertEqual(res["category"], "recommendations")
        self.assertIn("Workflow", res["answer_markdown"])
        self.assertIn("Filing Diffs", res["answer_markdown"])
        self.assertIn("Predictive Machine Learning", res["answer_markdown"])

    def test_what_is_nifty_resolution(self):
        """Verify 'what is nifty?' answers with NIFTY 50 index context without glossary failure."""
        req = CopilotRequest(
            question="what is nifty?",
            activeTicker="AAPL",
        )
        res = ask_copilot(req, self.mock_user)
        self.assertNotIn("couldn't find that exact term in the glossary", res["answer"].lower())
        self.assertIn("NIFTY", res["answer"])
        self.assertTrue(
            "National Stock Exchange" in res["answer"] or "index" in res["answer"].lower() or "50" in res["answer"]
        )
        self.assertIn(res["category"], ("financial_concept", "secuai_llm", "glossary"))

    def test_what_is_finance_resolution(self):
        """Verify 'what is finance' answers with core financial discipline principles."""
        req = CopilotRequest(
            question="what is finance",
            activeTicker="AAPL",
        )
        res = ask_copilot(req, self.mock_user)
        self.assertNotIn("couldn't find that exact term in the glossary", res["answer"].lower())
        self.assertTrue("finance" in res["answer"].lower() or "capital" in res["answer"].lower() or "money" in res["answer"].lower())
        self.assertIn(res["category"], ("financial_concept", "secuai_llm", "glossary"))

    def test_tool_call_guardrail_in_system_prompt(self):
        """Verify the exact tool-call guardrail rule is in the Groq system prompt."""
        expected_rule = (
            "Never reference internal tool names or Python/JSON function signatures in user-facing text, "
            "and never quote specific 10-K risk factors unless retrieved via the SEC RAG tool in the current turn."
        )
        self.assertIn(expected_rule, SECUAI_SYSTEM_PROMPT)

    def test_intent_based_snapshot_triggering(self):
        """Verify get_company_snapshot is only triggered when ticker/company or example is mentioned."""
        # Pure conceptual questions must NOT trigger snapshot
        self.assertFalse(should_trigger_company_snapshot("What is finance?"))
        self.assertFalse(should_trigger_company_snapshot("What is nifty?"))
        self.assertFalse(should_trigger_company_snapshot("Explain price to earnings ratio conceptually"))
        
        # Tools passed to LLM must omit get_company_snapshot for conceptual inquiries
        tools_conceptual = get_groq_tools_for_query("What is finance?")
        tool_names_conceptual = [t["function"]["name"] for t in tools_conceptual]
        self.assertNotIn("get_company_snapshot", tool_names_conceptual)

        # Questions mentioning a company or asking for an example MUST trigger snapshot
        self.assertTrue(should_trigger_company_snapshot("What is Apple's current valuation?"))
        self.assertTrue(should_trigger_company_snapshot("What is NVDA's stock price?"))
        self.assertTrue(should_trigger_company_snapshot("Explain P/E ratio with an example"))
        self.assertTrue(should_trigger_company_snapshot("Give me a snapshot of MSFT"))

        tools_example = get_groq_tools_for_query("Explain P/E ratio with an example")
        tool_names_example = [t["function"]["name"] for t in tools_example]
        self.assertIn("get_company_snapshot", tool_names_example)

    def test_markdown_linting_nested_lists(self):
        """Verify nested lists under numbered steps use bullet points (-) rather than restarting 1. numbering."""
        expected_rule = "Ensure nested lists under numbered steps use bullet points (-) rather than restarting 1. numbering."
        self.assertIn(expected_rule, SECUAI_SYSTEM_PROMPT)

        raw_markdown = (
            "1. Research Workflow:\n"
            "   1. Review Item 1A risk disclosures\n"
            "   2. Inspect newly added clauses\n"
            "2. Model Evaluation:\n"
            "   1. Check 30-day volatility forecast\n"
            "   2. Analyze maximum drawdown\n"
            "3. Peer Comparison"
        )
        linted = lint_markdown_nested_lists(raw_markdown)
        expected_linted = (
            "1. Research Workflow:\n"
            "   - Review Item 1A risk disclosures\n"
            "   - Inspect newly added clauses\n"
            "2. Model Evaluation:\n"
            "   - Check 30-day volatility forecast\n"
            "   - Analyze maximum drawdown\n"
            "3. Peer Comparison"
        )
        self.assertEqual(linted, expected_linted)


if __name__ == "__main__":
    unittest.main()
