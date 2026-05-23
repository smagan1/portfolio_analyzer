#!/usr/bin/env python3
"""
Portfolio Tracker - Consolidates brokerage CSVs and displays unified holdings.
"""

import csv
import sys
import re
import argparse
from pathlib import Path
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional

try:
    from rich.console import Console
    from rich.table import Table
    from rich import box
    HAS_RICH = True
except ImportError:
    HAS_RICH = False


# --- Column name aliases for flexible CSV detection ---

TICKER_ALIASES = [
    "symbol", "ticker", "stock", "security", "stock symbol", "stock ticker",
    "instrument", "scrip", "equity", "asset", "code",
]
NAME_ALIASES = [
    "name", "description", "security name", "stock name", "company",
    "company name", "instrument name", "asset name", "long name", "instrument",
]
CURRENT_VALUE_ALIASES = [
    "current value", "market value", "value", "mkt value", "total value",
    "current market value", "portfolio value", "amount", "market val",
    "total market value", "current amount", "equity",
]
COST_BASIS_ALIASES = [
    "cost basis", "total cost", "book value", "book cost",
    "invested", "total invested", "principal", "cost basis total",
    "total cost basis",
]
# Per-share cost aliases (require multiplication by quantity)
COST_PER_SHARE_ALIASES = [
    "average cost", "avg cost", "avg price", "average price",
    "purchase price", "cost per share", "avg cost basis",
]
QUANTITY_ALIASES = [
    "quantity", "qty", "shares", "units", "share quantity", "num shares",
]
EXPENSE_RATIO_ALIASES = [
    "expense ratio", "net expense ratio", "total expense ratio",
    "expense_ratio", "net_expense_ratio", "total_expense_ratio",
    "mer", "management expense ratio", "annual expense ratio",
]

GAIN_LOSS_ALIASES = [
    "gain/loss", "gain loss", "gain or loss", "unrealized gain/loss",
    "unrealized gain loss", "p&l", "pnl", "profit loss", "profit/loss",
    "total gain/loss", "total gain loss", "unrealized pl", "unrealized p/l",
    "unrealized g/l", "g/l amt", "g/l", "gain", "loss",
]

# All alias groups used for header-row scoring
_ALL_ALIAS_GROUPS = [
    TICKER_ALIASES,
    NAME_ALIASES,
    CURRENT_VALUE_ALIASES,
    COST_BASIS_ALIASES + COST_PER_SHARE_ALIASES,
    GAIN_LOSS_ALIASES,
]

# Tickers that are really row labels, not securities
_SKIP_TICKER_WORDS = {
    "", "total", "subtotal", "pending", "n/a", "--", "na",
    "footnotes", "total portfolio", "account total", "brokeragelink",
}

# Tickers/symbols that represent cash or cash-equivalent positions
_CASH_TICKERS = {
    "cash", "fdrxx", "fdrxx**", "qderq", "qacds", "spaxx", "fzfxx", "vmfxx",
    "swvxx", "fdic", "core", "margin",
}

# CUSIP: exactly 9 alphanumeric characters
_CUSIP_RE = re.compile(r"^[A-Z0-9]{9}$")


@dataclass
class Holding:
    ticker: str
    name: str = ""
    current_value: float = 0.0
    cost_basis: float = 0.0
    gain_loss: float = 0.0
    # Track whether gain_loss was explicit or derived
    gain_loss_explicit: bool = False
    # Expense ratio in % (e.g. 0.015 for 0.015%), parsed from CSV if present
    expense_ratio: Optional[float] = None


def normalize(col: str) -> str:
    return col.strip().lower()


def match_column(headers: list[str], aliases: list[str]) -> Optional[str]:
    """Return the first header that matches any alias (exact, then substring)."""
    norm_headers = {normalize(h): h for h in headers}
    # Exact match first
    for alias in aliases:
        if alias in norm_headers:
            return norm_headers[alias]
    # Substring match
    for alias in aliases:
        for norm_h, orig_h in norm_headers.items():
            if alias in norm_h or norm_h in alias:
                return orig_h
    return None


def parse_number(value: str) -> Optional[float]:
    """Parse a monetary string like '$1,234.56' or '(500.00)' into float."""
    if not value or not value.strip():
        return None
    s = value.strip()
    # Negative represented as (123.45) or -$123.45
    negative = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    s = re.sub(r"[,$\s%]", "", s)
    try:
        result = float(s)
        return -result if negative else result
    except ValueError:
        return None


def _score_header_line(line: str) -> int:
    """Return a score for how many distinct alias groups this line matches.
    Higher = more likely to be the holdings table header."""
    lower = line.lower()
    score = 0
    for group in _ALL_ALIAS_GROUPS:
        if any(alias in lower for alias in group):
            score += 1
    return score


def _safe_get(row: dict, col: Optional[str]) -> str:
    """Return row[col] as a stripped string; handle None values DictReader emits for short rows."""
    if col is None:
        return ""
    val = row.get(col)
    return val.strip() if val else ""


_VALID_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-/]{0,7}$")

def _is_cusip(value: str) -> bool:
    return bool(_CUSIP_RE.match(value.upper()))

def _is_junk_ticker(ticker: str) -> bool:
    """True for rows that are not real securities."""
    t = ticker.strip()
    if not t:
        return True
    if t.lower() in _SKIP_TICKER_WORDS:
        return True
    tu = t.upper()
    # CUSIPs are valid identifiers even though they fail the ticker regex
    if _is_cusip(tu):
        return False
    # Valid ticker: 1–8 uppercase alphanumeric chars (allows BRK-B, BRK.B style)
    # Anything with spaces, too long, or not matching is a label/footer row
    if not _VALID_TICKER_RE.match(tu):
        return True
    return False


def _is_cash_ticker(ticker: str) -> bool:
    """True for tickers/symbols that represent cash or money-market sweeps."""
    return ticker.lower().strip().rstrip("*") in _CASH_TICKERS


def load_csv(path: Path) -> tuple[list[Holding], float]:
    """Parse a single CSV file. Returns (holdings, cash_total)."""
    holdings = []
    cash_total = 0.0

    with open(path, newline="", encoding="utf-8-sig") as f:
        lines = f.readlines()

    # Score every line and pick the best candidate for the holdings header.
    # Using the best-score line (vs first-match) prevents grabbing an account
    # summary header that appears before the real holdings table.
    best_score = 0
    header_line_idx = 0
    for i, line in enumerate(lines):
        score = _score_header_line(line)
        if score > best_score:
            best_score = score
            header_line_idx = i

    reader = csv.DictReader(lines[header_line_idx:])
    if not reader.fieldnames:
        print(f"Warning: no headers found in {path.name}", file=sys.stderr)
        return holdings, cash_total

    headers = list(reader.fieldnames)

    col_ticker = match_column(headers, TICKER_ALIASES)
    col_name = match_column(headers, NAME_ALIASES)
    col_value = match_column(headers, CURRENT_VALUE_ALIASES)
    col_cost = match_column(headers, COST_BASIS_ALIASES)
    col_cost_per_share = match_column(headers, COST_PER_SHARE_ALIASES)
    col_quantity = match_column(headers, QUANTITY_ALIASES)
    col_gl = match_column(headers, GAIN_LOSS_ALIASES)
    col_er = match_column(headers, EXPENSE_RATIO_ALIASES)

    if not col_ticker:
        print(f"Warning: could not find a ticker/symbol column in {path.name}. Skipping.", file=sys.stderr)
        print(f"  Available columns: {headers}", file=sys.stderr)
        return holdings, cash_total

    for row in reader:
        ticker_raw = _safe_get(row, col_ticker)

        # Intercept cash rows before the junk filter
        if _is_cash_ticker(ticker_raw):
            val = parse_number(_safe_get(row, col_value)) if col_value else None
            if val and val > 0:
                cash_total += val
            continue

        if _is_junk_ticker(ticker_raw):
            continue

        name = _safe_get(row, col_name)

        # When the symbol is a CUSIP, use the description as the display name
        # and keep the CUSIP as the unique key (no real ticker available).
        if _is_cusip(ticker_raw.upper()):
            ticker = ticker_raw.upper()
            if not name:
                name = ticker_raw  # last resort
        else:
            ticker = ticker_raw.upper()

        current_value = parse_number(_safe_get(row, col_value)) if col_value else None
        cost_basis = parse_number(_safe_get(row, col_cost)) if col_cost else None

        # Fall back to per-share cost * quantity when total cost basis is absent
        if cost_basis is None and col_cost_per_share and col_quantity:
            cost_per_share = parse_number(_safe_get(row, col_cost_per_share))
            quantity = parse_number(_safe_get(row, col_quantity))
            if cost_per_share is not None and quantity is not None:
                cost_basis = cost_per_share * quantity

        gain_loss_val = parse_number(_safe_get(row, col_gl)) if col_gl else None

        # Derive gain/loss if not explicit
        if gain_loss_val is None and current_value is not None and cost_basis is not None:
            gain_loss_val = current_value - cost_basis
            explicit = False
        else:
            explicit = gain_loss_val is not None

        # Expense ratio from CSV (stored as % — e.g. "0.015" or "0.015%")
        expense_ratio_val: Optional[float] = None
        if col_er:
            er_raw = _safe_get(row, col_er)
            if er_raw:
                er_parsed = parse_number(er_raw)
                if er_parsed is not None and 0 <= er_parsed <= 20:
                    expense_ratio_val = er_parsed  # already in %

        h = Holding(
            ticker=ticker,
            name=name,
            current_value=current_value or 0.0,
            cost_basis=cost_basis or 0.0,
            gain_loss=gain_loss_val or 0.0,
            gain_loss_explicit=explicit,
            expense_ratio=expense_ratio_val,
        )
        holdings.append(h)

    return holdings, cash_total


def consolidate(all_holdings: list[Holding]) -> list[Holding]:
    """Merge holdings with the same ticker across files."""
    merged: dict[str, Holding] = {}

    for h in all_holdings:
        if h.ticker not in merged:
            merged[h.ticker] = Holding(
                ticker=h.ticker,
                name=h.name,
                current_value=h.current_value,
                cost_basis=h.cost_basis,
                gain_loss=h.gain_loss,
                gain_loss_explicit=h.gain_loss_explicit,
            )
        else:
            m = merged[h.ticker]
            if not m.name and h.name:
                m.name = h.name
            if m.expense_ratio is None and h.expense_ratio is not None:
                m.expense_ratio = h.expense_ratio
            m.current_value += h.current_value
            m.cost_basis += h.cost_basis
            m.gain_loss += h.gain_loss

    # Recalculate gain/loss from totals for consistency
    for m in merged.values():
        if m.cost_basis != 0:
            m.gain_loss = m.current_value - m.cost_basis

    return sorted(merged.values(), key=lambda h: h.ticker)


def fmt_currency(val: float) -> str:
    return f"${val:,.2f}"


def fmt_gain_loss(val: float) -> str:
    sign = "+" if val > 0 else ""
    return f"{sign}${val:,.2f}"


def display_rich(holdings: list[Holding], totals: Holding) -> None:
    console = Console()
    table = Table(
        title="[bold]Consolidated Portfolio Holdings[/bold]",
        box=box.ROUNDED,
        show_footer=True,
        footer_style="bold",
    )

    table.add_column("Ticker", style="bold cyan", no_wrap=True, footer="TOTAL")
    table.add_column("Name", style="white", footer="")
    table.add_column("Current Value", justify="right", style="green",
                     footer=fmt_currency(totals.current_value))
    table.add_column("Cost Basis", justify="right", style="yellow",
                     footer=fmt_currency(totals.cost_basis))
    table.add_column("Gain / Loss", justify="right",
                     footer=_gl_markup(totals.gain_loss, plain=False))

    for h in holdings:
        table.add_row(
            h.ticker,
            h.name or "—",
            fmt_currency(h.current_value),
            fmt_currency(h.cost_basis),
            _gl_markup(h.gain_loss),
        )

    console.print()
    console.print(table)
    console.print()


def _gl_markup(val: float, plain: bool = False) -> str:
    text = fmt_gain_loss(val)
    if plain:
        return text
    color = "green" if val >= 0 else "red"
    return f"[{color}]{text}[/{color}]"


def display_plain(holdings: list[Holding], totals: Holding) -> None:
    headers = ["Ticker", "Name", "Current Value", "Cost Basis", "Gain/Loss"]
    col_widths = [10, 30, 16, 16, 16]

    sep = "-" * (sum(col_widths) + len(col_widths) * 3 + 1)
    row_fmt = "| {:<{w0}} | {:<{w1}} | {:>{w2}} | {:>{w3}} | {:>{w4}} |"

    print()
    print(" Consolidated Portfolio Holdings ")
    print(sep)
    print(row_fmt.format(*headers, w0=col_widths[0], w1=col_widths[1],
                          w2=col_widths[2], w3=col_widths[3], w4=col_widths[4]))
    print(sep)
    for h in holdings:
        print(row_fmt.format(
            h.ticker, h.name or "—",
            fmt_currency(h.current_value), fmt_currency(h.cost_basis),
            fmt_gain_loss(h.gain_loss),
            w0=col_widths[0], w1=col_widths[1],
            w2=col_widths[2], w3=col_widths[3], w4=col_widths[4],
        ))
    print(sep)
    print(row_fmt.format(
        "TOTAL", "",
        fmt_currency(totals.current_value), fmt_currency(totals.cost_basis),
        fmt_gain_loss(totals.gain_loss),
        w0=col_widths[0], w1=col_widths[1],
        w2=col_widths[2], w3=col_widths[3], w4=col_widths[4],
    ))
    print(sep)
    print()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Consolidate brokerage CSV statements into a unified portfolio view."
    )
    parser.add_argument(
        "files", nargs="+", metavar="CSV_FILE",
        help="One or more brokerage CSV files to process."
    )
    parser.add_argument(
        "--plain", action="store_true",
        help="Use plain text output instead of rich formatting."
    )
    args = parser.parse_args()

    all_holdings: list[Holding] = []
    total_cash = 0.0
    for fp in args.files:
        path = Path(fp)
        if not path.exists():
            print(f"Error: file not found: {fp}", file=sys.stderr)
            sys.exit(1)
        holdings, cash = load_csv(path)
        print(f"Loaded {len(holdings)} holding(s) from {path.name}" +
              (f" (cash: ${cash:,.2f})" if cash else ""))
        all_holdings.extend(holdings)
        total_cash += cash

    if not all_holdings:
        print("No holdings found in the provided files.")
        sys.exit(0)

    consolidated = consolidate(all_holdings)

    totals = Holding(ticker="")
    for h in consolidated:
        totals.current_value += h.current_value
        totals.cost_basis += h.cost_basis
        totals.gain_loss += h.gain_loss

    if HAS_RICH and not args.plain:
        display_rich(consolidated, totals)
    else:
        display_plain(consolidated, totals)


if __name__ == "__main__":
    main()
