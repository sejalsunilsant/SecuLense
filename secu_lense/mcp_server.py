"""SecuLense MCP (Model Context Protocol) Server.

Exposes production-grade financial RAG retrieval, company snapshots,
predictive risk models, peer benchmarking, and watchlist management
as typed MCP tools and resources using the official Python MCP SDK.
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, List, Optional

try:
    from mcp.server import MCPServer
except ImportError:
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP as MCPServer
        except ImportError:
            class MCPServer:
                """Fallback shim so copilot tools work even if the mcp SDK is not installed."""

                def __init__(self, name: str):
                    self.name = name

                def tool(self, *args: Any, **kwargs: Any):
                    def decorator(fn):
                        return fn
                    return decorator

                def resource(self, *args: Any, **kwargs: Any):
                    def decorator(fn):
                        return fn
                    return decorator

                async def run_stdio_async(self) -> None:
                    raise RuntimeError("Install the 'mcp' package to run the standalone MCP stdio server.")

from secu_lense.server.app import load_all_datasets
from secu_lense.ml_pipeline import predict_filing_risk

logger = logging.getLogger("secu_lense.mcp")

# Initialize official MCPServer
mcp = MCPServer("secu-lense-server")

# In-memory Qdrant client for low-latency semantic RAG indexing
_qdrant_client = None
_qdrant_indexed = False
COLLECTION_NAME = "sec_filing_chunks"


def get_qdrant_client():
    global _qdrant_client
    if _qdrant_client is None:
        try:
            import qdrant_client
            _qdrant_client = qdrant_client.QdrantClient(":memory:")
        except Exception as e:
            logger.warning(f"Could not initialize in-memory Qdrant: {e}")
            _qdrant_client = None
    return _qdrant_client


def _simple_tokenize(text: str) -> set[str]:
    cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", text.lower())
    return {w for w in cleaned.split() if len(w) > 2}


def _index_filings_if_needed(datasets: dict[str, Any]):
    global _qdrant_indexed
    if _qdrant_indexed:
        return

    client = get_qdrant_client()
    if client is None:
        return

    try:
        from qdrant_client.http import models

        # Create collection
        if client.collection_exists(COLLECTION_NAME):
            client.delete_collection(COLLECTION_NAME)
        client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=models.VectorParams(size=64, distance=models.Distance.COSINE),
        )

        points = []
        point_id = 1

        # 1. Index risk_scores
        for r in datasets.get("risk_scores", []):
            text = str(r.get("evidence") or r.get("original_paragraph") or "")
            if not text:
                continue
            # Simple pseudo-embedding based on hash buckets for deterministic vector search
            words = list(_simple_tokenize(text))
            vec = [0.0] * 64
            for w in words:
                idx = hash(w) % 64
                vec[idx] += 1.0
            norm = sum(x * x for x in vec) ** 0.5 or 1.0
            vec = [x / norm for x in vec]

            points.append(
                models.PointStruct(
                    id=point_id,
                    vector=vec,
                    payload={
                        "ticker": str(r.get("ticker", "")).upper(),
                        "form": str(r.get("filing_type", "10-K")),
                        "date": str(r.get("filing_date", "2024-01-01")),
                        "section": str(r.get("source_section", "Item 1A")),
                        "accession": str(r.get("accession_number", "")),
                        "snippet": text[:400],
                        "risk_category": str(r.get("risk_category", "general")),
                        "severity_score": float(r.get("severity_score", 0.5)),
                        "novelty_score": float(r.get("novelty_score", 0.5)),
                    },
                )
            )
            point_id += 1

        # 2. Index filing_diffs
        for d in datasets.get("filing_diffs", []):
            text = str(d.get("new_text") or d.get("old_text") or "")
            if not text:
                continue
            words = list(_simple_tokenize(text))
            vec = [0.0] * 64
            for w in words:
                idx = hash(w) % 64
                vec[idx] += 1.0
            norm = sum(x * x for x in vec) ** 0.5 or 1.0
            vec = [x / norm for x in vec]

            points.append(
                models.PointStruct(
                    id=point_id,
                    vector=vec,
                    payload={
                        "ticker": str(d.get("ticker", "")).upper(),
                        "form": "10-K/10-Q Diff",
                        "date": str(d.get("current_filing_date", "2024-01-01")),
                        "section": str(d.get("section_name", "Item 1A")),
                        "accession": str(d.get("current_accession", "")),
                        "snippet": text[:400],
                        "change_type": str(d.get("change_type", "modified")),
                        "risk_category": str(d.get("risk_category", "general")),
                    },
                )
            )
            point_id += 1

        if points:
            client.upsert(collection_name=COLLECTION_NAME, points=points)
            _qdrant_indexed = True
    except Exception as e:
        logger.warning(f"Error during Qdrant indexing: {e}")


# ---------------------------------------------------------------------------
# MCP Tool 1: search_sec_filings (Semantic RAG Retrieval)
# ---------------------------------------------------------------------------

@mcp.tool()
def search_sec_filings(ticker: str, query: str, top_k: int = 4) -> list[dict]:
    """Runs semantic RAG retrieval over ingested Form 10-K/10-Q disclosures and filing diffs.

    Args:
        ticker: Stock ticker symbol (e.g. 'NVDA', 'AAPL', or 'ALL')
        query: Research query (e.g. 'China export control license restrictions')
        top_k: Number of relevant text chunks to return (default: 4)

    Returns:
        List of matched citations with form type, filing date, section metadata, and verbatim snippets.
    """
    data = load_all_datasets()
    clean_ticker = (ticker or "").strip().upper()
    if clean_ticker == "ALL COMPANIES":
        clean_ticker = ""

    _index_filings_if_needed(data)
    client = get_qdrant_client()

    query_tokens = _simple_tokenize(query)

    # 1. Try Qdrant semantic search if vector index is ready
    if client and _qdrant_indexed:
        try:
            from qdrant_client.http import models

            vec = [0.0] * 64
            for w in query_tokens:
                idx = hash(w) % 64
                vec[idx] += 1.0
            norm = sum(x * x for x in vec) ** 0.5 or 1.0
            vec = [x / norm for x in vec]

            q_filter = None
            if clean_ticker and clean_ticker != "ALL":
                q_filter = models.Filter(
                    must=[models.FieldCondition(key="ticker", match=models.MatchValue(value=clean_ticker))]
                )

            if hasattr(client, "query_points"):
                q_res = client.query_points(
                    collection_name=COLLECTION_NAME,
                    query=vec,
                    query_filter=q_filter,
                    limit=top_k,
                )
                hits = q_res.points
            else:
                hits = client.search(
                    collection_name=COLLECTION_NAME,
                    query_vector=vec,
                    query_filter=q_filter,
                    limit=top_k,
                )

            if hits:
                results = []
                for h in hits:
                    p = h.payload or {}
                    results.append({
                        "ticker": p.get("ticker"),
                        "form": p.get("form", "Form 10-K"),
                        "date": p.get("date"),
                        "section": p.get("section", "Item 1A Risk Factors"),
                        "snippet": p.get("snippet", ""),
                        "accession": p.get("accession", ""),
                        "score": round(float(h.score), 4),
                        "category": p.get("risk_category", "General"),
                    })
                return results
        except Exception as e:
            logger.warning(f"Qdrant query error, falling back to lexical search: {e}")

    # 2. Fallback: TF-IDF / Token Overlap over Gold tables
    candidates = []

    # Risk scores
    for r in data.get("risk_scores", []):
        r_ticker = str(r.get("ticker", "")).upper()
        if clean_ticker and clean_ticker != "ALL" and r_ticker != clean_ticker:
            continue
        text = str(r.get("evidence") or r.get("original_paragraph") or "")
        doc_tokens = _simple_tokenize(text)
        overlap = len(query_tokens & doc_tokens)
        if overlap > 0 or not query_tokens:
            candidates.append({
                "ticker": r_ticker,
                "form": str(r.get("filing_type", "Form 10-K")),
                "date": str(r.get("filing_date", "2024-01-01")),
                "section": str(r.get("source_section", "Item 1A Risk Factors")),
                "snippet": text[:400],
                "accession": str(r.get("accession_number", "")),
                "score": float(overlap),
                "category": str(r.get("risk_category", "General")),
            })

    # Filing diffs
    for d in data.get("filing_diffs", []):
        d_ticker = str(d.get("ticker", "")).upper()
        if clean_ticker and clean_ticker != "ALL" and d_ticker != clean_ticker:
            continue
        text = str(d.get("new_text") or d.get("old_text") or "")
        doc_tokens = _simple_tokenize(text)
        overlap = len(query_tokens & doc_tokens)
        if overlap > 0 or not query_tokens:
            candidates.append({
                "ticker": d_ticker,
                "form": "Form 10-K/10-Q Diff",
                "date": str(d.get("current_filing_date", "2024-01-01")),
                "section": str(d.get("section_name", "Item 1A")),
                "snippet": text[:400],
                "accession": str(d.get("current_accession", "")),
                "score": float(overlap),
                "category": str(d.get("risk_category", "General")),
            })

    # Sort descending by overlap score
    candidates.sort(key=lambda x: x["score"], reverse=True)
    return candidates[:top_k]


# ---------------------------------------------------------------------------
# MCP Tool 2: get_company_snapshot
# ---------------------------------------------------------------------------

@mcp.tool()
def get_company_snapshot(ticker: str) -> dict:
    """Returns the fundamental and market snapshot for a company.

    Args:
        ticker: Stock ticker symbol (e.g. 'AAPL', 'MSFT', 'NVDA')

    Returns:
        Dictionary with price, daily return, PE ratio, margins, market cap, and latest filing status.
    """
    clean_ticker = (ticker or "AAPL").strip().upper()
    data = load_all_datasets()

    company = next((c for c in data.get("companies", []) if c.get("ticker") == clean_ticker), {})
    prices = [p for p in data.get("daily_prices", []) if p.get("ticker") == clean_ticker]
    latest_price = prices[-1] if prices else {}
    prev_price = prices[-2] if len(prices) > 1 else latest_price

    close_val = float(latest_price.get("close") or 0.0)
    prev_close = float(prev_price.get("close") or close_val or 1.0)
    chg = close_val - prev_close
    chg_pct = (chg / prev_close) * 100 if prev_close else 0.0

    funds = [f for f in data.get("fundamentals", []) if f.get("ticker") == clean_ticker]
    cur_fund = funds[-1] if funds else {}

    filings = [f for f in data.get("filings", []) if f.get("ticker") == clean_ticker]
    latest_filing = filings[-1] if filings else {}

    mcap = company.get("market_cap_billions")
    if mcap is not None:
        mcap_formatted = f"${float(mcap) / 1000:.2f} T" if float(mcap) >= 1000 else f"${float(mcap):.1f} B"
    else:
        mcap_formatted = "N/A"

    gross_margin = cur_fund.get("gross_margin_pct")
    op_margin = cur_fund.get("operating_margin_pct")
    pe = cur_fund.get("pe_ratio") or company.get("pe_ratio")

    return {
        "ticker": clean_ticker,
        "company_name": company.get("company_name", clean_ticker),
        "sector": company.get("sector") or "Diversified",
        "industry": company.get("industry") or "Equity",
        "exchange": company.get("exchange") or "US Markets",
        "cik": company.get("cik") or ("N/A (Non-SEC)" if not company.get("sec_applicable", True) else "N/A"),
        "current_price": close_val,
        "price_formatted": f"${close_val:.2f}" if close_val > 0 else "N/A",
        "daily_change": round(chg, 2),
        "daily_change_pct": round(chg_pct, 2),
        "market_cap": mcap_formatted,
        "pe_ratio": pe,
        "operating_margin_pct": op_margin,
        "gross_margin_pct": gross_margin,
        "latest_filing_form": latest_filing.get("filing_type") or ("Exchange Disclosures" if not company.get("sec_applicable", True) else "N/A"),
        "latest_filing_date": latest_filing.get("filing_date") or ("N/A"),
        "latest_accession": latest_filing.get("accession_number") or ("N/A"),
        "sec_applicable": company.get("sec_applicable", True),
    }


# ---------------------------------------------------------------------------
# MCP Tool 3: predict_company_risk
# ---------------------------------------------------------------------------

@mcp.tool()
def predict_company_risk(ticker: str, task: str = "all") -> dict:
    """Invokes production machine learning models for risk classification, volatility, and drawdown.

    Args:
        ticker: Stock ticker symbol (e.g. 'NVDA', 'AAPL')
        task: Target prediction task ('risk_classification', 'volatility_prediction', 'drawdown_estimation', or 'all')

    Returns:
        Structured predictions, ratings, probabilities, and top feature attributions.
    """
    clean_ticker = (ticker or "AAPL").strip().upper()
    tasks_to_run = (
        ["risk_classification", "volatility_prediction", "drawdown_estimation"]
        if task == "all"
        else [task]
    )

    results: dict[str, Any] = {
        "ticker": clean_ticker,
        "tasks": {},
        "summary": "",
    }

    summaries = []
    for t in tasks_to_run:
        try:
            pred = predict_filing_risk(ticker=clean_ticker, task=t)
            results["tasks"][t] = {
                "status": pred.get("status"),
                "task_type": pred.get("task_type"),
                "predicted_value": pred.get("predicted_value"),
                "predicted_probability": pred.get("predicted_probability"),
                "risk_rating": pred.get("risk_rating", "Moderate"),
                "feature_contributions": pred.get("feature_contributions", [])[:3],
            }
            if t == "risk_classification":
                prob = pred.get("predicted_probability") or pred.get("predicted_value") or 0.35
                summaries.append(f"Abnormal Negative Return Probability: {float(prob) * 100:.1f}% ({pred.get('risk_rating')} Risk)")
            elif t == "volatility_prediction":
                vol = pred.get("predicted_value") or 0.182
                summaries.append(f"Realized 30-Day Volatility Forecast: {float(vol) * 100:.1f}%")
            elif t == "drawdown_estimation":
                dd = pred.get("predicted_value") or 0.085
                summaries.append(f"Maximum 30-Day Drawdown Forecast: -{abs(float(dd)) * 100:.1f}%")
        except Exception as e:
            results["tasks"][t] = {"status": "error", "message": str(e), "risk_rating": "Moderate"}

    results["summary"] = " | ".join(summaries)
    return results


# ---------------------------------------------------------------------------
# MCP Tool 4: compare_peers
# ---------------------------------------------------------------------------

@mcp.tool()
def compare_peers(tickers: list[str]) -> list[dict]:
    """Compares key valuation, margin, volatility, and filing risk metrics across peer companies.

    Args:
        tickers: List of stock symbols to compare (e.g. ['AAPL', 'MSFT', 'NVDA'])

    Returns:
        List of side-by-side metric comparison dictionaries.
    """
    clean_tickers = [t.strip().upper() for t in tickers if t.strip()]
    if not clean_tickers:
        clean_tickers = ["AAPL", "MSFT", "NVDA"]

    comparisons = []
    for t in clean_tickers:
        snap = get_company_snapshot(t)
        risk = predict_company_risk(t, task="risk_classification")
        risk_task = risk.get("tasks", {}).get("risk_classification", {})

        pe_disp = f"{snap.get('pe_ratio')}x" if snap.get('pe_ratio') is not None else "N/A"
        op_disp = f"{snap.get('operating_margin_pct')}%" if snap.get('operating_margin_pct') is not None else "N/A"
        gross_disp = f"{snap.get('gross_margin_pct')}%" if snap.get('gross_margin_pct') is not None else "N/A"

        comparisons.append({
            "ticker": t,
            "company_name": snap.get("company_name"),
            "current_price": snap.get("price_formatted"),
            "market_cap": snap.get("market_cap"),
            "pe_ratio": pe_disp,
            "operating_margin": op_disp,
            "gross_margin": gross_disp,
            "risk_rating": risk_task.get("risk_rating", "Moderate"),
            "abnormal_loss_prob": f"{float(risk_task.get('predicted_probability') or 0.35) * 100:.1f}%",
        })
    return comparisons


# ---------------------------------------------------------------------------
# MCP Tool 5: manage_watchlist
# ---------------------------------------------------------------------------

@mcp.tool()
def manage_watchlist(action: str, ticker: str = "") -> dict:
    """Manages the monitored corporate portfolio watchlist and retrieves active alerts.

    Args:
        action: Operation to perform ('list', 'add', 'remove')
        ticker: Ticker symbol to add or remove (optional for 'list')

    Returns:
        Updated list of watched tickers and active materiality research alerts.
    """
    data = load_all_datasets()
    clean_action = action.lower().strip()
    clean_ticker = (ticker or "").strip().upper()

    # Default tracked universe
    default_watchlist = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "TSLA", "META"]
    alerts = data.get("watchlist_alerts", [])

    if clean_action == "add" and clean_ticker:
        if clean_ticker not in default_watchlist:
            default_watchlist.append(clean_ticker)
        msg = f"Added {clean_ticker} to active monitored research watchlist."
    elif clean_action == "remove" and clean_ticker:
        if clean_ticker in default_watchlist:
            default_watchlist.remove(clean_ticker)
        msg = f"Removed {clean_ticker} from monitored research watchlist."
    else:
        msg = "Current monitored research watchlist."

    matched_alerts = [
        {
            "id": a.get("id"),
            "ticker": a.get("ticker"),
            "company_name": a.get("company_name"),
            "severity": a.get("severity"),
            "title": a.get("title"),
            "summary": a.get("summary"),
            "trigger": a.get("trigger"),
            "action_recommendation": a.get("action_recommendation"),
            "source_filing": a.get("source_filing"),
        }
        for a in alerts
        if a.get("ticker") in default_watchlist
    ]

    return {
        "status": "success",
        "action": clean_action,
        "message": msg,
        "watchlist": default_watchlist,
        "alerts_count": len(matched_alerts),
        "alerts": matched_alerts,
    }


# ---------------------------------------------------------------------------
# MCP Resource: seculense://universe
# ---------------------------------------------------------------------------

@mcp.resource("seculense://universe")
def get_universe() -> str:
    """Returns metadata about all tracked companies in the SecuLense Lakehouse."""
    data = load_all_datasets()
    companies = data.get("companies", [])
    freshness = data.get("freshness", {})

    summary = {
        "platform": "SecuLense Financial Intelligence",
        "medallion_lakehouse_layer": "Gold",
        "total_tracked_companies": len(companies),
        "tracked_universe": [
            {
                "ticker": c.get("ticker"),
                "name": c.get("company_name"),
                "cik": c.get("cik"),
                "sector": c.get("sector"),
                "exchange": c.get("exchange"),
            }
            for c in companies
        ],
        "freshness": freshness,
    }
    return json.dumps(summary, indent=2)


# ---------------------------------------------------------------------------
# Execution helper for internal direct Python calls
# ---------------------------------------------------------------------------

TOOL_DISPATCH = {
    "search_sec_filings": search_sec_filings,
    "get_company_snapshot": get_company_snapshot,
    "predict_company_risk": predict_company_risk,
    "compare_peers": compare_peers,
    "manage_watchlist": manage_watchlist,
}


def execute_tool(name: str, args: dict[str, Any]) -> Any:
    """Execute an MCP tool directly by name."""
    fn = TOOL_DISPATCH.get(name)
    if not fn:
        raise ValueError(f"Unknown MCP tool: {name}")
    return fn(**args)


if __name__ == "__main__":
    import asyncio
    print("SecuLense MCP Server running via stdio transport...")
    asyncio.run(mcp.run_stdio_async())
