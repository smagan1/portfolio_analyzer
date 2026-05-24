"""
expense_ratio.py — Multi-source expense ratio resolution.

Resolution chain (each step only runs if the previous returns None):
  1. In-memory + disk cache (30-day TTL)
  2. Morningstar embedded-JSON page scrape   → fast, accurate
  3. SEC EDGAR 497K full-text search         → authoritative, covers all SEC-registered funds
  4. Returns None — caller falls back to CSV value, then yfinance

All returned values are in **percent** form (e.g. 0.015 means 0.015%).
"""

import json
import re
import time
import requests
from bs4 import BeautifulSoup
from pathlib import Path
from typing import Optional

# ── Cache ─────────────────────────────────────────────────────────────────────

_CACHE_FILE     = Path(__file__).parent / ".er_cache.json"
_CACHE_TTL_HIT  = 30 * 24 * 3600   # 30 days  — keep confirmed values long
_CACHE_TTL_MISS =      24 * 3600   # 24 hours — retry failed lookups next day
_cache: dict = {}

def _load_cache() -> None:
    global _cache
    try:
        if _CACHE_FILE.exists():
            _cache = json.loads(_CACHE_FILE.read_text())
    except Exception:
        _cache = {}

def _save_cache() -> None:
    try:
        _CACHE_FILE.write_text(json.dumps(_cache))
    except Exception:
        pass

def _cache_get(ticker: str) -> Optional[float]:
    entry = _cache.get(ticker)
    if entry:
        er  = entry.get("er")
        ttl = _CACHE_TTL_HIT if er is not None else _CACHE_TTL_MISS
        if (time.time() - entry.get("ts", 0)) < ttl:
            return er   # float = confirmed value; None = recently tried & failed
    return "MISS"       # sentinel: not cached or stale — try sources again

def _cache_set(ticker: str, er: Optional[float]) -> None:
    _cache[ticker] = {"er": er, "ts": time.time()}
    _save_cache()

_load_cache()


# ── Public API ────────────────────────────────────────────────────────────────

_HEADERS = {
    "User-Agent": "PortfolioTracker/1.0 (research use; contact@example.com)",
    "Accept-Language": "en-US,en;q=0.9",
}
_TIMEOUT = 12


def resolve(ticker: str, fund_name: str = "", quote_type: str = "") -> Optional[float]:
    """
    Return expense ratio in % from the most reliable available source,
    or None if no reliable source found (caller should fall back to CSV / yfinance).
    Results are cached on disk for 30 days.

    quote_type: pass the yfinance quoteType ("ETF", "MUTUALFUND", etc.) to gate
    which sources are tried.  EDGAR 497K is skipped for ETFs — ETFs do not file
    497K documents, so any match is a *mutual fund that holds the ETF*, not the
    ETF itself, which returns the wrong expense ratio.
    """
    cached = _cache_get(ticker)
    if cached != "MISS":
        return cached          # could be float or None (previously tried & failed)

    er = _from_morningstar(ticker)
    if er is None and quote_type != "ETF":
        # EDGAR 497K is authoritative for mutual funds but wrong for ETFs
        er = _from_edgar_497k(ticker)

    _cache_set(ticker, er)
    return er


# ── Source 1: Morningstar ─────────────────────────────────────────────────────

def _from_morningstar(ticker: str) -> Optional[float]:
    """
    Scrape Morningstar's fund quote page.  The page embeds fund data as a JS
    object containing `adjustedExpenseRatio:{value:<float>}` where the float
    is already in percent form (e.g. 0.015 → 0.015%).
    """
    try:
        url = f"https://www.morningstar.com/funds/xnas/{ticker}/quote"
        r = requests.get(url, headers=_HEADERS, timeout=_TIMEOUT)
        if r.status_code != 200 or len(r.text) < 10_000:
            return None
        m = re.search(r"adjustedExpenseRatio:\{value:([\d.]+)", r.text)
        if m:
            return float(m.group(1))   # already in % (e.g. 0.015 = 0.015%)
        return None
    except Exception:
        return None


# ── Source 2: SEC EDGAR 497K (summary prospectus fee table) ──────────────────

_EDGAR_FTS = "https://efts.sec.gov/LATEST/search-index"
_EDGAR_ARCHIVES = "https://www.sec.gov/Archives/edgar/data"


def _from_edgar_497k(ticker: str) -> Optional[float]:
    """
    Search EDGAR full-text for the most recent 497K filing that mentions
    the ticker, fetch the HTML, and parse 'Total annual operating expenses'.
    """
    try:
        hits = _edgar_search(ticker)
        for hit in hits:
            er = _edgar_fetch_er(hit, ticker)
            if er is not None:
                return er
        return None
    except Exception:
        return None


def _edgar_search(ticker: str) -> list[dict]:
    """Return EDGAR full-text search hits for 497K filings mentioning ticker,
    sorted most-recent first."""
    r = requests.get(
        _EDGAR_FTS,
        params={
            "q": f'"{ticker}"',
            "forms": "497K",
            "dateRange": "custom",
            "startdt": "2023-01-01",
        },
        headers=_HEADERS,
        timeout=_TIMEOUT,
    )
    r.raise_for_status()
    hits = r.json().get("hits", {}).get("hits", [])
    # Sort by file_date descending (most recent first)
    hits.sort(key=lambda h: h.get("_source", {}).get("file_date", ""), reverse=True)
    return hits


def _edgar_fetch_er(hit: dict, ticker: str) -> Optional[float]:
    """Given one EDGAR search hit, fetch the 497K document and parse the ER."""
    try:
        src = hit.get("_source", {})
        adsh = src.get("adsh", "")          # e.g. "0000819118-26-000073"
        adsh_clean = adsh.replace("-", "")  # e.g. "000081911826000073"
        ciks = src.get("ciks", [])
        if not adsh or not ciks:
            return None
        cik = int(ciks[0])

        # Fetch the filing index HTML to find the primary document filename
        idx_url = (
            f"{_EDGAR_ARCHIVES}/{cik}/{adsh_clean}/{adsh}-index.html"
        )
        idx_r = requests.get(idx_url, headers=_HEADERS, timeout=_TIMEOUT)
        idx_r.raise_for_status()

        soup = BeautifulSoup(idx_r.text, "html.parser")
        primary_doc = None
        archive_prefix = f"/Archives/edgar/data/{cik}/{adsh_clean}/"
        for a in soup.find_all("a", href=True):
            href = a["href"]
            # Only consider links that are actual documents in this filing
            if href.startswith(archive_prefix):
                base = href.split("/")[-1]
                if (
                    base.lower().endswith((".htm", ".html"))
                    and "index" not in base.lower()
                    and "header" not in base.lower()
                ):
                    primary_doc = base
                    break
        if not primary_doc:
            return None

        # Fetch and parse the primary document
        doc_url = f"{_EDGAR_ARCHIVES}/{cik}/{adsh_clean}/{primary_doc}"
        doc_r = requests.get(doc_url, headers=_HEADERS, timeout=_TIMEOUT)
        doc_r.raise_for_status()

        return _parse_497k_html(doc_r.text, ticker)
    except Exception:
        return None


def _parse_497k_html(html: str, ticker: str) -> Optional[float]:
    """
    Parse 'Total annual operating expenses' from a 497K fee table.
    The filing must mention the ticker to confirm it covers the right fund.
    Returns the value already in % (e.g. 0.60 for 0.60%).

    For multi-share-class filings, returns the first (lowest-cost) value,
    which typically corresponds to the institutional / investor share class.
    """
    if ticker.upper() not in html.upper():
        return None

    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(" ", strip=True)

    # Match "Total annual [fund] operating expenses" with generous whitespace
    # before the first percentage. Works for both single and multi-class tables.
    m = re.search(
        r"[Tt]otal\s+[Aa]nnual\s+(?:[Ff]und\s+)?[Oo]perating\s+[Ee]xpenses"
        r"(?:\s+[Aa]fter[^%]{0,150})?"   # skip "After fee waiver" variant
        r"[\s\S]{0,300}?"                 # allow generous whitespace / newlines
        r"([0-9]+\.[0-9]+)\s*%",          # first percentage found
        text,
    )
    if m:
        val = float(m.group(1))
        # Sanity check: mutual fund ER should be between 0 and 5%
        if 0 < val < 5:
            return val

    return None
