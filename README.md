# Portfolio Tracker

A web application that consolidates brokerage account statements into a unified portfolio view.

## What It Does

- **Multi-account consolidation** — Upload CSV exports from multiple brokerages (Fidelity, Schwab, Robinhood, JP Morgan, and others); holdings with the same ticker are automatically merged across files
- **Flexible CSV parsing** — Handles real-world brokerage exports that include preamble rows, account summaries, footnotes, and non-standard column names; the parser scores each line to find the correct header row
- **Holdings table** — Displays Ticker, Name, Current Value, Cost Basis, Gain/Loss, Return %, Expense Ratio, Morningstar Rating, and Portfolio Weight for every position
- **Cash extraction** — Detects cash and money-market sweep rows (e.g. CASH, FDRXX, SPAXX, QDERQ) and aggregates them into a pinned Cash row at the bottom of the table
- **CUSIP support** — Recognizes 9-character CUSIP identifiers used by 401(k) and institutional accounts and displays them alongside their fund description
- **Per-file toggle** — Check or uncheck individual files to include or exclude them from the consolidated view without re-uploading
- **Performance data** — Fetches 1M, 3M, 6M, YTD, 1Y, 3Y, and 5Y returns for every ticker from Yahoo Finance and displays them in the table
- **Row highlighting** — Automatically highlights rows based on performance:
  - 🔴 **Red** — negative returns across 1M, 3M, 6M, YTD, and 1Y (sustained decline)
  - 🟠 **Orange** — negative returns across 1M, 3M, and 6M (short-term weakness)
  - 🟢 **Green** — beats the S&P 500 (SPY) on 1Y, 3Y, and 5Y (long-term outperformer)
- **S&P 500 benchmark** — Fetches SPY performance to use as the comparison benchmark for green highlighting; benchmark values are shown in the legend
- **Morningstar ratings** — Fetches star ratings (1–5) from Yahoo Finance for funds and ETFs
- **Expense ratios** — Fetches annual expense ratios from Yahoo Finance for ETFs and mutual funds
- **Sortable columns** — Click any column header to sort ascending or descending
- **Overlap detection** — When multiple files are loaded, shows which tickers appear in more than one account with a count and tooltip listing the account names
- **Portfolio summary** — Displays total portfolio value, total cost basis, total gain/loss, and overall return % in summary cards above the table
- **Persistent state** — Holdings data, performance data, and sort preferences are saved to browser local storage so a page refresh restores the previous session; only the Reset button clears the data
- **Sample data** — A "Load sample data" button loads built-in Fidelity, Schwab, and Robinhood CSV examples to demonstrate the app without uploading real files
- **CSV export** — Download the current portfolio table as a CSV file using the "Download CSV" button at the top-right of the table; the export reflects the active sort order and includes all columns (ticker, name, values, gain/loss, expense ratio, Morningstar rating, weight, and all performance periods)
- **Parse error feedback** — If a file cannot be read or contains no recognizable securities, it is flagged inline on its file pill with a ⚠️ icon and a plain-language error message; other valid files in the same upload are still processed and displayed normally
- **Dark mode** — Toggle between light and dark themes using the button in the top-right corner; preference is saved to browser local storage and persists across sessions
- **Reset** — Clears all loaded files and results in one click

---

## Screenshots

**Uploading files** — drag and drop or browse; each file shows a holding count once parsed.

![Upload area with sample files loaded](screenshots/screenshot-upload.png)

**Portfolio summary** — active files, overlap detection, summary cards, and the row-highlighting legend with live S&P 500 benchmark values.

![Summary bar and performance legend](screenshots/screenshot-summary.png)

**Holdings table** — sortable columns, colour-coded rows, performance columns, and the Download CSV button.

![Holdings table with performance data](screenshots/screenshot-table.png)

---

## Installation

### Prerequisites

- Python 3.10 or later
- `pip` (comes with Python)

### Steps

**1. Clone or download the project**

```bash
git clone <repository-url>
cd PortfolioTracker
```

Or download and unzip the project folder, then open a terminal in the `PortfolioTracker` directory.

**2. Create a virtual environment** *(recommended)*

```bash
python3 -m venv venv
source venv/bin/activate        # macOS / Linux
venv\Scripts\activate           # Windows
```

**3. Install dependencies**

```bash
pip install flask yfinance pandas
```

**4. Run the application**

```bash
python3 app.py
```

The server starts on port 5050. Open your browser and go to:

```
http://localhost:5050
```

**5. Use the app**

- Click **Load sample data** to explore the app immediately, or
- Drag and drop your own brokerage CSV files onto the upload area (or click **browse**)
- Click **Analyze Portfolio** to parse and display your holdings
- Performance data loads automatically after the table renders (this may take a few seconds while Yahoo Finance is queried)

---

## Supported Brokerages

The parser has been tested against exports from:

- Fidelity (brokerage, IRA, ESA, 401k / BrokerageLink)
- E*Trade
- JP Morgan

Other brokerages that export standard CSV files with columns for symbol, value, cost basis, and quantity should also work.

---

## Notes

- Performance and enrichment data are fetched from Yahoo Finance and cached in memory for the duration of the server session; restarting the server clears the cache
- Holdings data is cached in browser local storage; no portfolio data is sent to any external server beyond Yahoo Finance ticker lookups
- The app is intended for personal use on a local machine; it has no authentication and should not be exposed to the public internet
