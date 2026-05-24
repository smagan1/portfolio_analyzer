#!/usr/bin/env python3
"""Flask web app for Portfolio Tracker."""

import io
import sys
import re
from datetime import date
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from flask import Flask, render_template, request, jsonify

sys.path.insert(0, str(Path(__file__).parent))
from portfolio_tracker import load_csv, consolidate, Holding
import expense_ratio as er_module

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # 10 MB

# In-process caches
_yf_cache: dict = {}        # ticker -> {"name", "morningstar"}
_perf_cache: dict = {}      # ticker -> {"1M","3M","6M","YTD","1Y","3Y","5Y"}

_CUSIP_RE = re.compile(r"^[A-Z0-9]{9}$")
_CASH_TICKERS = {
    "cash", "fdrxx", "fdrxx**", "qderq", "qacds", "spaxx", "fzfxx",
    "vmfxx", "swvxx", "fdic", "core", "margin",
}

PERF_PERIODS = ["1M", "3M", "6M", "YTD", "1Y", "3Y", "5Y"]


def _is_cusip(ticker: str) -> bool:
    return bool(_CUSIP_RE.match(ticker.upper()))


def _is_cash(ticker: str) -> bool:
    return ticker.lower().strip().rstrip("*") in _CASH_TICKERS


# ── yfinance enrichment (name + morningstar) ─────────────────────────────────

def _fetch_one(ticker: str) -> tuple[str, dict]:
    try:
        import yfinance as yf
        info = yf.Ticker(ticker).info
        name = info.get("longName") or info.get("shortName") or ""

        # Expense ratio only applies to funds/ETFs, not individual equities
        quote_type = info.get("quoteType", "")
        if quote_type == "MUTUALFUND":
            # Resolution chain: Morningstar → EDGAR 497K → yfinance (last resort)
            # yfinance annualReportExpenseRatio is a decimal (0.0041 → 0.41%)
            resolved_er = er_module.resolve(ticker, fund_name=name, quote_type=quote_type)
            if resolved_er is None:
                yf_er = info.get("annualReportExpenseRatio")
                resolved_er = round(yf_er * 100, 4) if yf_er is not None else None
        elif quote_type == "ETF":
            # Resolution chain: Morningstar only (EDGAR 497K is wrong for ETFs) → yfinance
            # yfinance netExpenseRatio for ETFs is already in % form (0.08 → 0.08%)
            resolved_er = er_module.resolve(ticker, fund_name=name, quote_type=quote_type)
            if resolved_er is None:
                net_er = info.get("netExpenseRatio")
                resolved_er = round(net_er, 4) if net_er is not None else None
        else:
            resolved_er = None

        return ticker, {
            "name": name,
            "morningstar": info.get("morningStarOverallRating"),
            "expense_ratio": resolved_er,
            "quote_type": quote_type,   # "EQUITY", "MUTUALFUND", "ETF", etc.
        }
    except Exception:
        return ticker, {"name": "", "morningstar": None, "expense_ratio": None}


def enrich_tickers(tickers: list[str]) -> None:
    to_fetch = [t for t in tickers if t not in _yf_cache and not _is_cusip(t) and not _is_cash(t)]
    if not to_fetch:
        return
    with ThreadPoolExecutor(max_workers=8) as ex:
        for ticker, data in [f.result() for f in as_completed(
                {ex.submit(_fetch_one, t): t for t in to_fetch})]:
            _yf_cache[ticker] = data


# ── Performance calculation ───────────────────────────────────────────────────

def _fetch_perf_one(ticker: str) -> tuple[str, dict | None]:
    """Download monthly history and compute returns for all periods."""
    try:
        import yfinance as yf
        import pandas as pd
        hist = yf.download(ticker, period="max", interval="1mo",
                           progress=False, auto_adjust=True)
        if hist.empty:
            return ticker, None
        if isinstance(hist.columns, pd.MultiIndex):
            hist.columns = hist.columns.get_level_values(0)
        closes = hist["Close"].dropna()
        if len(closes) < 2:
            return ticker, None

        now = float(closes.iloc[-1])

        def ret(n_months: int):
            idx = -(n_months + 1)
            if abs(idx) > len(closes):
                return None
            then = float(closes.iloc[idx])
            return round((now - then) / then * 100, 2) if then else None

        year_start = closes[closes.index.year == date.today().year]
        ytd = None
        if len(year_start):
            then = float(year_start.iloc[0])
            ytd = round((now - then) / then * 100, 2) if then else None

        return ticker, {
            "1M": ret(1), "3M": ret(3), "6M": ret(6),
            "YTD": ytd,
            "1Y": ret(12), "3Y": ret(36), "5Y": ret(60),
        }
    except Exception:
        return ticker, None


def fetch_performance(tickers: list[str]) -> None:
    """Populate _perf_cache for any uncached, fetchable tickers."""
    to_fetch = [
        t for t in tickers
        if t not in _perf_cache and not _is_cusip(t) and not _is_cash(t)
    ]
    if not to_fetch:
        return
    with ThreadPoolExecutor(max_workers=8) as ex:
        for ticker, data in [f.result() for f in as_completed(
                {ex.submit(_fetch_perf_one, t): t for t in to_fetch})]:
            _perf_cache[ticker] = data  # None means no data available


# ── Row helpers ───────────────────────────────────────────────────────────────

def _holdings_to_rows(holdings: list) -> list[dict]:
    return [
        {
            "ticker": h.ticker,
            "name": h.name or "",
            "current_value": h.current_value,
            "cost_basis": h.cost_basis,
            "gain_loss": h.gain_loss,
            "morningstar": None,
            "expense_ratio": None,
            "quote_type": None,
            # CSV-supplied ER kept separately so enrichment can fall back to it
            "_csv_expense_ratio": h.expense_ratio,
        }
        for h in holdings
    ]


def _apply_enrichment(rows: list[dict]) -> None:
    for row in rows:
        yf = _yf_cache.get(row["ticker"], {})
        if not row["name"] or row["name"] == "—":
            row["name"] = yf.get("name") or "—"
        row["morningstar"] = yf.get("morningstar")
        row["quote_type"]  = yf.get("quote_type")
        # Prefer Morningstar/EDGAR resolved ER → CSV value → yfinance (already in yf cache)
        resolved = yf.get("expense_ratio")
        row["expense_ratio"] = (
            resolved
            if resolved is not None
            else row.get("_csv_expense_ratio")
        )
        row.pop("_csv_expense_ratio", None)  # clean up internal field


# ── Routes ────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")


def _build_file_data(path_or_name, holdings, cash, rows):
    name = path_or_name if isinstance(path_or_name, str) else path_or_name.name
    return {"name": name, "count": len(holdings), "holdings": rows, "cash": cash}


@app.route("/sample")
def sample():
    samples_dir = Path(__file__).parent / "samples"
    file_data = []
    all_tickers = []
    for csv_path in sorted(samples_dir.glob("*.csv")):
        holdings, cash = load_csv(csv_path)
        rows = _holdings_to_rows(holdings)
        all_tickers.extend(r["ticker"] for r in rows)
        file_data.append(_build_file_data(csv_path, holdings, cash, rows))

    if not file_data:
        return jsonify({"error": "No sample files found."}), 404

    enrich_tickers(list(set(all_tickers)))
    for fd in file_data:
        _apply_enrichment(fd["holdings"])

    return jsonify({"files": file_data})


@app.route("/upload", methods=["POST"])
def upload():
    files = request.files.getlist("files")
    if not files or all(f.filename == "" for f in files):
        return jsonify({"error": "No files uploaded."}), 400

    file_data = []
    file_errors = []
    all_tickers = []
    for f in files:
        if not f.filename:
            continue
        try:
            content = f.read().decode("utf-8-sig")
            tmp_path = _TempCSV(f.filename, content)
            holdings, cash = load_csv(tmp_path)
            if not holdings and cash == 0:
                file_errors.append({"name": f.filename, "error": "No securities found — unsupported format or empty file."})
                continue
            rows = _holdings_to_rows(holdings)
            all_tickers.extend(r["ticker"] for r in rows)
            file_data.append(_build_file_data(f.filename, holdings, cash, rows))
        except Exception as e:
            file_errors.append({"name": f.filename, "error": f"Could not read file: {e}"})

    if not file_data and file_errors:
        msg = file_errors[0]["error"] if len(file_errors) == 1 else "None of the uploaded files could be parsed."
        return jsonify({"error": msg, "errors": file_errors}), 400

    enrich_tickers(list(set(all_tickers)))
    for fd in file_data:
        _apply_enrichment(fd["holdings"])

    return jsonify({"files": file_data, "errors": file_errors})


@app.route("/performance", methods=["POST"])
def performance():
    """Accept a JSON list of tickers, return performance data for each.
    Also returns SPY benchmark so the client can compare 1Y/3Y/5Y."""
    tickers = request.json.get("tickers", [])
    if not tickers:
        return jsonify({"error": "No tickers provided."}), 400

    all_to_fetch = list(set(tickers + ["SPY"]))
    fetch_performance(all_to_fetch)

    result = {}
    for t in tickers:
        result[t] = _perf_cache.get(t)  # may be None
    spy = _perf_cache.get("SPY")

    return jsonify({"performance": result, "spy": spy})


# ── _TempCSV ──────────────────────────────────────────────────────────────────

class _TempCSV:
    def __init__(self, name: str, content: str):
        self.name = name
        self._content = content

    def __str__(self): return self.name
    def exists(self): return True
    def open(self, *args, **kwargs): return io.StringIO(self._content)
    def __fspath__(self): return self.name


import builtins as _builtins
_real_open = _builtins.open

def _patched_open(file, *args, **kwargs):
    if isinstance(file, _TempCSV):
        return file.open(*args, **kwargs)
    return _real_open(file, *args, **kwargs)

_builtins.open = _patched_open


if __name__ == "__main__":
    app.run(debug=True, port=5050)
