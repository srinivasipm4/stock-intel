
import os
import json
import logging
import re
import math
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import gspread
import requests
from rss_cache import fetch_feed, canonicalize_url
from newsdata_latest import fetch_latest_business_news
import hashlib
import time
from google import genai
from google.oauth2.service_account import Credentials

# --------------------------------------------------
# Configuration
# --------------------------------------------------

SHEET_ID = os.getenv("GOOGLE_SHEET_ID", "1O6hiefoF3IlStKFJrC7RD827GsOC5asWbEht6Sw_SC8")

WATCHLIST_TAB = "Watchlist"
MAIN_WATCHLIST_TAB = "MainWatchlist"
VOLUME_TAB = "Volume_History"
ALERT_LOG_TAB = "Alert_Log"
DAILY_BATCH_LOG_TAB = "Daily_Batch_Log"
TELEGRAM_LOG_TAB = "Telegram_Log"

TELEGRAM_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
SERVICE_ACCOUNT_JSON = os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]

ALERT_API_SECRET = os.environ["ALERT_API_SECRET"]
ALERT_WEB_APP_URL = os.environ["ALERT_WEB_APP_URL"]

IST = ZoneInfo("Asia/Kolkata")
DAILY_BATCH_RUN = (
    os.getenv("DAILY_BATCH_RUN", "false").lower() == "true"
)

# MainWatchlist stock-specific AI analysis and resulting Telegram alerts must
# not begin before the Indian market session has fully closed.
MAINWATCHLIST_AI_START_HOUR = 17
MAINWATCHLIST_AI_START_MINUTE = 0


def seconds_until_mainwatchlist_ai_start(now=None):
    """Return seconds until 17:00 IST, treating naive datetimes as IST."""
    current = now if now is not None else datetime.now(IST)
    if current.tzinfo is None:
        current = current.replace(tzinfo=IST)
    else:
        current = current.astimezone(IST)

    start = current.replace(
        hour=MAINWATCHLIST_AI_START_HOUR,
        minute=MAINWATCHLIST_AI_START_MINUTE,
        second=0,
        microsecond=0,
    )
    return max(0.0, (start - current).total_seconds())


def wait_until_mainwatchlist_ai_start(now_provider=None, sleep_fn=None):
    """Wait until 17:00 IST, rechecking the clock after each sleep."""
    if now_provider is None:
        now_provider = lambda: datetime.now(IST)
    if sleep_fn is None:
        sleep_fn = time.sleep

    total_wait_seconds = 0.0
    while True:
        remaining = seconds_until_mainwatchlist_ai_start(now_provider())
        if remaining <= 0:
            break

        logging.info(
            "MainWatchlist AI processing is held until 17:00 IST; "
            "waiting %.1f more minutes.",
            remaining / 60.0,
        )
        sleep_fn(remaining)
        total_wait_seconds += remaining

    logging.info(
        "MainWatchlist 17:00 IST processing gate satisfied (waited %.1f seconds).",
        total_wait_seconds,
    )
    return total_wait_seconds

THRESHOLDS = [
    (-2.0, "-2%"),
    (-5.0, "-5%"),
    (-10.0, "-10%"),
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

# --------------------------------------------------
# Google Sheets connection
# --------------------------------------------------

def connect_to_spreadsheet():
    credentials_info = json.loads(SERVICE_ACCOUNT_JSON)

    credentials = Credentials.from_service_account_info(
        credentials_info,
        scopes=[
            "https://www.googleapis.com/auth/spreadsheets"
        ]
    )

    client = gspread.authorize(credentials)
    return client.open_by_key(SHEET_ID)


# --------------------------------------------------
# Best-effort Telegram output archive
# --------------------------------------------------

_TELEGRAM_LOG_WORKSHEET = None
_TELEGRAM_LOG_HEADERS = [
    "timestamp_ist",
    "action",
    "message_id",
    "run_id",
    "run_mode",
    "message_text",
]


def log_telegram_message(action, message_id, message):
    """Archive a confirmed Telegram send/edit without blocking delivery."""
    global _TELEGRAM_LOG_WORKSHEET

    try:
        if _TELEGRAM_LOG_WORKSHEET is None:
            spreadsheet = connect_to_spreadsheet()
            try:
                worksheet = spreadsheet.worksheet(TELEGRAM_LOG_TAB)
            except gspread.exceptions.WorksheetNotFound:
                try:
                    worksheet = spreadsheet.add_worksheet(
                        title=TELEGRAM_LOG_TAB,
                        rows=1000,
                        cols=len(_TELEGRAM_LOG_HEADERS),
                    )
                except Exception:
                    # Another concurrent run may have created the tab first.
                    worksheet = spreadsheet.worksheet(TELEGRAM_LOG_TAB)

            headers = worksheet.row_values(1)
            if not headers:
                worksheet.append_row(
                    _TELEGRAM_LOG_HEADERS,
                    value_input_option="RAW",
                )
            elif headers[:len(_TELEGRAM_LOG_HEADERS)] != _TELEGRAM_LOG_HEADERS:
                raise RuntimeError(
                    "Telegram_Log has an unexpected header row. Expected: "
                    + ", ".join(_TELEGRAM_LOG_HEADERS)
                )

            _TELEGRAM_LOG_WORKSHEET = worksheet

        _TELEGRAM_LOG_WORKSHEET.append_row(
            [
                datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
                str(action),
                str(message_id or ""),
                os.getenv("GITHUB_RUN_ID", ""),
                "daily_mainwatchlist" if DAILY_BATCH_RUN else "watchlist",
                str(message or ""),
            ],
            value_input_option="RAW",
        )
    except Exception:
        # Logging is supplemental; a Sheets failure must never undo a Telegram send/edit.
        logging.exception(
            "Could not archive Telegram output. Telegram delivery is unaffected."
        )


def audit_mainwatchlist_rows(stocks):
    """Drop unusable/duplicate rows while logging every data-quality issue."""
    valid, seen_codes = [], set()
    blank_codes = duplicate_codes = invalid_weekly = 0
    for row_number, stock in enumerate(stocks or [], start=2):
        code = str(stock.get("CODE", "")).strip().upper()
        if not code:
            blank_codes += 1
            logging.warning("MainWatchlist data quality: row %s has a blank CODE; skipped.", row_number)
            continue
        if code in seen_codes:
            duplicate_codes += 1
            logging.warning("MainWatchlist data quality: duplicate CODE %s at row %s; duplicate row skipped.", code, row_number)
            continue
        seen_codes.add(code)
        if parse_percentage(stock.get("Weekly % Change")) is None:
            invalid_weekly += 1
            logging.warning("MainWatchlist data quality: %s has missing/invalid Weekly %% Change; retained as normal priority until corrected.", code)
        valid.append(stock)
    logging.info(
        "MainWatchlist data-quality audit: rows=%s valid_unique=%s blank_codes=%s duplicate_codes=%s invalid_weekly_change=%s",
        len(stocks or []), len(valid), blank_codes, duplicate_codes, invalid_weekly
    )
    return valid


def get_main_watchlist_stocks(spreadsheet):
    worksheet = spreadsheet.worksheet(MAIN_WATCHLIST_TAB)
    stocks = audit_mainwatchlist_rows(worksheet.get_all_records())

    if not stocks:
        raise RuntimeError(
            "MainWatchlist is empty or could not be read."
        )

    required_columns = [
        "Weekly % Change"
    ]

    available_columns = set(stocks[0].keys())

    missing_columns = [
        column
        for column in required_columns
        if column not in available_columns
    ]

    if missing_columns:
        raise RuntimeError(
            "MainWatchlist is missing required column(s): "
            + ", ".join(missing_columns)
        )

    logging.info(
        "Loaded %s stocks from MainWatchlist",
        len(stocks)
    )

    return stocks

def prioritise_main_watchlist_stocks(stocks):
    """Parse weekly change and retain the -20% priority classification."""
    priority_stocks = []
    remaining_stocks = []

    for stock in stocks:
        weekly_change = parse_percentage(stock.get("Weekly % Change"))
        if weekly_change is None:
            logging.warning(
                "Missing or invalid Weekly %% Change for %s",
                stock.get("STOCK", "Unknown stock")
            )
            weekly_change = 0.0

        stock["_weekly_change_parsed"] = weekly_change
        if weekly_change <= -20.0:
            priority_stocks.append(stock)
        else:
            remaining_stocks.append(stock)

    logging.info(
        "MainWatchlist classification: %s stocks at or below -20%%; %s normal stocks",
        len(priority_stocks), len(remaining_stocks)
    )
    return priority_stocks + remaining_stocks


# The normal rotation is sized dynamically so the full MainWatchlist
# universe is covered in one fourteen-calendar-day cycle.
MAINWATCHLIST_ROTATION_DAYS = 14
MAINWATCHLIST_NORMAL_BATCH_SIZE = 25  # Legacy default; daily run uses dynamic sizing.


def calculate_mainwatchlist_daily_batch_size(stock_count,
                                             rotation_days=MAINWATCHLIST_ROTATION_DAYS):
    """Return the normal daily quota needed to cover the universe in one rotation."""
    count = max(0, int(stock_count or 0))
    days = max(1, int(rotation_days or 1))
    if count == 0:
        return 0
    return max(1, (count + days - 1) // days)
MAINWATCHLIST_COMPLETED_STATUSES = {
    "ANALYSED", "UNCHANGED", "NO_RELEVANT_NEWS", "TELEGRAM_SENT"
}
MAINWATCHLIST_ERROR_RETRY_DAYS = 3


def select_mainwatchlist_batch(stocks, run_date, progress_records,
                               max_normal_stocks=MAINWATCHLIST_NORMAL_BATCH_SIZE):
    """
    Select fresh seven-day -20% crossings first, then up to 25 due stocks
    for the normal fourteen-day AI-analysis rotation. A stale breach is
    eligible for normal rotation. ERROR records retry after three days.
    """
    run_day = datetime.strptime(str(run_date)[:10], "%Y-%m-%d").date()
    latest_by_code = {}

    for row in progress_records:
        code = str(row.get("stockCode", "")).strip()
        record_date = _normalise_daily_log_date(row.get("runDate"))
        if not code or not record_date:
            continue

        prior = latest_by_code.get(code)
        if prior is None or record_date >= prior.get("runDate", ""):
            latest_by_code[code] = {
                "runDate": record_date,
                "status": str(row.get("status", "")).strip().upper()
            }

    # Only a fresh seven-day crossing receives priority. Stale breaches
    # remain eligible for the ordinary fortnightly rotation.
    priority = [
        stock for stock in stocks
        if stock.get("_fresh_weekly_crossing", False)
    ]

    normal_due = []
    for original_index, stock in enumerate(stocks):
        if stock.get("_fresh_weekly_crossing", False):
            continue

        code = str(stock.get("CODE", "")).strip()
        prior = latest_by_code.get(code)

        if prior is None:
            normal_due.append((1, None, original_index, stock))
            continue

        try:
            last_attempt = datetime.strptime(
                prior["runDate"], "%Y-%m-%d"
            ).date()
        except (KeyError, TypeError, ValueError):
            normal_due.append((0, None, original_index, stock))
            continue

        age_days = (run_day - last_attempt).days
        # A same-day record is never selected twice, including ERROR records.
        if age_days <= 0:
            continue

        status = prior["status"]
        # Telegram delivery uncertainty requires manual reconciliation; do not
        # let the ordinary rotation overwrite this safety state.
        if status == "ALERT_PENDING":
            continue

        if status in MAINWATCHLIST_COMPLETED_STATUSES:
            if age_days >= MAINWATCHLIST_ROTATION_DAYS:
                normal_due.append((2, last_attempt, original_index, stock))
        elif status == "ERROR":
            if age_days >= MAINWATCHLIST_ERROR_RETRY_DAYS:
                normal_due.append((0, last_attempt, original_index, stock))
        else:
            normal_due.append((2, last_attempt, original_index, stock))

    # Retry errors promptly, then cover never-analysed stocks, then
    # revisit completed stocks whose fortnightly interval has elapsed.
    normal_due.sort(
        key=lambda item: (
            item[0],
            item[1] or run_day,
            item[2]
        )
    )
    selected_normal = [
        item[3] for item in normal_due[:max_normal_stocks]
    ]

    logging.info(
        "MainWatchlist fortnightly rotation: priority=%s, normal due=%s, "
        "normal selected=%s, rotation=%s calendar days, error retry=%s days",
        len(priority), len(normal_due), len(selected_normal),
        MAINWATCHLIST_ROTATION_DAYS, MAINWATCHLIST_ERROR_RETRY_DAYS
    )
    return priority + selected_normal

# --------------------------------------------------
# Read percentage change
# --------------------------------------------------

def parse_percentage(value):
    if value is None or str(value).strip() == "":
        return None

    text = str(value).strip()
    text = text.replace("−", "-").replace(",", "")

    has_percent_sign = "%" in text
    text = text.replace("%", "").strip()

    try:
        number = float(text)
    except ValueError:
        return None

    # Handle an unformatted decimal percentage such as -0.024.
    if not has_percent_sign and -1 < number < 1:
        number *= 100

    return number



def _normalise_market_field_name(value):
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _get_market_field(stock, candidate_names):
    """Look up a market-data field using case/punctuation-insensitive aliases."""
    if not isinstance(stock, dict):
        return None
    for candidate in candidate_names:
        wanted = _normalise_market_field_name(candidate)
        for key, value in stock.items():
            if (
                _normalise_market_field_name(key) == wanted
                and value is not None
                and str(value).strip()
            ):
                return value
    return None


def _normalise_stock_code(value):
    """Normalise NSE/BSE prefixes and common suffixes for sheet joins."""
    code = str(value or "").strip().upper()
    code = re.sub(r"^(NSE|BSE)\s*[:\-]\s*", "", code)
    code = re.sub(r"\.(NS|BO)$", "", code)
    return re.sub(r"[^A-Z0-9]", "", code)


def load_mainwatchlist_lookup(spreadsheet):
    """Read MainWatchlist once and index its market fields by normalised stock code."""
    records = spreadsheet.worksheet(MAIN_WATCHLIST_TAB).get_all_records()
    lookup = {}
    for row_number, record in enumerate(records, start=2):
        code = _get_market_field(
            record,
            ("CODE", "Stock Code", "Stock_Code", "Symbol", "Ticker",
             "Stock Ticker", "NSE Symbol", "BSE Symbol", "NSE Code", "BSE Code"),
        )
        key = _normalise_stock_code(code)
        if not key:
            logging.warning("MainWatchlist row %s has no usable stock code; skipped.", row_number)
            continue
        if key in lookup:
            logging.warning("Duplicate MainWatchlist record for %s; latest row wins.", code)
        lookup[key] = dict(record)
    logging.info("Loaded %s stock records from MainWatchlist for market-data enrichment.", len(lookup))
    return lookup


def enrich_stocks_from_mainwatchlist(stocks, mainwatchlist_lookup):
    """Merge non-empty market fields from MainWatchlist into Watchlist records."""
    enriched = []
    matched = 0
    identity_fields = {
        "CODE", "Stock Code", "Stock_Code", "Symbol", "Ticker",
        "Stock", "STOCK", "Company", "COMPANY", "Aliases", "ALIASES"
    }
    for original in stocks or []:
        stock = dict(original)
        code = _get_market_field(stock, ("CODE", "Stock Code", "Stock_Code", "Symbol", "Ticker"))
        main_record = mainwatchlist_lookup.get(_normalise_stock_code(code), {})
        if main_record:
            matched += 1
            for key, value in main_record.items():
                if key in identity_fields:
                    continue
                if (
                    value is not None
                    and str(value).strip()
                    and _is_unavailable_market_value(stock.get(key))
                ):
                    stock[key] = value
        enriched.append(stock)
    logging.info(
        "MainWatchlist enrichment for Watchlist: matched=%s unmatched=%s",
        matched, max(0, len(enriched) - matched)
    )
    return enriched


def _is_unavailable_market_value(value):
    return str(value or "").strip().lower() in {
        "", "-", "--", "na", "n/a", "not available", "none", "null", "#n/a"
    }


def _market_number(value):
    if _is_unavailable_market_value(value):
        return None
    try:
        return float(
            str(value).replace(",", "").replace("₹", "").replace("INR", "").strip()
        )
    except (TypeError, ValueError):
        return None


def _format_percentage_metric(value):
    if _is_unavailable_market_value(value):
        return "Not available"
    raw = str(value).strip()
    if "%" in raw:
        try:
            return f"{float(raw.replace('%', '').replace(',', '').strip()):.2f}%"
        except ValueError:
            return raw
    number = _market_number(raw)
    if number is None:
        return raw
    if -1 < number < 1:
        number *= 100
    return f"{number:.2f}%"


def _format_market_price(value):
    if _is_unavailable_market_value(value):
        return "Not available"
    raw = str(value).strip()
    if "₹" in raw:
        return raw
    try:
        number = float(raw.replace(",", "").replace("INR", "").strip())
    except (TypeError, ValueError):
        return f"₹{raw}"
    return f"₹{number:.2f}"


def _format_pe_ratio(value):
    if _is_unavailable_market_value(value):
        return "Not available"
    raw = str(value).strip()
    if raw.lower().endswith("x"):
        raw = raw[:-1].strip()
    try:
        number = float(raw.replace(",", "").strip())
    except (TypeError, ValueError):
        return raw
    return f"{number:,.2f}"


def format_market_snapshot(stock, day_change=None):
    """Format current price, daily move, P/E, 52-week range and SMA from sheet values."""
    current_price = _get_market_field(
        stock,
        (
            "Current Price", "Current Market Price", "Last Traded Price",
            "Last Price", "LTP", "CMP", "Price", "Close", "Closing Price"
        ),
    )
    if day_change is None:
        day_change = _get_market_field(
            stock, ("Day Change", "Day Change %", "Change", "Change %", "% Change")
        )
    pe_ratio = _get_market_field(
        stock,
        (
            "P/E Ratio", "PE Ratio", "P/E Ratio (TTM)", "PE Ratio (TTM)",
            "Trailing P/E", "P/E (TTM)", "PE (TTM)", "P/E", "PE"
        ),
    )
    week_low = _get_market_field(
        stock,
        (
            "52-Week Low", "52 Week Low", "52W Low", "52 Week Low Price",
            "52W Low Price", "Year Low", "52 Week Min"
        ),
    )
    week_high = _get_market_field(
        stock,
        (
            "52-Week High", "52 Week High", "52W High", "52 Week High Price",
            "52W High Price", "Year High", "52 Week Max"
        ),
    )
    sma_value = _get_market_field(
        stock,
        (
            "SMA", "SMA %", "SMA Deviation", "SMA Deviation %",
            "Price vs SMA", "SMA Distance %", "SMA Change %",
            "SMA 20D %", "SMA 20 Day %"
        ),
    )
    sma_label = "SMA"
    if _is_unavailable_market_value(sma_value):
        sma_price = _get_market_field(
            stock,
            (
                "20 Day SMA", "20-Day SMA", "SMA 20", "SMA20",
                "50 Day SMA", "50-Day SMA", "SMA 50", "SMA50",
                "200 Day SMA", "200-Day SMA", "SMA 200", "SMA200"
            ),
        )
        current_num = _market_number(current_price)
        sma_num = _market_number(sma_price)
        if current_num is not None and sma_num not in (None, 0):
            sma_value = (current_num - sma_num) / sma_num * 100
            sma_label = "SMA deviation"
        else:
            sma_value = None

    return (
        f"Current Price: {_format_market_price(current_price)}\n"
        f"Day Change: {_format_percentage_metric(day_change)}\n"
        f"P/E Ratio: {_format_pe_ratio(pe_ratio)}\n"
        f"52-Week Low/High: {_format_market_price(week_low)} - "
        f"{_format_market_price(week_high)}\n"
        f"{sma_label}: {_format_percentage_metric(sma_value)}"
    )


# --------------------------------------------------
# Read volume history and calculate indicators
# --------------------------------------------------

def get_latest_volume(volume_rows, stock):
    """Return the latest recorded volume for a stock from Volume_History."""
    records = []
    target = _normalise_stock_code(stock)
    for row in volume_rows or []:
        if len(row) < 3 or _normalise_stock_code(row[1]) != target:
            continue
        match = re.search(r"\d{4}-\d{2}-\d{2}", str(row[0]).strip())
        volume = _market_number(row[2])
        if match and volume is not None:
            records.append((match.group(0), volume))
    if not records:
        return None
    return sorted(records, key=lambda item: item[0])[-1][1]


def calculate_volume_metrics(volume_rows, stock):
    records = []

    for row in volume_rows:
        if len(row) < 3:
            continue

        date_text = str(row[0]).strip()
        stock_code = str(row[1]).strip()

        if _normalise_stock_code(stock_code) != _normalise_stock_code(stock):
            continue

        match = re.search(r"\d{4}-\d{2}-\d{2}", date_text)

        if not match:
            continue

        try:
            volume = float(str(row[2]).replace(",", ""))
        except (ValueError, TypeError):
            continue

        records.append((match.group(0), volume))

    # Keep one record per date, then sort chronologically.
    by_date = {date: volume for date, volume in records}
    records = sorted(by_date.items(), key=lambda item: item[0])

    if len(records) < 2:
        return None, None

    latest_volume = records[-1][1]
    previous_volume = records[-2][1]

    day_change = None
    if previous_volume > 0:
        day_change = (
            (latest_volume - previous_volume)
            / previous_volume
        ) * 100

    average_multiple = None

    # Compare the latest session with the previous 20 sessions.
    previous_20 = [volume for _, volume in records[-21:-1]]

    if len(previous_20) == 20:
        average_volume = sum(previous_20) / 20

        if average_volume > 0:
            average_multiple = latest_volume / average_volume

    return day_change, average_multiple


# --------------------------------------------------
# Google News RSS collection
# --------------------------------------------------

GOOGLE_NEWS_QUERY = (
    "Indian stock market OR NSE OR BSE OR Nifty OR Sensex when:7d"
)


GOVERNMENT_RSS_FEEDS = {
    "SEBI Press Releases, Circulars and Orders": "https://www.sebi.gov.in/sebirss.xml",
    "RBI Press Releases": "https://www.rbi.org.in/pressreleases_rss.xml",
    "RBI Notifications": "https://www.rbi.org.in/notifications_rss.xml",
    "RBI Speeches": "https://www.rbi.org.in/speeches_rss.xml",
    "RBI Tenders": "https://www.rbi.org.in/tenders_rss.xml",
    "RBI Publications": "https://www.rbi.org.in/Publication_rss.xml",
    "PIB English Press Releases": "https://pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3",
}

GOVERNMENT_SECTOR_KEYWORDS = {
    "Banking": ("bank", "banking", "scheduled commercial bank", "deposit", "crr", "slr"),
    "NBFC": ("nbfc", "non-banking financial company", "housing finance", "microfinance"),
    "Capital Markets": ("securities market", "mutual fund", "stock exchange", "broker", "ipo", "listed company"),
    "Insurance": ("insurance", "insurer", "insurance regulator"),
    "Power": ("power sector", "solar power", "electricity", "discom", "transmission line", "power generation"),
    "Renewable Energy": ("renewable energy", "solar power", "wind power", "green hydrogen"),
    "Oil & Gas": ("petroleum", "crude oil", "natural gas", "refinery", "lng terminal"),
    "Railways": ("railway", "rail corridor", "locomotive", "rail coach", "railway wagon"),
    "Defence": ("defence", "defense", "aerospace", "naval shipyard", "military aircraft"),
    "Telecom": ("telecom", "spectrum", "5g network", "mobile network"),
    "Automobiles": ("automobile", "automotive", "electric vehicle", "auto component"),
    "Pharmaceuticals": ("pharmaceutical", "pharma", "drug manufacturing", "active pharmaceutical ingredient"),
    "Metals": ("steel", "aluminium", "aluminum", "copper", "iron ore", "metal industry"),
    "Infrastructure": ("highway project", "road project", "bridge project", "port project", "airport project", "metro rail"),
    "Agriculture": ("agriculture", "crop production", "foodgrain", "farm sector"),
    "Fertilisers": ("fertilizer", "fertiliser", "urea", "phosphate"),
    "Information Technology": ("information technology", "it services", "software export", "data centre"),
    "Cement": ("cement", "clinker"),
    "Shipping": ("shipping", "shipbuilding", "port operations"),
    "Aviation": ("aviation", "airline", "aircraft operator", "airport operator"),
}

GOVERNMENT_MACRO_KEYWORDS = {
    "MONETARY_POLICY": ("repo rate", "monetary policy", "policy rate", "cash reserve ratio", "crr", "slr"),
    "INFLATION": ("inflation", "consumer price index", "wholesale price index", "cpi", "wpi"),
    "FISCAL_POLICY": ("union budget", "fiscal deficit", "government expenditure", "tax revenue"),
    "TRADE_POLICY": ("import duty", "export duty", "customs duty", "trade tariff", "free trade agreement"),
    "CURRENCY": ("rupee", "inr", "foreign exchange", "forex reserves", "currency"),
    "COMMODITIES": ("crude oil", "brent crude", "natural gas", "coal price", "commodity price"),
    "CAPITAL_FLOWS": ("foreign institutional investor", "foreign portfolio investor", "fii", "fpi", "dii"),
    "INFRASTRUCTURE_SPENDING": ("capital expenditure", "infrastructure spending", "public investment"),
    "EMPLOYMENT": ("employment", "unemployment", "labour force", "payroll"),
    "GDP_AND_OUTPUT": ("gross domestic product", "gdp", "index of industrial production", "iip"),
}


def _government_feed_text(node, names):
    for child in list(node):
        if _xml_local_name(child.tag) in names:
            value = " ".join(str(part).strip() for part in child.itertext() if str(part).strip())
            if value:
                return value.strip()
    return ""


def _extract_government_feed_items(root, source, base_url):
    """Parse RSS 2.0 or Atom government feeds without assuming a namespace."""
    from urllib.parse import urljoin

    items = []
    for node in root.iter():
        node_name = _xml_local_name(node.tag)
        if node_name not in {"item", "entry"}:
            continue
        title = _government_feed_text(node, {"title"})
        link = ""
        for child in list(node):
            if _xml_local_name(child.tag) == "link":
                link = str(child.attrib.get("href") or _xml_element_text(child)).strip()
                if link:
                    break
        published = _government_feed_text(
            node, {"pubdate", "published", "updated", "date", "issued"}
        )
        description = _government_feed_text(
            node, {"description", "summary", "content", "encoded"}
        )
        resolved_link = urljoin(base_url, link) if link else ""
        if not title or not resolved_link.startswith(("https://", "http://")):
            continue
        items.append({
            "title": title,
            "link": resolved_link,
            "published": published,
            "description": description,
            "source": source,
            "provider": "government_rss",
            "source_type": "official_government",
        })
    return items


def _classify_government_article(article):
    """Attach deterministic sector/macro hints; these are screening hints, not stock-impact conclusions."""
    text = re.sub(
        r"[^a-z0-9]+",
        " ",
        " ".join(str(article.get(key, "")) for key in ("title", "description", "source")).lower(),
    )
    source = str(article.get("source") or "")
    sector_tags = set()
    macro_tags = set()

    if source.startswith("RBI "):
        sector_tags.add("Banking")
    if source.startswith("SEBI "):
        sector_tags.add("Capital Markets")

    for sector, terms in GOVERNMENT_SECTOR_KEYWORDS.items():
        if any(re.search(r"\b" + re.escape(term) + r"\b", text) for term in terms):
            sector_tags.add(sector)

    for tag, terms in GOVERNMENT_MACRO_KEYWORDS.items():
        if any(re.search(r"\b" + re.escape(term) + r"\b", text) for term in terms):
            macro_tags.add(tag)

    article["sector_hint_tags"] = sorted(sector_tags)
    article["macro_event_tags"] = sorted(macro_tags)
    article["screening_classification"] = "official_government_context"
    return article


def collect_government_rss():
    """Collect official SEBI, RBI and PIB feeds once per MainWatchlist batch."""
    all_items = []
    headers = {"User-Agent": "IndianStockIntelligence/1.0 (+RSS reader)"}
    for source, url in GOVERNMENT_RSS_FEEDS.items():
        try:
            response = fetch_feed(
                requests, source, url, headers=headers, timeout=25
            )
            response.raise_for_status()
            root = ET.fromstring(response.content)
            items = _extract_government_feed_items(root, source, url)
            for item in items:
                _classify_government_article(item)
            all_items.extend(items)
            logging.info(
                "Government RSS %s: parsed %d candidate items",
                source, len(items)
            )
        except Exception as exc:
            logging.warning("Government RSS %s unavailable or unparseable: %s", source, exc)
    return all_items


def collect_google_news_rss():
    feed_url = "https://news.google.com/rss/search"

    params = {
        "q": GOOGLE_NEWS_QUERY,
        "hl": "en-IN",
        "gl": "IN",
        "ceid": "IN:en"
    }

    headers = {
        "User-Agent": "Mozilla/5.0"
    }

    response = fetch_feed(
        requests, "Google News", feed_url,
        params=params, headers=headers, timeout=30
    )

    response.raise_for_status()

    root = ET.fromstring(response.content)
    news_items = []

    for item in root.findall(".//item"):
        source_element = item.find("source")

        news_items.append({
            "title": item.findtext("title", default="").strip(),
            "link": item.findtext("link", default="").strip(),
            "published": item.findtext("pubDate", default="").strip(),
            "source": (
                source_element.text.strip()
                if source_element is not None and source_element.text
                else "Google News"
            )
        })

    logging.info(
        "Google News RSS collected %s headlines",
        len(news_items)
    )

    return news_items


# --------------------------------------------------
# NSE RSS feed configuration
# --------------------------------------------------

NSE_RSS_FEEDS = {
    "NSE Corporate Announcements":
        "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml",

    "NSE Financial Results":
        "https://nsearchives.nseindia.com/content/RSS/Financial_Results.xml",

    "NSE Board Meetings":
        "https://nsearchives.nseindia.com/content/RSS/Board_Meetings.xml",

    "NSE Corporate Actions":
        "https://nsearchives.nseindia.com/content/RSS/Corporate_action.xml",

    "NSE Insider Trading":
        "https://nsearchives.nseindia.com/content/RSS/Insider_Trading.xml",

    "NSE Shareholding Patterns":
        "https://nsearchives.nseindia.com/content/RSS/Shareholding_Pattern.xml",

    "NSE Circulars":
        "https://nsearchives.nseindia.com/content/RSS/Circulars.xml",

    "NSE Annual Reports":
        "https://nsearchives.nseindia.com/content/RSS/Annual_Reports.xml"
}

# The alternate archive host has been observed to serve valid announcements
# XML when the primary nsearchives host returns a truncated response.
NSE_RSS_FALLBACKS = {
    "NSE Corporate Announcements":
        "https://archives.nseindia.com/content/RSS/Online_announcements.xml"
}


# --------------------------------------------------
# BSE RSS feed configuration
# --------------------------------------------------

BSE_RSS_FEEDS = {
    "BSE Corporate Announcements":
        "https://www.bseindia.com/data/xml/announcements.aspx",

    "BSE Financial Results":
        "https://www.bseindia.com/Data/XML/FinancialResultsFeed.aspx",

    "BSE Board Meetings":
        "https://beta.bseindia.com/Data/XML/BoardMeetingsFeed.xml",

    "BSE Corporate Actions":
        "https://www.bseindia.com/data/XML/CorpActionFeed.aspx",

    "BSE Insider Trading":
        "https://www.bseindia.com/Data/XML/InsiderTradingFeed.aspx",

    "BSE Shareholding Patterns":
        "https://www.bseindia.com/Data/XML/ShareholdingPattern_Feed.aspx",
    
    "BSE Notices":
        "https://www.bseindia.com/data/xml/notices.xml"
}


NEWS_PROVIDER_USAGE = {}
NEWS_PROVIDER_DISABLED = {}

def _news_usage_entry(provider_name):
    return NEWS_PROVIDER_USAGE.setdefault(provider_name, {
        "attempts": 0, "requests": 0, "successes": 0, "failures": 0,
        "rate_limited": 0, "skipped": 0
    })

def _news_provider_is_disabled(provider_name):
    if provider_name in NEWS_PROVIDER_DISABLED:
        _news_usage_entry(provider_name)["skipped"] += 1
        logging.info("Skipping %s: run-level news-provider circuit breaker is open (%s)", provider_name, NEWS_PROVIDER_DISABLED[provider_name])
        return True
    return False

def _record_news_provider_failure(provider_name, error):
    stats = _news_usage_entry(provider_name)
    stats["failures"] += 1
    status = _get_ai_error_status_code(error)
    error_text = (type(error).__name__ + " " + str(error)).lower()
    limited = status == 429 or any(term in error_text for term in ("rate limit", "too many requests", "quota exceeded", "daily limit"))
    if limited:
        stats["rate_limited"] += 1
    if limited or (status is not None and 400 <= status < 500):
        NEWS_PROVIDER_DISABLED[provider_name] = f"HTTP {status or 'unknown'}: {str(error)[:180]}"
        logging.warning("%s disabled for the remainder of this run: %s", provider_name, NEWS_PROVIDER_DISABLED[provider_name])

def _log_news_provider_usage_summary():
    if not NEWS_PROVIDER_USAGE:
        logging.info("News provider usage summary: no external news API requests were made.")
        return
    logging.info("News provider usage summary (this workflow run):")
    for provider_name in sorted(NEWS_PROVIDER_USAGE):
        stats = NEWS_PROVIDER_USAGE[provider_name]
        logging.info(
            "NEWS_USAGE provider=%s attempts=%s requests=%s successes=%s failures=%s rate_limited=%s skipped_after_breaker=%s",
            provider_name, stats["attempts"], stats.get("requests", 0), stats["successes"], stats["failures"], stats["rate_limited"], stats["skipped"]
        )


# Tavily free-tier budget: keep 50 of 1,000 credits unallocated.
# Advanced trigger searches cost 2 credits each. The 300/500/150 credit split
# supports 150 MainWatchlist, 250 Watchlist and 75 shared-reserve searches
# per month (475 total maximum when the reserve is fully used).
TAVILY_MONTHLY_PROJECT_CREDIT_LIMIT = 950
MAINWATCHLIST_TAVILY_MONTHLY_ALLOCATION = 300
WATCHLIST_TAVILY_MONTHLY_ALLOCATION = 500
TAVILY_MONTHLY_RESERVE = 150
TAVILY_ADVANCED_SEARCH_CREDITS = 2

# Daily burst guards are measured in credits, not requests. The 3:5 ratio
# allows up to 15 MainWatchlist and 25 Watchlist Advanced searches per day.
MAINWATCHLIST_TAVILY_DAILY_CREDIT_LIMIT = 30
WATCHLIST_TAVILY_DAILY_CREDIT_LIMIT = 50


def reserve_provider_credit(provider_name, purpose, credits=1):
    """Atomically reserve provider credits in Apps Script before an external call.

    Tavily trigger searches reserve two credits per Advanced Search. NewsData
    requests retain one request/one credit and are guarded by both a rolling
    24-hour budget and the free-tier 30-credit/15-minute rate window.
    """
    api_url = os.getenv("ALERT_WEB_APP_URL")
    api_secret = os.getenv("ALERT_API_SECRET")
    if not api_url or not api_secret:
        logging.warning(
            "%s search skipped: provider-credit reservation endpoint is not configured.",
            provider_name
        )
        return False

    try:
        response = requests.post(
            api_url,
            json={
                "secret": api_secret,
                "type": "provider_usage_reserve",
                "provider": provider_name,
                "purpose": purpose,
                "credits": credits,
            },
            timeout=20,
        )
        response.raise_for_status()
        result = response.json()
        if not result.get("success") or not result.get("allowed"):
            logging.info(
                "%s request skipped by shared credit/rate gate: purpose=%s "
                "credits=%s used=%s limit=%s rate_used=%s rate_limit=%s "
                "rate_window_minutes=%s rate_remaining=%s",
                provider_name, purpose, credits, result.get("used"),
                result.get("limit"), result.get("rateUsed"),
                result.get("rateLimit"), result.get("rateWindowMinutes"),
                result.get("rateRemaining")
            )
            return False
        logging.info(
            "%s credits reserved: purpose=%s reserved=%s used=%s "
            "quota_remaining=%s daily_remaining=%s rate_used=%s rate_limit=%s "
            "rate_window_minutes=%s rate_remaining=%s charged_bucket=%s",
            provider_name, purpose, credits, result.get("used"),
            result.get("remaining"), result.get("dailyRemaining"),
            result.get("rateUsed"), result.get("rateLimit"),
            result.get("rateWindowMinutes"), result.get("rateRemaining"),
            result.get("chargedBucket")
        )
        return True
    except Exception as error:
        logging.warning(
            "%s search skipped: could not reserve a free-tier credit safely: %s",
            provider_name, error
        )
        return False


def collect_marketaux_news(stocks):
    """Fetch one bounded, India-filtered Marketaux batch for MainWatchlist."""
    if _news_provider_is_disabled("Marketaux"):
        return []
    api_key = os.getenv("MARKETAUX_API_KEY")
    if not api_key:
        logging.info("Marketaux skipped: MARKETAUX_API_KEY is not configured.")
        return []

    # Marketaux filters on its indexed entity symbols. MainWatchlist codes are
    # commonly stored as NSE:TICKER; strip the exchange prefix and ignore
    # numeric BSE scrip codes, which are not entity ticker symbols.
    symbols = []
    seen_symbols = set()
    for stock in stocks or []:
        code = str(stock.get("CODE", "")).strip()
        ticker = code.rsplit(":", 1)[-1].strip().upper()
        if (
            ticker
            and not ticker.isdigit()
            and re.fullmatch(r"[A-Z0-9.&-]+", ticker)
            and ticker not in seen_symbols
        ):
            seen_symbols.add(ticker)
            symbols.append(ticker)

    if not symbols:
        logging.info(
            "Marketaux skipped: MainWatchlist contains no usable ticker symbols."
        )
        return []

    # The free plan returns at most 3 articles per request. Make exactly one
    # request per daily batch, covering the full MainWatchlist symbol set.
    published_after = (
        datetime.now(IST) - timedelta(hours=48)
    ).strftime("%Y-%m-%d")
    params = {
        "api_token": api_key,
        "symbols": ",".join(symbols),
        "countries": "IN",
        "filter_entities": "true",
        "language": "en",
        "published_after": published_after,
        "limit": 3
    }

    try:
        _news_usage_entry("Marketaux")["attempts"] += 1
        response = requests.get(
            "https://api.marketaux.com/v1/news/all",
            params=params,
            timeout=20
        )
        logging.info(
            "MARKETAUX_HTTP status=%s ticker_count=%s date_from=%s limit=%s "
            "request_id=%s retry_after=%s",
            response.status_code, len(symbols), published_after, params["limit"],
            response.headers.get("x-request-id") or response.headers.get("x-correlation-id") or "unavailable",
            response.headers.get("Retry-After") or "unavailable"
        )
        response.raise_for_status()
        _news_usage_entry("Marketaux")["successes"] += 1
        payload = response.json()
        meta = payload.get("meta") if isinstance(payload, dict) else {}
        meta = meta if isinstance(meta, dict) else {}
        logging.info(
            "MARKETAUX_RESPONSE meta_found=%s meta_returned=%s data_count=%s "
            "ticker_count=%s",
            meta.get("found", "unavailable"),
            meta.get("returned", "unavailable"),
            len(payload.get("data") or []) if isinstance(payload, dict) else 0,
            len(symbols)
        )
        all_news = []

        for article in payload.get("data", []):
            title = str(article.get("title") or "").strip()
            link = str(article.get("url") or "").strip()
            if not title or not link:
                continue

            raw_entities = article.get("entities") or []
            entities = []
            company_names = []
            security_codes = []
            for entity in raw_entities:
                if not isinstance(entity, dict):
                    continue
                name = str(entity.get("name") or "").strip()
                symbol = str(entity.get("symbol") or "").strip().upper()
                exchange = str(entity.get("exchange") or "").strip()
                if name:
                    company_names.append(name)
                if symbol:
                    security_codes.append(symbol)
                entities.append({
                    "name": name,
                    "symbol": symbol,
                    "exchange": exchange,
                    "country": str(entity.get("country") or "").strip(),
                    "type": str(entity.get("type") or "").strip(),
                    "sentiment_score": entity.get("sentiment_score")
                })

            raw_source = article.get("source")
            if isinstance(raw_source, dict):
                source_name = str(
                    raw_source.get("name") or raw_source.get("domain") or "Marketaux"
                ).strip()
            else:
                source_name = str(raw_source or "Marketaux").strip()

            all_news.append({
                "title": title,
                "link": link,
                "source": source_name or "Marketaux",
                "published": str(article.get("published_at") or "").strip(),
                "description": str(article.get("description") or "").strip(),
                "summary": str(article.get("snippet") or "").strip(),
                "entities": entities,
                "company_names": sorted(set(company_names)),
                "security_codes": sorted(set(security_codes)),
                "provider": "Marketaux",
                "provider_article_id": str(article.get("uuid") or "").strip()
            })

        logging.info(
            "Marketaux returned %s article(s) for %s MainWatchlist ticker(s) "
            "(free-tier request cap: 3 articles).",
            len(all_news), len(symbols)
        )
        return all_news

    except Exception as error:
        stats = _news_usage_entry("Marketaux")
        if stats["attempts"] > stats["successes"] + stats["failures"]:
            _record_news_provider_failure("Marketaux", error)
        logging.warning("Marketaux MainWatchlist collection failed: %s", error)
        return []

def collect_media_rss():
    """Collect public headlines from Business Standard and Mint RSS feeds."""
    all_news = []

    feeds = {
        "Business Standard Markets":
            "https://www.business-standard.com/rss/markets-106.rss",
        "Business Standard India":
            "https://www.business-standard.com/rss/india-news-216.rss",
        "Business Standard Companies":
            "https://www.business-standard.com/rss/companies-101.rss",
        "Mint Markets":
            "https://www.livemint.com/rss/markets",
        "Mint Companies":
            "https://www.livemint.com/rss/companies",
        "Mint Industry":
            "https://www.livemint.com/rss/industry"
    }

    for source, feed_url in feeds.items():
        try:
            response = fetch_feed(
                requests, source, feed_url,
                timeout=20, headers={"User-Agent": "Mozilla/5.0"}
            )
            response.raise_for_status()

            root = ET.fromstring(response.content)

            for item in root.findall(".//item"):
                title = item.findtext("title", "").strip()
                link = item.findtext("link", "").strip()
                published = item.findtext("pubDate", "").strip()

                if title and link:
                    all_news.append({
                        "title": title,
                        "link": link,
                        "source": source,
                        "published": published
                    })

        except Exception as e:
            logging.warning(
                f"Could not collect {source} RSS: {e}"
            )

    logging.info(
        f"Collected {len(all_news)} headlines from media RSS feeds."
    )
    return all_news


# --------------------------------------------------
# Common NSE and BSE RSS feed collector
# --------------------------------------------------

def _xml_local_name(tag):
    """Return an XML tag name without its namespace or punctuation."""
    return re.sub(r"[^a-z0-9]", "", str(tag).split("}")[-1].lower())


def _xml_element_text(element):
    """Read all text nested inside an XML element."""
    return " ".join(
        part.strip()
        for part in element.itertext()
        if part and part.strip()
    )


def _extract_exchange_feed_items(root, feed_name):
    """
    Normalize RSS, Atom and common NSE/BSE tabular XML records.
    Keep announcement metadata in description/entities so downstream
    matching and AI analysis can use company names, scrip codes and subjects.
    """
    entry_tags = {"item", "entry", "announcement", "record", "row"}
    title_tags = {"title", "headline", "subject", "newsheadline"}
    link_tags = {"link", "url", "newsurl", "nsurl", "attachment", "attachmenturl"}
    date_tags = {
        "pubdate", "published", "updated", "date", "newsdate",
        "newsdt", "announcementdate", "broadcastdate", "timestamp"
    }
    company_tags = {
        "company", "companyname", "securityname", "scripname",
        "issuername", "slongname", "companylongname", "scriplongname", "name"
    }
    code_tags = {
        "scripcode", "scripcd", "symbol", "ticker", "securitycode",
        "symbolname", "sc_code"
    }

    candidates = []
    for element in root.iter():
        if element is root:
            continue
        tag_name = _xml_local_name(element.tag)
        child_names = {
            _xml_local_name(child.tag)
            for child in list(element)
        }
        if (
            tag_name in entry_tags
            or (
                tag_name not in {
                    "rss", "channel", "feed", "image", "textinput", "source"
                }
                and child_names.intersection(title_tags)
            )
        ):
            candidates.append(element)

    # Prefer the outermost entry-like records; nested metadata nodes should
    # not become duplicate articles.
    selected = []
    selected_ids = set()
    for element in candidates:
        if any(parent is element for parent in selected):
            continue
        fields = {}
        for child in list(element):
            key = _xml_local_name(child.tag)
            value = _xml_element_text(child)
            if key and value:
                fields.setdefault(key, value)
        if not fields:
            continue
        if not any(key in fields for key in title_tags):
            continue
        selected.append(element)
        selected_ids.add(id(element))

    normalized = []
    for element in selected:
        fields = {}
        for child in list(element):
            key = _xml_local_name(child.tag)
            value = _xml_element_text(child)
            if key and value:
                fields.setdefault(key, value)

        title = next(
            (fields[key] for key in title_tags if fields.get(key)),
            ""
        ).strip()

        link = next(
            (fields[key] for key in link_tags if fields.get(key)),
            ""
        ).strip()

        # Atom commonly stores its URL in an href attribute.
        if not link:
            for child in list(element):
                if _xml_local_name(child.tag) == "link":
                    link = str(child.attrib.get("href", "")).strip()
                    if link:
                        break

        published = next(
            (fields[key] for key in date_tags if fields.get(key)),
            ""
        ).strip()

        company_names = [
            value for key, value in fields.items()
            if key in company_tags
        ]
        # NSE RSS commonly embeds the issuer name in the description rather
        # than a dedicated company-name XML element.
        if not company_names:
            description_text = fields.get("description", "")
            issuer_match = re.match(
                r"^\s*(.{2,120}?)\s+has informed the exchange\b",
                description_text,
                flags=re.IGNORECASE
            )
            if issuer_match:
                company_names = [issuer_match.group(1).strip(" -|")]
        security_codes = [
            value for key, value in fields.items()
            if key in code_tags
        ]

        # Several BSE RSS feeds encode the issuer and numeric scrip code
        # only in the headline, without separate XML fields.
        bse_title_match = re.match(
            r"^(.+?)\s*\((\d{5,6})\)(?:\s*[-–].*)?$",
            title
        )
        if bse_title_match:
            if not company_names:
                company_names = [bse_title_match.group(1).strip()]
            if not security_codes:
                security_codes = [bse_title_match.group(2)]

        # NSE Corporate Actions headlines often append a standardized
        # event label/date to the issuer name (for example, "Issuer Ltd -
        # Ex-Date: ..."). Extract only when that explicit delimiter exists.
        nse_action_title_match = re.match(
            r"^(.+?)\s+-\s+(?:ex[- ]?date|record date|book closure|"
            r"payment date|redemption date|maturity date)\b",
            title,
            flags=re.IGNORECASE
        )
        if not company_names and nse_action_title_match:
            company_names = [nse_action_title_match.group(1).strip()]

        # Some NSE RSS records use the issuer name as the title and a
        # generic disclosure subject as the description.
        if not company_names and re.search(
            r"\b(?:limited|ltd\.?|bank|industries|technologies|healthcare|"
            r"pharma|finance|capital|power|energy|motors|steel|cement|"
            r"chemicals|invit|reit|corporation|enterprises|services|"
            r"systems|infrastructure|textiles|foods|metals|realty|"
            r"properties|housing|hotels)\s*$",
            title,
            flags=re.IGNORECASE
        ):
            company_names = [title]

        # BSE RSS often places the issuer and scrip code together in the
        # headline, e.g. "Valplast Technologies Ltd (544565)".
        if not company_names and security_codes:
            title_company = title
            for security_code in security_codes:
                title_company = re.sub(
                    r"\s*\(" + re.escape(str(security_code)) + r"\)\s*$",
                    "",
                    title_company
                ).strip()
            if title_company and title_company != title:
                company_names = [title_company]

        metadata = [
            value for key, value in fields.items()
            if key not in title_tags and key not in link_tags
            and key not in date_tags
        ]

        normalized.append({
            "title": title,
            "link": link,
            "published": published,
            "source": feed_name,
            "description": " | ".join(metadata),
            "entities": company_names + security_codes,
            "company_names": company_names,
            "security_codes": security_codes
        })

    return normalized


def collect_exchange_rss():
    """Collect and normalize NSE/BSE RSS and XML disclosure feeds."""
    all_news = []

    feeds = {
        **NSE_RSS_FEEDS,
        **BSE_RSS_FEEDS
    }

    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; StockIntelligence/1.0)"
    }

    for feed_name, feed_url in feeds.items():
        candidate_urls = [feed_url]
        fallback_url = NSE_RSS_FALLBACKS.get(feed_name)
        if fallback_url and fallback_url != feed_url:
            candidate_urls.append(fallback_url)

        feed_succeeded = False
        for url_index, candidate_url in enumerate(candidate_urls):
            # One bounded retry per host. If the primary NSE announcements
            # host remains malformed, try the known-good archive host.
            for attempt in range(2):
                try:
                    response = fetch_feed(
                        requests, feed_name, candidate_url,
                        headers=headers, timeout=20
                    )
                    response.raise_for_status()

                    root = ET.fromstring(response.content)
                    feed_items = _extract_exchange_feed_items(root, feed_name)

                    # BSE Corporate Announcements has intermittently returned
                    # a valid channel-only RSS snapshot despite normally
                    # containing thousands of items. Retry that empty snapshot
                    # once; other legitimately empty feeds are left untouched.
                    if (
                        not feed_items
                        and feed_name == "BSE Corporate Announcements"
                        and attempt == 0
                    ):
                        logging.warning(
                            "%s returned valid XML with zero items; retrying once",
                            feed_name
                        )
                        time.sleep(1)
                        continue

                    all_news.extend(feed_items)
                    feed_succeeded = True

                    host_note = " (fallback host)" if url_index else ""
                    logging.info(
                        "%s%s: Retrieved %s normalized disclosure records",
                        feed_name,
                        host_note,
                        len(feed_items)
                    )
                    break

                except requests.HTTPError as error:
                    status = (
                        error.response.status_code
                        if error.response is not None else None
                    )
                    if attempt == 0 and status is not None and status >= 500:
                        logging.warning(
                            "%s returned HTTP %s; retrying once",
                            feed_name,
                            status
                        )
                        time.sleep(1)
                        continue
                    logging.warning(
                        "%s host %s failed: %s",
                        feed_name,
                        "primary" if url_index == 0 else "fallback",
                        error
                    )
                    break

                except (requests.RequestException, ET.ParseError) as error:
                    if attempt == 0:
                        logging.warning(
                            "%s feed attempt failed (%s); retrying once",
                            feed_name,
                            error
                        )
                        time.sleep(1)
                        continue
                    logging.warning(
                        "%s host %s failed after retry: %s",
                        feed_name,
                        "primary" if url_index == 0 else "fallback",
                        error
                    )
                    break

                except Exception as error:
                    logging.warning("%s feed failed: %s", feed_name, error)
                    break

            if feed_succeeded:
                break

    logging.info(
        "Total NSE and BSE disclosure records collected: %s",
        len(all_news)
    )

    return all_news



def is_excluded_from_news(stock_row):
    """Exclude indices and ETFs, but retain ordinary listed companies."""

    identity = " ".join([
        str(stock_row.get("STOCK", "")),
        str(stock_row.get("COMPANY", "")),
        str(stock_row.get("ALIASES", ""))
    ]).upper()

    stock_code = str(stock_row.get("CODE", "")).upper()

    exclusion_terms = [
        "ETF",
        "NIFTY",
        "SENSEX",
        "INDEX",
        "INDICES",
        "BEES"
    ]

    # Check company name, stock name and aliases.
    for term in exclusion_terms:
        if re.search(r"\b" + re.escape(term) + r"\b", identity):
            return True

    # Check index-specific codes, not ordinary NSE/BSE exchange prefixes.
    if "INDEX" in stock_code:
        return True

    return False

   
def _exchange_issuer_conflicts(stock_row, article):
    """Return True when matching exchange security metadata names another issuer."""
    company_metadata = article.get("company_names") or []
    if isinstance(company_metadata, str):
        company_metadata = [company_metadata]
    if not company_metadata:
        return False

    identity_names = [
        re.sub(r"[^a-z0-9]+", " ", str(value).lower()).strip()
        for value in (
            stock_row.get("STOCK", ""),
            stock_row.get("COMPANY", ""),
            *str(stock_row.get("ALIASES", "")).split(",")
        )
        if str(value or "").strip()
    ]
    generic = {
        "limited", "ltd", "industries", "industry", "company",
        "corporation", "corporate", "enterprises", "enterprise",
        "india", "indian", "group", "services", "service",
        "holdings", "holding", "private", "public"
    }
    identity_terms = {
        word
        for name in identity_names
        for word in name.split()
        if len(word) >= 5 and word not in generic
    }
    for value in company_metadata:
        metadata_name = re.sub(
            r"[^a-z0-9]+", " ", str(value).lower()
        ).strip()
        if metadata_name in identity_names:
            return False
        metadata_terms = {
            word for word in metadata_name.split()
            if len(word) >= 5 and word not in generic
        }
        if len(identity_terms.intersection(metadata_terms)) >= 2:
            return False
    return True


#Mathcing function


def match_news_to_stock(stock_row, news_items):
    """Match news using stock identity and sector/sub-sector."""

    def normalise(value):
        return re.sub(
            r"[^a-z0-9]+",
            " ",
            str(value or "").lower()
        ).strip()

    stock_name = normalise(stock_row.get("STOCK", ""))
    company_name = normalise(stock_row.get("COMPANY", ""))
    stock_code = normalise(stock_row.get("CODE", ""))

    aliases = [
        normalise(alias)
        for alias in str(stock_row.get("ALIASES", "")).split(",")
        if normalise(alias)
    ]

    identity_names = [
        name for name in [
            stock_name,
            company_name,
            *aliases
        ]
        if name
    ]

    # Match only the most specific recorded sub-sector to avoid
    # broad parent labels creating unrelated matches.
    sector_parts = [
        normalise(part)
        for part in re.split(r"[-,/|]", str(stock_row.get("Sector", "")))
        if normalise(part)
    ]
    sector_terms = (
        {sector_parts[-1]}
        if sector_parts and len(sector_parts[-1]) >= 4
        else set()
    )

    code_parts = stock_code.split()
    ticker = code_parts[-1] if code_parts else ""

    generic_words = {
        "limited", "ltd", "industries", "industry",
        "company", "corporation", "corporate",
        "enterprises", "enterprise", "india", "indian",
        "group", "services", "service", "holdings",
        "holding", "private", "public"
    }

    name_terms = {
        word
        for name in identity_names
        for word in name.split()
        if len(word) >= 5 and word not in generic_words
    }

    matched_articles = []

    for item in news_items:
        searchable = normalise(" ".join([
            str(item.get("title", "")),
            str(item.get("description", "")),
            str(item.get("summary", "")),
            str(item.get("content", "")),
            str(item.get("entities", "")),
            str(item.get("matched_entities", "")),
            str(item.get("company_names", "")),
            str(item.get("security_codes", ""))
        ]))

        score = 0

        # Shared 0-100 relevance scale: direct issuer > verified ticker >
        # multiple distinctive identity terms > specific sub-sector.
        if any(
            re.search(r"\b" + re.escape(name) + r"\b", searchable)
            for name in identity_names
        ):
            score = 100

        if (
            ticker
            and len(ticker) >= 3
            and re.search(r"\b" + re.escape(ticker) + r"\b", searchable)
            and not _exchange_issuer_conflicts(stock_row, item)
        ):
            score = max(score, 90)

        matched_terms = {
            term for term in name_terms
            if re.search(r"\b" + re.escape(term) + r"\b", searchable)
        }
        if len(matched_terms) >= 2:
            score = max(score, 70)

        if any(
            sector_term and re.search(
                r"\b" + re.escape(sector_term) + r"\b",
                searchable
            )
            for sector_term in sector_terms
        ):
            score = max(score, 45)

        if score > 0:
            matched_articles.append((score, item))

    matched_articles.sort(
        key=lambda entry: entry[0],
        reverse=True
    )

    return [
        (score, item) for score, item in matched_articles
    ]



MARKET_CONTEXT_PATTERN = re.compile(
    r"\b(?:nifty|sensex|rbi|sebi|rupee|indian rupee|"
    r"crude oil|oil prices|fii|dii|foreign institutional investors|"
    r"bond yields|india vix|india volatility index|inflation|"
    r"fed rate|federal reserve|global markets|indian markets|"
    r"indian economy|gdp growth|monetary policy)\b",
    re.IGNORECASE
)

def select_watchlist_context(stock_row, news_items, limit=8):
    """Select direct, sector and broad-market articles with explicit labels."""
    def normalise(value):
        return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()

    identity_names = [
        normalise(stock_row.get("STOCK", "")),
        normalise(stock_row.get("COMPANY", "")),
        *[normalise(x) for x in str(stock_row.get("ALIASES", "")).split(",")]
    ]
    identity_names = [name for name in identity_names if name]
    code_parts = normalise(stock_row.get("CODE", "")).split()
    ticker = code_parts[-1] if code_parts else ""

    sector = str(stock_row.get("Sector", "") or "")
    sector_parts = [
        normalise(part)
        for part in re.split(r"[-,/|]", sector)
        if normalise(part)
    ]
    # Use the most specific recorded sub-sector only. Broad parent labels
    # such as "Services" create too many unrelated matches.
    sector_terms = (
        {sector_parts[-1]}
        if sector_parts and len(sector_parts[-1]) >= 4
        else set()
    )

    direct, sector_matches, market_matches = [], [], []
    seen = set()
    for article in news_items:
        searchable = normalise(" ".join(str(article.get(key, "")) for key in (
            "title", "description", "summary", "content", "entities",
            "matched_entities", "company_names", "security_codes"
        )))
        url = str(article.get("link", "")).strip()
        key = url or str(article.get("title", ""))
        if not key or key in seen:
            continue

        # Company names and aliases are direct identity evidence. A ticker
        # alone is accepted only when exchange issuer metadata does not name
        # a different company; keep this rule consistent with daily matching.
        is_direct = any(
            re.search(r"\b" + re.escape(name) + r"\b", searchable)
            for name in identity_names
        )
        ticker_match = bool(
            ticker
            and len(ticker) >= 3
            and re.search(r"\b" + re.escape(ticker) + r"\b", searchable)
        )
        if ticker_match and not _exchange_issuer_conflicts(stock_row, article):
            is_direct = True
        elif ticker_match:
            logging.warning(
                "Rejected Watchlist context ticker match for %s: "
                "exchange issuer metadata conflicts with stock identity",
                stock_row.get("CODE", "")
            )

        if is_direct:
            tagged = {**article, "watchlist_relevance": "DIRECT_COMPANY",
                      "watchlist_relevance_score": 100,
                      "watchlist_relevance_reason": "Company name, alias or ticker appears in the article."}
            direct.append(tagged)
            seen.add(key)
            continue

        sector_hit = any(
            re.search(r"\b" + re.escape(term) + r"\b", searchable)
            for term in sector_terms
        )
        if sector_hit:
            tagged = {**article, "watchlist_relevance": "RELATED_SECTOR",
                      "watchlist_relevance_score": 45,
                      "watchlist_relevance_reason": "Article matches the stock's recorded sector; this is context, not company-specific evidence."}
            sector_matches.append(tagged)
            seen.add(key)
            continue

        if MARKET_CONTEXT_PATTERN.search(searchable):
            tagged = {**article, "watchlist_relevance": "MARKET_WIDE",
                      "watchlist_relevance_score": 25,
                      "watchlist_relevance_reason": "Article contains a recognised Indian or global market/macro indicator; relevance to this stock must be assessed, not assumed."}
            market_matches.append(tagged)
            seen.add(key)

    selected = direct[:limit]
    remaining = limit - len(selected)
    if remaining > 0:
        selected.extend(sector_matches[:min(3, remaining)])
    remaining = limit - len(selected)
    if remaining > 0:
        selected.extend(market_matches[:min(2, remaining)])

    logging.info(
        "Watchlist context selected for %s: direct=%s, sector=%s, market=%s",
        stock_row.get("CODE", ""), len(direct), len(sector_matches), len(market_matches)
    )
    return selected


def format_context_article(item):
    """Format one pre-screened article while preserving its relevance label."""
    relevance = (
        item.get("daily_relevance")
        or item.get("watchlist_relevance")
        or "UNCLASSIFIED"
    )
    reason = (
        item.get("daily_relevance_reason")
        or item.get("watchlist_relevance_reason")
        or "No additional relevance explanation supplied."
    )
    relevance_score = (
        item.get("daily_relevance_score")
        if item.get("daily_relevance_score") is not None
        else item.get("watchlist_relevance_score", "Not assigned")
    )
    return "\n".join([
        f"Relevance category: {str(relevance)[:40]}",
        f"Relevance score: {relevance_score}",
        f"Why included: {str(reason)[:240]}",
        f"Headline: {str(item.get('title', ''))[:500]}",
        f"Source: {str(item.get('source', ''))[:150]}",
        f"Date: {str(item.get('published', ''))[:80]}",
        f"Link: {str(item.get('link', ''))[:500]}"
    ])


def format_stock_context(
    sector="",
    volume_metrics=None,
    daily_change=None,
    weekly_change=None
):
    """Format sector, price and measured volume inputs for the AI prompt."""
    lines = [
        "Sector / industry: " + (str(sector or "").strip() or "Not available")
    ]
    if daily_change is not None:
        lines.append(f"Additional daily price change: {float(daily_change):+.2f}%")
    if weekly_change is not None:
        lines.append(f"Additional weekly price change: {float(weekly_change):+.2f}%")
    lines.append("Volume indicators (supporting context only):")
    lines.extend(format_volume_context(volume_metrics).splitlines())
    return "\n".join(lines)


def format_volume_context(volume_metrics=None):
    """Format volume indicators from either a mapping or calculator tuple."""
    if isinstance(volume_metrics, dict):
        metrics = volume_metrics
    elif isinstance(volume_metrics, (tuple, list)):
        values = list(volume_metrics) + [None, None]
        metrics = {"day_volume_change": values[0], "average_multiple": values[1]}
    else:
        metrics = {}
    day_change = metrics.get("day_volume_change")
    average_multiple = metrics.get("average_multiple")
    lines = []
    if day_change is None:
        lines.append("Volume change versus previous session: unavailable")
    else:
        lines.append(f"Volume change versus previous session: {float(day_change):+.1f}%")
    if average_multiple is None:
        lines.append("Volume versus previous 20-session average: unavailable")
    else:
        lines.append(f"Volume versus previous 20-session average: {float(average_multiple):.2f}x")
    lines.append("These are supporting indicators only; volume does not establish the reason for a price move.")
    return "\n".join(lines)

# --------------------------------------------------
# Tavily search for event-triggered stock news
# --------------------------------------------------

def search_tavily_stock_news(
    stock_name,
    stock_code,
    company_name,
    aliases="",
    purpose="watchlist_alert",
    time_range="week",
    movement_change=None,
    movement_window="day",
    return_answer=False,
):
    """Run one Advanced Tavily search and optionally return its generated answer.

    Every trigger search costs two credits. The default list return is retained
    for compatibility with any existing helper callers; trigger paths request
    the structured result containing both articles and Tavily's answer.
    """
    def finish(articles, answer="", credits=0):
        if return_answer:
            return {
                "articles": articles,
                "answer": answer,
                "credits": credits,
            }
        return articles

    if _news_provider_is_disabled("Tavily"):
        return finish([])
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key:
        logging.warning("Tavily API key is not configured.")
        return finish([])

    if not reserve_provider_credit(
        "Tavily", purpose, credits=TAVILY_ADVANCED_SEARCH_CREDITS
    ):
        _news_usage_entry("Tavily")["skipped"] += 1
        NEWS_PROVIDER_DISABLED["Tavily"] = (
            "Shared daily credit reservation denied or unavailable."
        )
        return finish([])

    identity = company_name or stock_name
    movement_text = (
        f"{movement_window} price change {float(movement_change):+.2f}%"
        if movement_change is not None
        else f"{movement_window} price decline"
    )
    query = (
        f'"{identity}" {stock_code} NSE BSE Indian shares stock '
        f"{movement_text}. What recent company-specific announcements, "
        "exchange disclosures, regulatory actions, sector developments or "
        "market events may explain this fall? Prioritise recent reliable "
        "sources and distinguish reported facts from possible explanations."
    )
    if aliases:
        query += f" Company aliases: {aliases}"

    try:
        _news_usage_entry("Tavily")["attempts"] += 1
        response = requests.post(
            "https://api.tavily.com/search",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json"
            },
            json={
                "query": query,
                "topic": "news",
                "search_depth": "advanced",
                "time_range": time_range,
                "filter_by_published_date": True,
                "max_results": 5,
                "include_answer": "basic",
                "include_raw_content": False,
                "auto_parameters": False,
                "include_usage": True,
            },
            timeout=30
        )

        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("Tavily returned an invalid response shape.")
        _news_usage_entry("Tavily")["successes"] += 1
        usage = payload.get("usage")
        actual_credits = usage.get("credits") if isinstance(usage, dict) else None
        logging.info(
            "TAVILY_USAGE purpose=%s search_depth=advanced reserved_credits=%s "
            "actual_credits=%s request_id=%s",
            purpose, TAVILY_ADVANCED_SEARCH_CREDITS, actual_credits,
            payload.get("request_id", "unavailable")
        )
        if actual_credits is not None:
            try:
                if int(actual_credits) > TAVILY_ADVANCED_SEARCH_CREDITS:
                    NEWS_PROVIDER_DISABLED["Tavily"] = (
                        "Unexpected Tavily usage above the two-credit reservation."
                    )
                    logging.error(
                        "Tavily reported %s credits for a two-credit Advanced Search; "
                        "disabling further Tavily calls for this run.",
                        actual_credits
                    )
            except (TypeError, ValueError):
                logging.warning("Tavily returned a non-numeric usage.credits value.")

        articles = []
        excluded_non_news = 0
        for result in payload.get("results", []):
            if not isinstance(result, dict):
                excluded_non_news += 1
                continue
            title = str(result.get("title", "")).strip()
            link = str(result.get("url", "")).strip()
            published = str(result.get("published_date") or "").strip()
            description = str(result.get("content") or "").strip()

            if not title or not link:
                excluded_non_news += 1
                continue

            searchable_result = f"{title} {description}".lower()
            is_profile_page = (
                "tavily.com/knowledge/" in link.lower()
                or bool(re.search(
                    r"\b(company profile|company overview|company information|"
                    r"company knowledge page|business profile|business directory)\b",
                    searchable_result
                ))
            )
            if is_profile_page or not published:
                excluded_non_news += 1
                continue

            source = str(result.get("source") or "").strip()
            if not source:
                source_match = re.match(r"https?://([^/]+)", link, re.IGNORECASE)
                source = (
                    source_match.group(1).removeprefix("www.")
                    if source_match else ""
                )

            articles.append({
                "title": title,
                "link": link,
                "published": published,
                "source": source,
                "description": description,
                "provider": "Tavily",
                "breaking_news": False,
            })

        logging.info(
            "Tavily returned %s usable news articles for %s (%s); "
            "excluded %s profile, undated or invalid results",
            len(articles), stock_name, stock_code, excluded_non_news
        )
        return finish(
            articles,
            str(payload.get("answer") or "").strip(),
            actual_credits or TAVILY_ADVANCED_SEARCH_CREDITS
        )

    except Exception as error:
        stats = _news_usage_entry("Tavily")
        if stats["attempts"] > stats["successes"] + stats["failures"]:
            _record_news_provider_failure("Tavily", error)
        logging.warning(
            "Tavily search failed for %s (%s): %s",
            stock_name, stock_code, error
        )
        return finish([])


def format_tavily_trigger_summary(search_result, max_chars=180):
    """Extract a brief catalyst explanation without source/provider attribution."""
    result = search_result if isinstance(search_result, dict) else {}
    answer = re.sub(r"\s+", " ", str(result.get("answer") or "")).strip()
    if not answer:
        answer = "No specific recent catalyst was identified in the available information."
    answer = re.sub(
        r"(?i)\b(?:Tavily|Gemini|Groq|OpenRouter|NVIDIA NIM|Nemotron|Cloudflare Workers AI)\b",
        "available research",
        answer,
    )

    limit = max(40, int(max_chars))
    if len(answer) > limit:
        clipped = answer[:limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:")
        answer = (clipped or answer[:limit - 1]) + "…"
    return answer


def format_trigger_explanation(tavily_summary, ai_analysis, max_ai_chars=850):
    """Render catalyst, valuation/technical assessment and alert action without provider names."""
    assessment = re.sub(r"\r\n?", "\n", str(ai_analysis or "")).strip()
    assessment = re.sub(
        r"(?i)\b(?:Tavily|Gemini|Groq|OpenRouter|NVIDIA NIM|Nemotron|Cloudflare Workers AI)\b",
        "available research",
        assessment,
    )
    assessment = re.sub(
        r"(?im)^\s*(?:AI NEWS ANALYSIS|TAVILY EXPLANATION)\s*:?\s*",
        "",
        assessment,
    ).strip()

    def extract_section(text, heading, next_headings):
        stop = "|".join(re.escape(item) for item in next_headings)
        pattern = (
            r"(?ims)^\s*" + re.escape(heading) + r"\s*:\s*(.*?)"
            + (r"(?=^\s*(?:" + stop + r")\s*:|\Z)" if stop else r"\Z")
        )
        match = re.search(pattern, text)
        return re.sub(r"\s+", " ", match.group(1)).strip() if match else ""

    ai_catalyst = extract_section(
        assessment,
        "Drop Catalyst / News",
        ("Valuation & Technical Context", "Actionable Advice"),
    )
    valuation = extract_section(
        assessment,
        "Valuation & Technical Context",
        ("Actionable Advice",),
    )
    if not valuation:
        # Backward-compatible handling for progress records saved by an older run.
        legacy = re.sub(r"(?im)^\s*(?:NEWS SCAN|RELEVANT DEVELOPMENTS|POSSIBLE IMPACT|ASSESSMENT)\s*:?\s*", "", assessment)
        legacy = re.sub(r"\s+", " ", legacy).strip()
        valuation = (
            legacy[:max_ai_chars].rstrip()
            if legacy else
            "P/E, 52-week range, SMA and volume metrics are shown above; "
            "interpret them alongside sector and earnings context."
        )

    catalyst = re.sub(r"\s+", " ", str(tavily_summary or "")).strip()
    if not catalyst:
        catalyst = ai_catalyst
    elif ai_catalyst and ai_catalyst.lower() not in catalyst.lower():
        catalyst = f"{catalyst} {ai_catalyst}"

    if not catalyst:
        catalyst = "No specific recent catalyst was identified; the reason for the decline remains unverified."
    if len(catalyst) > 360:
        catalyst = catalyst[:357].rsplit(" ", 1)[0].rstrip() + "..."

    valuation = re.sub(r"\s+", " ", valuation).strip()
    if len(valuation) > max_ai_chars:
        valuation = valuation[:max_ai_chars - 3].rsplit(" ", 1)[0].rstrip() + "..."

    return (
        f"Drop Catalyst / News: {catalyst}\n"
        f"Valuation & Technical Context: {valuation}\n"
        "Actionable Advice: Alert — monitor further disclosures and price/volume "
        "confirmation; this is not a buy or sell recommendation."
    )


AI_RETRYABLE_STATUS_CODES = {408, 425, 500, 502, 503, 504}
AI_MAX_RETRY_ATTEMPTS = 2
AI_MAX_RETRY_DELAY_SECONDS = 3

# Run-level counters: actual outbound model requests, not estimates or tokens.
AI_PROVIDER_USAGE = {}
# Provider circuit breakers are scoped to one workflow process/run.
AI_PROVIDER_DISABLED = {}


def _ai_provider_usage_entry(provider_name):
    return AI_PROVIDER_USAGE.setdefault(provider_name, {
        "attempts": 0,
        "successes": 0,
        "failures": 0,
        "rate_limited": 0,
        "skipped": 0
    })


def _record_ai_provider_attempt(provider_name):
    _ai_provider_usage_entry(provider_name)["attempts"] += 1


def _record_ai_provider_success(provider_name):
    _ai_provider_usage_entry(provider_name)["successes"] += 1


def _log_ai_provider_usage_summary():
    if not AI_PROVIDER_USAGE:
        logging.info("AI provider usage summary: no model requests were made.")
        return

    logging.info("AI provider usage summary (this workflow run):")
    for provider_name in sorted(AI_PROVIDER_USAGE):
        stats = AI_PROVIDER_USAGE[provider_name]
        logging.info(
            "AI_USAGE provider=%s attempts=%s successes=%s failures=%s "
            "rate_limited=%s skipped_after_breaker=%s",
            provider_name,
            stats["attempts"],
            stats["successes"],
            stats["failures"],
            stats["rate_limited"],
            stats["skipped"]
        )


def _disable_ai_provider(provider_name, reason):
    if provider_name not in AI_PROVIDER_DISABLED:
        AI_PROVIDER_DISABLED[provider_name] = str(reason)[:240]
        logging.error(
            "%s disabled for the remainder of this workflow run: %s",
            provider_name, AI_PROVIDER_DISABLED[provider_name]
        )


def _ai_provider_is_disabled(provider_name):
    reason = AI_PROVIDER_DISABLED.get(provider_name)
    if reason:
        _ai_provider_usage_entry(provider_name)["skipped"] += 1
        logging.info(
            "Skipping %s because its run-level circuit breaker is open: %s",
            provider_name, reason
        )
        return True
    return False


def _safe_gemini_error_details(error):
    """Extract structured API error/quota metadata without logging credentials."""
    details = {}
    for attribute in ("code", "status", "message", "details", "errors",
                      "response_json", "body"):
        value = getattr(error, attribute, None)
        if value is not None and not callable(value):
            details[attribute] = value

    response = getattr(error, "response", None)
    if response is not None:
        for attribute in ("status_code",):
            value = getattr(response, attribute, None)
            if value is not None:
                details[attribute] = value
        headers = getattr(response, "headers", None) or {}
        safe_headers = {
            key: headers[key] for key in headers
            if str(key).lower() in (
                "retry-after", "x-request-id", "x-goog-request-id"
            )
        }
        if safe_headers:
            details["response_headers"] = safe_headers
        body = getattr(response, "text", None)
        if body:
            try:
                details["response_body"] = json.loads(body)
            except (TypeError, ValueError):
                details["response_body"] = str(body)[:6000]

    # Remove any configured API key and common bearer/API-key patterns.
    safe_text = json.dumps(details, ensure_ascii=False, default=str)
    for secret_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        secret = os.getenv(secret_name, "")
        if secret:
            safe_text = safe_text.replace(secret, "[REDACTED]")
    safe_text = re.sub(
        r"(?i)(AIza[0-9A-Za-z_-]{20,}|Bearer\s+[A-Za-z0-9._~-]+)",
        "[REDACTED]",
        safe_text
    )
    return safe_text[:6000]


def _record_ai_provider_failure(provider_name, error):
    stats = _ai_provider_usage_entry(provider_name)
    stats["failures"] += 1
    status_code = _get_ai_error_status_code(error)
    error_text = (type(error).__name__ + " " + str(error)).lower()
    rate_limited = (
        status_code == 429
        or any(term in error_text for term in (
            "resource_exhausted", "too many requests", "rate limit",
            "quota exceeded", "daily limit", "requests per day",
            "billing limit"
        ))
    )
    if rate_limited:
        stats["rate_limited"] += 1

    if provider_name == "Gemini":
        logging.error(
            "GEMINI_API_ERROR status=%s exception_type=%s structured_details=%s",
            status_code or "unknown", type(error).__name__,
            _safe_gemini_error_details(error)
        )

    if (
        rate_limited
        or (status_code is not None and 400 <= status_code < 500)
    ):
        _disable_ai_provider(
            provider_name,
            f"provider failure (HTTP {status_code or 'unknown'}): {error}"
        )


def _get_ai_error_status_code(error):
    response = getattr(error, "response", None)

    for candidate in (
        getattr(response, "status_code", None),
        getattr(error, "status_code", None),
        getattr(error, "code", None),
        getattr(error, "status", None)
    ):
        try:
            if candidate is not None:
                return int(candidate)
        except (TypeError, ValueError):
            continue

    return None


def _get_ai_retry_after_seconds(error):
    response = getattr(error, "response", None)
    headers = (
        getattr(response, "headers", None)
        or getattr(error, "headers", None)
    )

    if not headers:
        return None

    retry_after = headers.get("Retry-After")
    if not retry_after:
        return None

    try:
        return max(0.0, float(retry_after))
    except (TypeError, ValueError):
        try:
            retry_at = parsedate_to_datetime(str(retry_after))
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=IST)
            return max(
                0.0,
                (
                    retry_at
                    - datetime.now(retry_at.tzinfo)
                ).total_seconds()
            )
        except (TypeError, ValueError, OverflowError):
            return None


GEMINI_QUOTA_EXHAUSTED = False


def _call_ai_with_retries(provider_name, request_function):
    """Use a run-level circuit breaker for quota/rate-limit/configuration errors."""
    if _ai_provider_is_disabled(provider_name):
        raise RuntimeError(
            f"{provider_name} is disabled for this workflow run."
        )

    for attempt in range(1, AI_MAX_RETRY_ATTEMPTS + 1):
        _record_ai_provider_attempt(provider_name)
        try:
            result = request_function()
            _record_ai_provider_success(provider_name)
            return result
        except Exception as error:
            _record_ai_provider_failure(provider_name, error)
            status_code = _get_ai_error_status_code(error)
            error_text = (type(error).__name__ + " " + str(error)).lower()

            rate_limited = (
                status_code == 429
                or any(term in error_text for term in (
                    "resource_exhausted", "too many requests",
                    "rate limit", "quota exceeded", "daily limit",
                    "requests per day", "billing limit"
                ))
            )
            if rate_limited:
                retry_after = _get_ai_retry_after_seconds(error)
                _disable_ai_provider(
                    provider_name,
                    f"rate/quota limit (HTTP {status_code or 'unknown'}"
                    + (f", Retry-After {retry_after:.0f}s" if retry_after is not None else "")
                    + "); no further calls this run"
                )
                raise

            # A permanent client/configuration error should not be repeated
            # for every stock. This also catches stale model IDs (e.g. HTTP 410).
            if status_code is not None and 400 <= status_code < 500:
                _disable_ai_provider(
                    provider_name,
                    f"non-retryable HTTP {status_code}: {error}"
                )
                raise

            retryable = (
                status_code in AI_RETRYABLE_STATUS_CODES
                or isinstance(
                    error,
                    (requests.exceptions.Timeout,
                     requests.exceptions.ConnectionError)
                )
                or any(term in error_text for term in (
                    "temporarily unavailable", "service unavailable",
                    "deadline exceeded"
                ))
            )
            if not retryable or attempt >= AI_MAX_RETRY_ATTEMPTS:
                raise

            delay = min(float(2 ** (attempt - 1)), AI_MAX_RETRY_DELAY_SECONDS)
            logging.warning(
                "%s temporary error (status=%s). Retry %s/%s in %.1f seconds.",
                provider_name, status_code or "unavailable",
                attempt + 1, AI_MAX_RETRY_ATTEMPTS, delay
            )
            time.sleep(delay)


def _call_openai_compatible_provider(
    provider_name,
    url,
    api_key,
    model,
    prompt,
    temperature=0.2,
    max_tokens=700,
    extra_payload=None
):
    """Call an OpenAI-compatible chat completion API."""

    def make_request():
        request_payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
            "max_tokens": max_tokens
        }
        if extra_payload:
            request_payload.update(extra_payload)

        response = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json"
            },
            json=request_payload,
            timeout=60
        )
        response.raise_for_status()

        payload = response.json()
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise RuntimeError(
                f"{provider_name} returned no completion choices "
                f"(response keys: {sorted(payload.keys())})."
            )

        choice = choices[0] if isinstance(choices[0], dict) else {}
        message = choice.get("message") or {}
        if not isinstance(message, dict):
            message = {}
        result = message.get("content", "")

        if isinstance(result, list):
            text_parts = []
            for item in result:
                if isinstance(item, dict):
                    part = item.get("text", "")
                    if part:
                        text_parts.append(str(part))
                elif item:
                    text_parts.append(str(item))
            result = "".join(text_parts)

        result = str(result or "").strip()
        if not result:
            finish_reason = str(choice.get("finish_reason") or "not provided")
            reasoning_content = message.get("reasoning_content")
            reasoning_chars = (
                len(reasoning_content.strip())
                if isinstance(reasoning_content, str) else 0
            )
            usage = payload.get("usage") or {}
            completion_tokens = usage.get("completion_tokens", "not provided")
            raise RuntimeError(
                f"{provider_name} returned empty message.content "
                f"(finish_reason={finish_reason}, "
                f"reasoning_content_chars={reasoning_chars}, "
                f"completion_tokens={completion_tokens}). "
                "Reasoning text is diagnostic metadata, not a substitute "
                "for the model's final answer."
            )

        return result

    return _call_ai_with_retries(provider_name, make_request)


def _try_nvidia_nim_fallback(prompt, result_parser=None, temperature=0.2, max_tokens=700):
    """Try the evaluated Nemotron Super VL model, then Lightning."""
    api_key = os.getenv("NVIDIA_NIM_API_KEY", "").strip()
    if not api_key:
        logging.info("NVIDIA NIM API key is not configured; both Nemotron models skipped")
        return None

    # Nemotron 3.5 spends completion tokens on internal reasoning by default.
    # Give both models enough room for a final answer and constrain reasoning
    # using the model-specific NVIDIA API controls.
    models = [
        (
            "NVIDIA NIM Super VL",
            "nvidia/nemotron-3.5-super-vl-120b-a12b",
            {"reasoning_effort": "low"}
        ),
        (
            "NVIDIA NIM Lightning",
            "nvidia/nemotron-3.5-lightning-30b-a3b",
            {"reasoning_budget": 1024}
        )
    ]
    endpoint = "https://integrate.api.nvidia.com/v1/chat/completions"

    for provider_name, model_name, model_options in models:
        if _ai_provider_is_disabled(provider_name):
            continue
        try:
            content = _call_openai_compatible_provider(
                provider_name, endpoint, api_key, model_name, prompt,
                temperature=temperature, max_tokens=max(max_tokens, 4096),
                extra_payload=model_options
            )
            result = result_parser(content) if result_parser else content
            logging.info("AI analysis completed using %s (%s)", provider_name, model_name)
            return result
        except Exception as error:
            error_text = str(error)
            if "returned empty message.content" in error_text or "returned no completion choices" in error_text:
                _disable_ai_provider(
                    provider_name,
                    "invalid empty completion response; skipping this model "
                    "for the remainder of the workflow run"
                )
                logging.warning(
                    "%s returned no usable final answer (%s); model disabled "
                    "for this run and the next Nemotron fallback will be tried.",
                    provider_name, error_text
                )
            else:
                logging.exception(
                    "%s fallback failed; trying next configured provider",
                    provider_name
                )

    return None


def analyze_stock_drop(
    stock_name,
    stock_code,
    company_name,
    aliases,
    price_change,
    news_items,
    change_label="Today's price change",
    include_daily_context=False,
    include_watchlist_context=False,
    volume_metrics=None,
    sector="",
    daily_change=None,
    weekly_change=None,
    market_snapshot="",
    external_catalyst_summary=""
):
    """Analyse a stock decline using stock-specific news and AI fallbacks."""
    global GEMINI_QUOTA_EXHAUSTED

    # Even when the news filter finds no matching articles, continue to AI.
    # The model should assess the supplied price/volume/sector context and
    # clearly state that no verified news catalyst was identified.

    def normalise(value):
        return re.sub(r"[^a-z0-9]+", " ", str(value).lower()).strip()

    company_normalised = normalise(company_name)
    stock_name_normalised = normalise(stock_name)
    code_normalised = normalise(stock_code)

    alias_list = [
    normalise(alias)
    for alias in str(aliases or "").split(",")
    if normalise(alias)
    ]

    identity_names = [
        name for name in [
            company_normalised,
            stock_name_normalised,
            *alias_list
        ]
        if name
    ]

    
    # Remove exchange prefixes such as NSE or BSE.
    code_parts = code_normalised.split()
    ticker = code_parts[-1] if code_parts else ""

    # Avoid generic company-name words causing false matches.
   
    generic_words = {
        "limited", "ltd", "industries", "industry", "company",
        "corporation", "corporate", "enterprises", "enterprise",
        "india", "indian", "group", "services", "service",
        "holdings", "holding", "private", "public"
    }

    name_terms = {
        word
        for name in identity_names
        for word in name.split()
        if len(word) >= 5 and word not in generic_words
    }
    
    matched_articles = []

    for item in news_items:
        title = str(item.get("title", ""))       
        link = str(item.get("link", ""))

        searchable = normalise(" ".join([
            title,
            str(item.get("description", "")),
            str(item.get("summary", "")),
            str(item.get("content", "")),
            str(item.get("entities", "")),
            str(item.get("matched_entities", ""))
        ]))

        score = 0

        # Match the full legal name, stock name, or any alias.
        for identity_name in identity_names:
            if re.search(
                r"\b" + re.escape(identity_name) + r"\b",
                searchable
            ):
                score += 12
                break
        # Exact ticker match as a separate word.
        if ticker and len(ticker) >= 3:
            if re.search(r"\b" + re.escape(ticker) + r"\b", searchable):
                score += 8

        # Distinctive company-name terms.
        # Give supporting weight when at least two distinctive
        # company-name words appear in the article.
        matched_terms = {
            term for term in name_terms
            if re.search(r"\b" + re.escape(term) + r"\b", searchable)
        }

        if len(matched_terms) >= 2:
            score += min(6, len(matched_terms) * 2)

        if score > 0:
            matched_articles.append((score, item))

    if include_daily_context or include_watchlist_context:
        # MainWatchlist daily and Watchlist frequent context are pre-screened into
        # direct-company, specific-sector and market-wide context groups.
        relevant_news = list(news_items[:8])

        logging.info(
            "Selected %s pre-screened context articles for %s",
            len(relevant_news), stock_code
        )
    else:
        if not matched_articles:
            logging.info(
                "No stock-specific news matched for %s (%s)",
                stock_name, stock_code
            )
            return "No stock-specific news found. No clear explanation identified."

        # Frequent Watchlist analysis retains its original company-only filter.
        matched_articles.sort(key=lambda entry: entry[0], reverse=True)
        relevant_news = [item for _, item in matched_articles[:8]]

        logging.info(
            "Selected %s stock-specific articles from %s collected articles for %s",
            len(relevant_news), len(news_items), stock_code
        )

    stock_context = format_stock_context(
        sector, volume_metrics, daily_change, weekly_change
    )
    market_snapshot = str(market_snapshot or (
        f"Day Change: {daily_change:+.2f}%"
        if daily_change is not None else "Market price and valuation metrics are unavailable."
    )).strip()
    external_catalyst_summary = str(external_catalyst_summary or "").strip()

    if include_daily_context or include_watchlist_context:
        news_text = "\n\n".join(
            format_context_article(item)
            for item in relevant_news
        )
        if not news_text:
            news_text = (
                "No relevant company-specific, sector or market articles "
                "passed the current news scan for this stock."
            )
    else:
        news_text = "\n\n".join(
            f"Headline: {str(item.get('title', ''))[:500]}\n"
            f"Source: {str(item.get('source', ''))[:150]}\n"
            f"Date: {str(item.get('published', ''))[:80]}\n"
            f"Link: {str(item.get('link', ''))[:500]}"
            for item in relevant_news
        )

    if include_daily_context or include_watchlist_context:
        prompt = f"""
You are an evidence-led Indian equity research analyst. Identify material
developments; do not fill space with generic market commentary.

Stock name: {stock_name}
Legal company name: {company_name}
Other names / aliases: {aliases}
Stock code: {stock_code}
{change_label}: {price_change:.2f}%
{stock_context}
Market price and valuation metrics from the stock sheet:
{market_snapshot}
Additional possible catalyst summary to assess:
{external_catalyst_summary or "No separate catalyst summary is available."}

The following articles were pre-screened as direct company, related-sector,
or broad market context. Each is labelled with its relevance category and reason.

Assess the evidence according to these rules:
- Separate CONFIRMED FACTS (explicitly stated in a source), MANAGEMENT / THIRD-PARTY CLAIMS (attributed statements), ANALYST INTERPRETATION (your inference), and UNKNOWN / NOT DISCLOSED items. Never present an interpretation as a fact.
- For every financial amount, classify it exactly as stated: order/contract value, project cost, capex/investment, revenue, profit, debt, penalty/claim, fundraising, or other. Identify whose amount it is and include currency/time period when supplied. Never relabel project cost or total project outlay as issuer order value, revenue or confirmed benefit.
- If an amount belongs to a customer, government, consortium or another project participant, preserve that distinction. Do not aggregate amounts from separate disclosures.
- If a key value is not disclosed, say “not disclosed”; do not estimate it. If sources conflict, describe the conflict rather than silently choosing one.
- Keep source links adjacent to the claims they support; do not infer unsupported causation.
- Relevance scores are deterministic screening weights, not probabilities,
  confidence percentages or proof that an article caused the price move.
- DIRECT_COMPANY: Give this the highest weight. It names the company,
  its stock, ticker or a recognised alias.
- RELATED_SECTOR: Use only a specific, material sector development and
  explain the company's exposure using supplied evidence.
- MARKET_WIDE: Mention only a clearly material event with a concrete,
  evidence-supported transmission path. A generic Sensex/Nifty decline
  is not enough to infer pressure on this company or its sector.
- Do not manufacture a sector link from the stock's classification.
  If the connection is not supported by the supplied articles, say so.
- Avoid generic speculation such as negative transmission or broad
  sell-off may explain the decline.
- Clearly distinguish direct evidence from sector or market context.
  Do not claim any item caused the price change unless the supplied
  evidence explicitly establishes that relationship.
- Use the volume indicators only as supporting evidence. A sharp rise
  or fall in volume may indicate participation or trading intensity,
  but it does not identify the reason for the move or prove buying/selling
  by any particular investor group.
- Do not infer delivery volume, institutional activity, accumulation,
  distribution or operator activity from the supplied volume metrics.

{news_text}

Write a concise, useful analysis using these rules:

1. RELEVANT DEVELOPMENTS
- Mention only recent, specific information that is actually present
  in the supplied article text.
- Clearly distinguish company news from sector or market context.
- Add a source name and link only immediately after a useful fact that
  the source directly supports.
- Do not cite Tavily, search-provider pages, knowledge pages, company
  profiles, directories, generic company descriptions or undated pages.
- Never include a source link merely because a search result was returned.

2. POSSIBLE IMPACT
- Explain a plausible connection to this stock only when the supplied
  evidence supports one.
- Use price and volume indicators as context, not as proof of a catalyst.
- Label an interpretation as possible, not confirmed.
- Do not claim that any article caused the price movement.

3. ASSESSMENT
- State whether a verified development, a plausible but unconfirmed
  explanation, or no clear explanation was found.

When no supplied article contains relevant, substantive information:
- Do not speculate that a market-wide move explains the stock decline.
- Do not produce a long discussion of ordinary price/volume figures.
- State clearly that no verified company-specific or clearly related
  sector/market catalyst was found in the latest scan.
- Still assess the supplied daily/weekly price change, sector and volume
  context. Explain what these indicators can and cannot establish.
- Do not invent news, fundamentals, technical levels, investor activity,
  or a cause for the decline.
- Use this concise structure:
  NEWS SCAN: No verified company-specific or clearly related sector/market
  catalyst was found in the latest scan.
  PRICE/VOLUME CONTEXT: Briefly interpret only the supplied price and
  volume figures; say when a metric is unavailable.
  ASSESSMENT: The decline is confirmed by the supplied price data, but
  its cause remains unverified from the available evidence.

Do not add empty source sections, filler, generic company descriptions,
or source links without useful supporting information.
Never mention which AI provider or model generated the response, or
that a backup provider was used.
Do not use Markdown bold markers or asterisks.
Respond entirely in English using clear, professional Indian business English.
Keep the response concise.
"""
    else:
        prompt = f"""
You are an Indian stock market news analyst.

Stock name: {stock_name}
Legal company name: {company_name}
Other names / aliases: {aliases}
Stock code: {stock_code}
{change_label}: {price_change:.2f}%
{stock_context}
Market price and valuation metrics from the stock sheet:
{market_snapshot}
Additional possible catalyst summary to assess:
{external_catalyst_summary or "No separate catalyst summary is available."}

The following articles were selected because they appear relevant
to this company. Relevance does not prove causation.

{news_text}

Write a concise, useful analysis using these rules:

1. RELEVANT DEVELOPMENTS
- Mention only recent, specific information that is actually present
  in the supplied article text.
- Add a source name and link only after a useful fact that the source
  directly supports.
- Do not cite Tavily, search-provider pages, knowledge pages, company
  profiles, directories, generic company descriptions or undated pages.
- Never include a source link merely because a search result was returned.

2. POSSIBLE IMPACT
- Explain a plausible connection to this stock only when the supplied
  evidence supports one.
- Label an interpretation as possible, not confirmed.
- Do not claim that any article caused the price movement.

3. ASSESSMENT
- State whether a verified development, a plausible but unconfirmed
  explanation, or no clear explanation was found.

When no supplied article contains relevant, substantive information,
respond with this single sentence and nothing else:
"No relevant company-specific or clearly related sector news was found
in the latest scan. The available information does not establish a
reason for the price decline."

Do not add empty source sections, filler, generic company descriptions,
or source links without useful supporting information.
Never mention which AI provider or model generated the response, or
that a backup provider was used.
Do not use Markdown bold markers or asterisks.
Keep the response concise.
"""

    prompt += """
Return the final alert analysis under these exact headings, in English:
Drop Catalyst / News: State the strongest evidence-supported possible
explanation. Incorporate the additional catalyst summary only where it
agrees with or is supported by the supplied news. Clearly mark uncertain
explanations as possible, not confirmed. If no catalyst is established,
say so briefly.
Valuation & Technical Context: Briefly interpret only the supplied P/E,
52-week low/high, SMA, price-change and volume figures. Do not call a
stock cheap, fairly valued, undervalued or a buying opportunity from P/E
alone; do not invent a peer comparison or missing technical value.
Actionable Advice: Use "Alert" and give a short monitoring instruction.
Do not issue a personalised buy/sell recommendation.
Do not name any search service, AI provider, model or fallback provider.
Keep the entire response concise and remove provider/source-attribution
labels. Retain a source name/link only when it directly supports a
specific factual claim.
"""

    test_openrouter_only = os.getenv("TEST_OPENROUTER_ONLY") == "true"

    # Provider 1: Gemini
    api_key = os.getenv("GEMINI_API_KEY")

    if api_key and not test_openrouter_only and not GEMINI_QUOTA_EXHAUSTED and not _ai_provider_is_disabled("Gemini"):
        try:
            def generate_with_gemini():
                client = genai.Client(
                    api_key=api_key,
                    http_options=genai.types.HttpOptions(timeout=30000)
                )
                response = client.models.generate_content(
                    model="gemini-3.8-flash",
                    contents=prompt
                )
                return (response.text or "").strip()

            result = _call_ai_with_retries(
                "Gemini",
                generate_with_gemini
            )

            if result:
                logging.info("Stock-drop analysis completed using Gemini")
                return result

            logging.warning("Gemini returned an empty response")

        except Exception as error:
            error_text = (type(error).__name__ + " " + str(error)).lower()
            if any(term in error_text for term in (
                "resource_exhausted", "quota exceeded", "daily limit",
                "billing limit", "requests per day"
            )):
                GEMINI_QUOTA_EXHAUSTED = True
                logging.error(
                    "Gemini quota exhausted for this workflow run; skipping "
                    "Gemini for remaining stocks and continuing with fallbacks."
                )
            else:
                logging.exception("Gemini stock-drop analysis failed")
    elif not api_key:
        logging.warning("Gemini API key is not configured")

    # Provider 2: NVIDIA NIM (Super VL first, then Lightning).
    if not test_openrouter_only:
        result = _try_nvidia_nim_fallback(prompt)
        if result:
            return result


    # Provider 2: Groq
    groq_key = os.getenv("GROQ_API_KEY")

    if groq_key and not test_openrouter_only and not _ai_provider_is_disabled("Groq"):
        try:
            result = _call_openai_compatible_provider(
                "Groq",
                "https://api.groq.com/openai/v1/chat/completions",
                groq_key,
                "openai/gpt-oss-20b",
                prompt
            )
            logging.info("Stock-drop analysis completed using Groq")
            return result

        except Exception:
            logging.exception("Groq backup failed")
    elif not groq_key:
        logging.warning("Groq API key is not configured")

    # Provider 3: OpenRouter
    openrouter_key = os.getenv("OPENROUTER_API_KEY")

    if openrouter_key and not _ai_provider_is_disabled("OpenRouter"):
        try:
            result = _call_openai_compatible_provider(
                "OpenRouter",
                "https://openrouter.ai/api/v1/chat/completions",
                openrouter_key,
                "openrouter/free",
                prompt
            )
            logging.info("Stock-drop analysis completed using OpenRouter")
            return result

        except Exception:
            logging.exception("OpenRouter backup failed")
    else:
        logging.warning("OpenRouter API key is not configured")

    # Provider 4: Cloudflare Workers AI.
    cloudflare_account_id = os.getenv(
        "CLOUDFLARE_ACCOUNT_ID", ""
    ).strip()
    cloudflare_api_token = os.getenv(
        "CLOUDFLARE_API_TOKEN", ""
    ).strip()

    if (
        cloudflare_account_id
        and cloudflare_api_token
        and not test_openrouter_only
        and not _ai_provider_is_disabled("Cloudflare Workers AI")
    ):
        try:
            # Current Cloudflare Workers AI OpenAI-compatible REST endpoint.
            cloudflare_url = (
                "https://api.cloudflare.com/client/v4/accounts/"
                f"{cloudflare_account_id}/ai/v1/chat/completions"
            )
            result = _call_openai_compatible_provider(
                "Cloudflare Workers AI",
                cloudflare_url,
                cloudflare_api_token,
                "@cf/meta/llama-3.1-8b-instruct-fast",
                prompt
            )
            logging.info(
                "Stock-drop analysis completed using Cloudflare Workers AI"
            )
            return result

        except Exception:
            logging.exception("Cloudflare Workers AI backup failed")
    elif not cloudflare_account_id or not cloudflare_api_token:
        logging.warning(
            "Cloudflare Workers AI credentials are not configured"
        )

    logging.error("All configured AI providers failed; no AI analysis was produced.")
    return (
        "AI analysis unavailable — all configured providers failed. "
        "The alert is based on verified price movement only; no cause "
        "has been established."
    )



def analyze_weekly_stock_change(
    stock_name,
    stock_code,
    company_name,
    aliases,
    weekly_change,
    news_items,
    volume_metrics=None,
    sector="",
    daily_change=None,
    market_snapshot="",
    external_catalyst_summary=""
):
    """Analyse a stock using its Weekly % Change and matched news."""

    return analyze_stock_drop(
        stock_name,
        stock_code,
        company_name,
        aliases,
        weekly_change,
        news_items,
        change_label="Weekly % Change",
        include_daily_context=True,
        volume_metrics=volume_metrics,
        sector=sector,
        daily_change=daily_change,
        market_snapshot=market_snapshot,
        external_catalyst_summary=external_catalyst_summary
    )

def analyze_news_sentiment(article):
    test_openrouter_only = os.getenv("TEST_OPENROUTER_ONLY") == "true"
    """Classify a matched news article using free AI providers."""

    prompt = f"""
Analyse the sentiment of this Indian stock market news article.

Headline: {article.get("title", "")}
Source: {article.get("source", "")}
Published: {article.get("published", "")}

Classify the article from the perspective of its likely impact
on the relevant listed company or companies.

Return ONLY valid JSON in this exact format:
{{
  "sentiment": "Positive",
  "score": 50
}}

Rules:
- sentiment must be Positive, Neutral, or Negative.
- score must be an integer from -100 to +100.
- Positive scores indicate favourable news.
- Negative scores indicate unfavourable news.
- A score near zero indicates neutral or unclear impact.
- Do not infer facts not present in the headline.
- Do not treat general sector news as company-specific news.
"""

    def parse_result(text):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("AI returned an empty response.")
    
        cleaned = text.strip()
    
        # Remove optional Markdown JSON code fences
        cleaned = re.sub(
            r"^```(?:json)?\s*|\s*```$",
            "",
            cleaned,
            flags=re.IGNORECASE
        )
    
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    
        if not match:
            raise ValueError("AI did not return valid JSON.")
    
        result = json.loads(match.group(0))
    
        sentiment = str(result.get("sentiment", "")).strip().title()
        score = int(result.get("score"))
    
        if sentiment not in ("Positive", "Neutral", "Negative"):
            raise ValueError("Invalid sentiment label.")
    
        if not -100 <= score <= 100:
            raise ValueError("Sentiment score must be between -100 and 100.")
    
        return sentiment, score

    # Sentiment calls use the same retry, usage accounting and circuit-breaker
    # path as stock-drop analysis so a rate-limited provider is skipped for
    # the remainder of this workflow run.
    api_key = os.getenv("GEMINI_API_KEY")
    if api_key and not test_openrouter_only and not _ai_provider_is_disabled("Gemini"):
        try:
            def generate_sentiment_with_gemini():
                client = genai.Client(
                    api_key=api_key,
                    http_options=genai.types.HttpOptions(timeout=30000)
                )
                response = client.models.generate_content(
                    model="gemini-3.8-flash",
                    contents=prompt
                )
                return parse_result(response.text or "")

            return _call_ai_with_retries(
                "Gemini", generate_sentiment_with_gemini
            )
        except Exception:
            logging.exception("Gemini sentiment analysis failed")

    # NVIDIA NIM is the first fallback after Gemini.
    if not test_openrouter_only:
        result = _try_nvidia_nim_fallback(
            prompt, result_parser=parse_result, temperature=0, max_tokens=500
        )
        if result is not None:
            return result


    groq_key = os.getenv("GROQ_API_KEY")
    if groq_key and not test_openrouter_only and not _ai_provider_is_disabled("Groq"):
        try:
            content = _call_openai_compatible_provider(
                "Groq",
                "https://api.groq.com/openai/v1/chat/completions",
                groq_key,
                "openai/gpt-oss-20b",
                prompt,
                temperature=0,
                max_tokens=500
            )
            return parse_result(content)
        except Exception:
            logging.exception("Groq sentiment analysis failed")

    openrouter_key = os.getenv("OPENROUTER_API_KEY")
    if openrouter_key and not _ai_provider_is_disabled("OpenRouter"):
        try:
            content = _call_openai_compatible_provider(
                "OpenRouter",
                "https://openrouter.ai/api/v1/chat/completions",
                openrouter_key,
                "openrouter/free",
                prompt,
                temperature=0,
                max_tokens=1000,
                extra_payload={"reasoning": {"effort": "low"}}
            )
            return parse_result(content)
        except Exception:
            logging.exception("OpenRouter sentiment analysis failed")

    cloudflare_account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    cloudflare_api_token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
    if (
        cloudflare_account_id
        and cloudflare_api_token
        and not test_openrouter_only
        and not _ai_provider_is_disabled("Cloudflare Workers AI")
    ):
        try:
            cloudflare_url = (
                "https://api.cloudflare.com/client/v4/accounts/"
                f"{cloudflare_account_id}/ai/v1/chat/completions"
            )
            content = _call_openai_compatible_provider(
                "Cloudflare Workers AI",
                cloudflare_url,
                cloudflare_api_token,
                "@cf/meta/llama-3.1-8b-instruct-fast",
                prompt
            )
            return parse_result(content)
        except Exception:
            logging.exception("Cloudflare Workers AI sentiment analysis failed")


    raise RuntimeError("All sentiment-analysis providers failed.")


# --------------------------------------------------
# Telegram notification
# --------------------------------------------------

class TelegramOutboxError(RuntimeError):
    """A Telegram alert was not sent because the durable outbox blocked it."""


class TelegramDeliveryUncertain(TelegramOutboxError):
    """Telegram may have accepted the message; automatic resend is prohibited."""


def telegram_outbox_request(payload):
    """Call the authenticated Apps Script outbox endpoint and validate its response."""
    request_payload = dict(payload)
    request_payload["secret"] = ALERT_API_SECRET
    response = requests.post(
        ALERT_WEB_APP_URL,
        json=request_payload,
        timeout=45
    )
    response.raise_for_status()
    result = response.json()
    if not isinstance(result, dict) or result.get("success") is not True:
        error = result.get("error", "Apps Script outbox request was not confirmed.") if isinstance(result, dict) else "Invalid Apps Script outbox response."
        raise TelegramOutboxError(str(error))
    return result


def get_mainwatchlist_outbox_records(run_date):
    """Read the last seven days of MainWatchlist outbox events for safe retries."""
    current_day = datetime.strptime(run_date, "%Y-%m-%d").date()
    from_date = (current_day - timedelta(days=7)).strftime("%Y-%m-%d")
    result = telegram_outbox_request({
        "type": "telegram_outbox_list_mainwatchlist",
        "fromDate": from_date,
        "toDate": run_date
    })
    records = result.get("records", [])
    if not isinstance(records, list):
        raise TelegramOutboxError("MainWatchlist outbox list response is malformed.")
    return records


def reconcile_telegram_outbox(alert_key, confirm, message_id=None):
    """Explicitly resolve an UNKNOWN outbox item after operator verification."""
    payload = {
        "type": "telegram_outbox_reconcile",
        "alertKey": str(alert_key or "").strip(),
        "confirm": str(confirm or "").strip().upper()
    }
    if message_id not in (None, ""):
        payload["messageId"] = str(message_id)
    return telegram_outbox_request(payload)


def redact_telegram_error(error):
    """Prevent bot/API credentials from entering the durable outbox error column."""
    message = str(error)
    for secret in (TELEGRAM_TOKEN, ALERT_API_SECRET):
        if secret:
            message = message.replace(str(secret), "[REDACTED]")
    return message[:500]


def mark_telegram_outbox_failure(alert_key, claim_token, failure_class, error, retry_after_seconds=None):
    """Best-effort durable failure transition; stale REQUEST_STARTED is later made UNKNOWN."""
    payload = {
        "type": "telegram_outbox_fail",
        "alertKey": alert_key,
        "claimToken": claim_token,
        "failureClass": failure_class,
        "error": redact_telegram_error(error)
    }
    if retry_after_seconds is not None:
        payload["retryAfterSeconds"] = retry_after_seconds
    try:
        return telegram_outbox_request(payload)
    except Exception:
        logging.exception(
            "Could not persist Telegram outbox failure state for %s; "
            "the Apps Script lease will recover it conservatively.",
            alert_key
        )
        return None


def send_telegram_message(
    message,
    *,
    alert_key,
    source,
    stock_code,
    event_date,
    event_value=None,
    levels=None,
    allow_create=True
):
    """Deliver through the durable outbox; never retry an ambiguous Telegram send."""
    levels = list(levels or [])
    prepared = telegram_outbox_request({
        "type": "telegram_outbox_prepare",
        "alertKey": alert_key,
        "source": source,
        "stockCode": str(stock_code).strip().upper(),
        "eventDate": event_date,
        "eventValue": event_value,
        "message": message,
        "levels": levels,
        "allowCreate": bool(allow_create)
    })

    status = str(prepared.get("status", "")).upper()
    if status == "SENT":
        message_id = prepared.get("messageId")
        if message_id in (None, ""):
            raise TelegramDeliveryUncertain(
                f"Outbox reports SENT without a Telegram message ID for {alert_key}."
            )
        return {
            "message_id": int(message_id) if str(message_id).isdigit() else message_id,
            "delivered_levels": list(prepared.get("deliveredLevels", [])),
            "sent_at": prepared.get("sentAt", ""),
            "already_sent": True
        }

    if status == "UNKNOWN":
        raise TelegramDeliveryUncertain(
            f"Telegram delivery for {alert_key} is ambiguous; automatic resend is blocked. "
            f"{prepared.get('lastError', '')}"
        )
    if status == "LEGACY_UNRECONCILED":
        raise TelegramDeliveryUncertain(
            f"Legacy pending alert {alert_key} has no outbox record; manual reconciliation is required."
        )
    if status in {"IN_PROGRESS", "RETRY_WAIT", "TERMINAL_FAILED"}:
        raise TelegramOutboxError(
            f"Telegram outbox is not ready to send {alert_key}: {status}."
        )
    if status != "CLAIMED" or not prepared.get("claimToken"):
        raise TelegramOutboxError(
            f"Unexpected Telegram outbox state for {alert_key}: {status or 'missing status'}."
        )

    claim_token = str(prepared["claimToken"])
    try:
        started = telegram_outbox_request({
            "type": "telegram_outbox_start",
            "alertKey": alert_key,
            "claimToken": claim_token
        })
    except Exception as error:
        # The start request may have committed even if its response was lost.
        mark_telegram_outbox_failure(
            alert_key, claim_token, "UNKNOWN",
            f"Could not confirm outbox request-start transition: {error}"
        )
        raise TelegramDeliveryUncertain(
            f"Could not confirm send authorization for {alert_key}; no Telegram request was sent."
        ) from error

    if started.get("status") != "REQUEST_STARTED":
        raise TelegramOutboxError(
            f"Telegram outbox did not authorize the send for {alert_key}."
        )

    telegram_url = (
        f"https://api.telegram.org/bot"
        f"{TELEGRAM_TOKEN}/sendMessage"
    )
    try:
        response = requests.post(
            telegram_url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message
            },
            timeout=30
        )
    except Exception as error:
        mark_telegram_outbox_failure(
            alert_key, claim_token, "UNKNOWN",
            f"Telegram request outcome is ambiguous: {error}"
        )
        raise TelegramDeliveryUncertain(
            f"Telegram request outcome is ambiguous for {alert_key}; automatic resend is blocked."
        ) from error

    status_code = int(getattr(response, "status_code", 200))
    try:
        result = response.json()
    except Exception as error:
        mark_telegram_outbox_failure(
            alert_key, claim_token, "UNKNOWN",
            f"Telegram response could not be parsed (HTTP {status_code}): {error}"
        )
        raise TelegramDeliveryUncertain(
            f"Telegram response could not be interpreted for {alert_key}; automatic resend is blocked."
        ) from error

    error_code = result.get("error_code") if isinstance(result, dict) else None
    if status_code == 429 or error_code == 429:
        parameters = result.get("parameters", {}) if isinstance(result, dict) else {}
        retry_after = parameters.get("retry_after", 60)
        mark_telegram_outbox_failure(
            alert_key, claim_token, "RETRYABLE",
            result.get("description", "Telegram rate limit") if isinstance(result, dict) else "Telegram rate limit",
            retry_after_seconds=retry_after
        )
        raise TelegramOutboxError(
            f"Telegram rate limited {alert_key}; retry is deferred by the outbox."
        )

    if status_code >= 500:
        mark_telegram_outbox_failure(
            alert_key, claim_token, "UNKNOWN",
            f"Telegram returned HTTP {status_code}; delivery outcome is ambiguous."
        )
        raise TelegramDeliveryUncertain(
            f"Telegram returned HTTP {status_code} for {alert_key}; automatic resend is blocked."
        )

    if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
        mark_telegram_outbox_failure(
            alert_key, claim_token, "UNKNOWN",
            f"Telegram returned a malformed response (HTTP {status_code})."
        )
        raise TelegramDeliveryUncertain(
            f"Telegram returned a malformed response for {alert_key}; automatic resend is blocked."
        )

    if status_code >= 400 or not result.get("ok"):
        description = result.get(
            "description",
            f"Telegram rejected the request (HTTP {status_code})."
        )
        mark_telegram_outbox_failure(
            alert_key, claim_token, "TERMINAL", description
        )
        raise TelegramOutboxError(
            f"Telegram rejected {alert_key}: {description}"
        )

    sent_message = result.get("result", {})
    message_id = sent_message.get("message_id") if isinstance(sent_message, dict) else None
    if message_id in (None, ""):
        mark_telegram_outbox_failure(
            alert_key, claim_token, "UNKNOWN",
            "Telegram returned ok=true without a message_id."
        )
        raise TelegramDeliveryUncertain(
            f"Telegram did not return a message ID for {alert_key}; automatic resend is blocked."
        )

    try:
        completed = telegram_outbox_request({
            "type": "telegram_outbox_complete",
            "alertKey": alert_key,
            "claimToken": claim_token,
            "messageId": str(message_id)
        })
        if not isinstance(completed, dict) or completed.get("status") != "SENT":
            raise RuntimeError(
                "Outbox completion returned an unexpected state: "
                + (str(completed.get("status")) if isinstance(completed, dict) else "invalid response")
            )
    except Exception as error:
        unknown_detail = (
            f"Telegram accepted message_id={message_id}, but outbox completion "
            f"was not confirmed: {error}"
        )
        try:
            mark_telegram_outbox_failure(
                alert_key, claim_token, "UNKNOWN", unknown_detail
            )
        except Exception:
            logging.exception(
                "Could not persist UNKNOWN outbox state for alert %s (message_id=%s).",
                alert_key, message_id
            )
        logging.exception(
            "Telegram accepted alert %s (message_id=%s) but outbox completion was not confirmed.",
            alert_key, message_id
        )
        raise TelegramDeliveryUncertain(
            f"Telegram accepted {alert_key} with message_id={message_id}, "
            "but outbox completion could not be confirmed. Manual reconciliation is required."
        ) from error

    log_telegram_message("SEND", message_id, message)
    return {
        "message_id": int(message_id) if str(message_id).isdigit() else message_id,
        "delivered_levels": list(completed.get("deliveredLevels", [])),
        "sent_at": completed.get("sentAt", ""),
        "already_sent": False
    }


def edit_telegram_message(message_id, message):
    """Update an already delivered alert with optional AI analysis."""
    if not message_id:
        raise RuntimeError(
            "Telegram did not return a message ID; the delivered alert "
            "cannot be updated with AI analysis."
        )

    url = (
        f"https://api.telegram.org/bot"
        f"{TELEGRAM_TOKEN}/editMessageText"
    )

    response = requests.post(
        url,
        json={
            "chat_id": TELEGRAM_CHAT_ID,
            "message_id": message_id,
            "text": message
        },
        timeout=30
    )

    response.raise_for_status()

    result = response.json()

    if not result.get("ok"):
        raise RuntimeError(
            "Telegram did not confirm the alert update."
        )

    log_telegram_message("EDIT", message_id, message)
    return True




def update_watchlist_alert_with_analysis(
    message_id,
    original_message,
    placeholder,
    analysis,
    stock_name,
    stock_code
):
    """Edit the delivered Watchlist alert; never send a second Telegram message."""
    if not isinstance(analysis, str) or not analysis.strip():
        logging.warning(
            "AI analysis returned no usable text for %s (%s).",
            stock_name,
            stock_code
        )
        analysis = (
            "AI analysis unavailable. The alert is based on the "
            "Watchlist threshold; no cause has been verified."
        )

    analysis = clean_stock_analysis_output(analysis)
    # Telegram editMessageText has a 4096-character message limit. Keep a
    # safety margin so AI output cannot make an otherwise valid alert fail.
    available_analysis_chars = max(
        0,
        3900 - (len(original_message) - len(placeholder))
    )
    if len(analysis) > available_analysis_chars:
        analysis = analysis[:max(0, available_analysis_chars - 3)].rstrip() + "..."
    updated_message = original_message.replace(placeholder, analysis, 1)

    try:
        edit_telegram_message(message_id, updated_message)
        if analysis.startswith("AI analysis unavailable"):
            logging.warning(
                "Telegram alert updated with AI-unavailable fallback for %s (%s).",
                stock_name,
                stock_code
            )
        else:
            logging.info(
                "Telegram alert updated with AI analysis for %s (%s).",
                stock_name,
                stock_code
            )
        return True
    except Exception:
        logging.exception(
            "AI analysis could not be added to the existing Telegram "
            "alert for %s (%s). The original price alert was already delivered.",
            stock_name,
            stock_code
        )
        return False


def clean_stock_analysis_output(analysis):
    """Keep Telegram analysis focused on evidence, not provider metadata."""
    cleaned = str(analysis or "").strip()

    cleaned = re.sub(
        r"(?im)^\s*(?:🟡\s*)?Backup AI\s*:\s*.*(?:\r?\n|$)",
        "",
        cleaned
    )
    cleaned = re.sub(
        r"(?im)^.*(?:tavily\.com/knowledge/|Tavily knowledge page).*$",
        "",
        cleaned
    )
    cleaned = re.sub(r"\*\*(.*?)\*\*", r"\1", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    return cleaned or (
        "No relevant company-specific news was found in the latest scan. "
        "The available information does not establish a reason for the "
        "price decline."
    )


# --------------------------------------------------
# Read existing alert records
# --------------------------------------------------

def read_existing_alerts(alert_rows):
    today = datetime.now(IST).strftime("%Y-%m-%d")
    sent = set()

    for row in alert_rows[1:]:
        if len(row) < 3:
            continue

        date_text = str(row[0]).strip()
        stock = str(row[1]).strip()
        level = str(row[2]).strip()

        match = re.search(r"\d{4}-\d{2}-\d{2}", date_text)

        if match and match.group(0) == today:
            sent.add((stock, level))

    return today, sent


# --------------------------------------------------
# Record alert through Apps Script
# --------------------------------------------------

def record_alert(date, stock, level, price_change):
    response = requests.post(
        ALERT_WEB_APP_URL,
        json={
            "secret": ALERT_API_SECRET,
            "date": date,
            "stock": stock,
            "alertLevel": level,
            "priceChange": price_change
        },
        timeout=30,
        allow_redirects=True
    )

    response.raise_for_status()

    try:
        result = response.json()
    except ValueError as error:
        raise RuntimeError(
            "Alert logger returned an unreadable response."
        ) from error

    if not result.get("success"):
        raise RuntimeError(
            f"Alert logger rejected the record: {result}"
        )

    logging.info(
        "Alert log recorded: %s %s (duplicate=%s)",
        stock,
        level,
        result.get("duplicate", False)
    )



def record_news_article(article):
    response = requests.post(
        ALERT_WEB_APP_URL,
        json={
            "secret": ALERT_API_SECRET,
            "type": "news",
            "publishedDate": parse_news_datetime(
                article["published"]
            ).strftime("%Y-%m-%d"),
            "publishedTimestamp": parse_news_datetime(
                article["published"]
            ).isoformat(),
            "collectedDate": datetime.now(IST).strftime("%Y-%m-%d"),
            "headline": article.get("title", ""),
            "source": article.get("source", ""),
            "articleUrl": article.get("link", ""),
            "matchedStockCodes": article.get("matched_stock_codes", ""),
            "matchedStockNames": article.get("matched_stock_names", ""),
            "relevanceScore": article.get("relevance_score", 0),
            "alertStatus": article.get("alert_status", "COLLECTED"),
            "lastAnalysedDate": ""
        },
        timeout=30,
        allow_redirects=True
    )

    response.raise_for_status()

    try:
        result = response.json()
    except ValueError as error:
        raise RuntimeError(
            "News archive returned an unreadable response."
        ) from error

    if not result.get("success"):
        raise RuntimeError(
            f"News archive rejected the article: {result}"
        )

    logging.info(
        "News article archived: %s (duplicate=%s)",
        article.get("title", ""),
        result.get("duplicate", False)
    )

def record_news_articles_batch(articles, chunk_size=100):
    """Archive MainWatchlist articles in bounded Apps Script batches.

    The single-article record_news_article() remains unchanged for the
    frequent Watchlist path. Apps Script's news_batch route must be deployed
    before this MainWatchlist bulk writer is enabled.
    """
    if not articles:
        return {"success": True, "submitted": 0, "appended": 0, "merged": 0, "rejected": 0}

    batch_size = max(1, min(int(chunk_size), 100))
    total = {"success": True, "submitted": 0, "appended": 0, "merged": 0, "rejected": 0}
    collected_date = datetime.now(IST).strftime("%Y-%m-%d")

    for start in range(0, len(articles), batch_size):
        payload_articles = []
        for article in articles[start:start + batch_size]:
            try:
                published_dt = parse_news_datetime(article["published"])
            except (KeyError, TypeError, ValueError) as error:
                logging.warning(
                    "Skipping MainWatchlist archive item with invalid publication date: %s (%s)",
                    article.get("title", "Unknown"), error
                )
                total["rejected"] += 1
                continue

            article_url = str(article.get("link") or "").strip()
            title = str(article.get("title") or "").strip()
            source = str(article.get("source") or "").strip()
            if not article_url.startswith(("https://", "http://")) or not title or not source:
                logging.warning(
                    "Skipping invalid MainWatchlist archive item: %s",
                    title or article_url or "missing title/URL"
                )
                total["rejected"] += 1
                continue

            try:
                relevance_score = float(article.get("relevance_score") or 0)
                if not math.isfinite(relevance_score):
                    relevance_score = 0
            except (TypeError, ValueError):
                relevance_score = 0

            payload_articles.append({
                "publishedDate": published_dt.strftime("%Y-%m-%d"),
                "publishedTimestamp": published_dt.isoformat(),
                "collectedDate": collected_date,
                "headline": title,
                "source": source,
                "articleUrl": article_url,
                "matchedStockCodes": str(article.get("matched_stock_codes") or ""),
                "matchedStockNames": str(article.get("matched_stock_names") or ""),
                "relevanceScore": relevance_score,
                "alertStatus": str(article.get("alert_status") or "COLLECTED"),
                "lastAnalysedDate": "",
            })

        if not payload_articles:
            continue

        response = requests.post(
            ALERT_WEB_APP_URL,
            json={
                "secret": ALERT_API_SECRET,
                "type": "news_batch",
                "articles": payload_articles,
            },
            timeout=60,
            allow_redirects=True,
        )
        response.raise_for_status()
        try:
            result = response.json()
        except ValueError as error:
            raise RuntimeError("News batch archive returned an unreadable response.") from error
        if not result.get("success"):
            raise RuntimeError(f"News batch archive rejected a chunk: {result}")

        try:
            appended = int(result.get("appended", -1))
            merged = int(result.get("merged", -1))
            rejected = int(result.get("rejected", -1))
        except (TypeError, ValueError) as error:
            raise RuntimeError(
                f"News batch archive returned invalid row counts: {result}"
            ) from error

        if (
            min(appended, merged, rejected) < 0
            or appended + merged + rejected != len(payload_articles)
        ):
            raise RuntimeError(
                "News batch archive row counts do not reconcile with the submitted "
                f"payload ({len(payload_articles)}): {result}"
            )

        total["submitted"] += len(payload_articles)
        total["appended"] += appended
        total["merged"] += merged
        total["rejected"] += rejected
        if rejected:
            logging.warning(
                "Apps Script rejected %s MainWatchlist archive item(s) in batch %s.",
                rejected,
                (start // batch_size) + 1,
            )
        logging.info(
            "MainWatchlist news archive batch %s: submitted=%s appended=%s merged=%s rejected=%s",
            (start // batch_size) + 1,
            len(payload_articles),
            appended,
            merged,
            rejected,
        )

    total["success"] = total["rejected"] == 0
    return total


def record_news_sentiment(article, sentiment, sentiment_score):
    response = requests.post(
        ALERT_WEB_APP_URL,
        json={
            "secret": ALERT_API_SECRET,
            "type": "sentiment_update",
            "articleUrl": article.get("link", ""),
            "sentiment": sentiment,
            "sentimentScore": sentiment_score
        },
        timeout=30,
        allow_redirects=True
    )

    response.raise_for_status()

    result = response.json()

    if not result.get("success"):
        raise RuntimeError(
            f"Sentiment update rejected: {result}"
        )

    logging.info(
        "Sentiment saved: %s (%s, score=%s)",
        article.get("title", ""),
        sentiment,
        sentiment_score
    )


def _normalise_daily_log_date(value):
    """Convert supported Google Sheets date representations to YYYY-MM-DD."""
    if isinstance(value, datetime):
        parsed = value
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(IST)
        return parsed.strftime("%Y-%m-%d")

    text = str(value or "").strip()
    if not text:
        return ""

    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text

    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(IST)
        return parsed.strftime("%Y-%m-%d")
    except (TypeError, ValueError, OverflowError):
        pass

    for date_format in (
        "%d/%m/%Y",
        "%d-%m-%Y",
        "%Y/%m/%d",
        "%m/%d/%Y",
        "%m-%d-%Y"
    ):
        try:
            return datetime.strptime(text, date_format).strftime("%Y-%m-%d")
        except ValueError:
            continue

    return text[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", text) else ""


def _get_daily_batch_log_worksheet(spreadsheet):
    """Return the progress tab after validating its expected 11-column schema."""
    worksheet = spreadsheet.worksheet(DAILY_BATCH_LOG_TAB)
    headers = [
        re.sub(r"[^a-z0-9]", "", str(value).lower())
        for value in worksheet.row_values(1)
    ]
    expected = [
        "rundate",
        "stockcode",
        "stockname",
        "weeklychange",
        "priority",
        "status",
        "analysis",
        "telegramsentat",
        "updatedat",
        "error",
        "newsfingerprint"
    ]
    missing = [column for column in expected if column not in headers]
    if missing:
        raise RuntimeError(
            "Daily_Batch_Log is missing required column(s): "
            + ", ".join(missing)
        )
    return worksheet, {name: headers.index(name) for name in expected}


def get_all_daily_batch_progress(spreadsheet):
    """Read all progress rows directly from Google Sheets via gspread."""
    worksheet, column = _get_daily_batch_log_worksheet(spreadsheet)
    rows = worksheet.get_all_values()
    records = []

    for sheet_row_number, row in enumerate(rows[1:], start=2):
        if not row or not any(str(value).strip() for value in row):
            continue

        def cell(name):
            index = column[name]
            return row[index] if index < len(row) else ""

        run_date = _normalise_daily_log_date(cell("rundate"))
        stock_code = str(cell("stockcode") or "").strip()
        if not run_date or not stock_code:
            logging.warning(
                "Ignoring malformed Daily_Batch_Log row %s.",
                sheet_row_number
            )
            continue

        records.append({
            "runDate": run_date,
            "stockCode": stock_code,
            "stockName": str(cell("stockname") or "").strip(),
            "weeklyChange": cell("weeklychange"),
            "priority": str(cell("priority") or "").strip(),
            "status": str(cell("status") or "").strip(),
            "analysis": str(cell("analysis") or ""),
            "telegramSentAt": cell("telegramsentat"),
            "updatedAt": cell("updatedat"),
            "error": str(cell("error") or ""),
            "newsFingerprint": str(cell("newsfingerprint") or "")
        })

    logging.info(
        "Read %s saved progress records from %s.",
        len(records),
        DAILY_BATCH_LOG_TAB
    )
    return records


def get_daily_batch_progress(run_date, spreadsheet=None, records=None):
    """Get progress for one run date directly from Daily_Batch_Log."""
    if records is None:
        spreadsheet = spreadsheet or connect_to_spreadsheet()
        records = get_all_daily_batch_progress(spreadsheet)

    target_date = _normalise_daily_log_date(run_date)
    return [
        row for row in records
        if _normalise_daily_log_date(row.get("runDate")) == target_date
    ]


def get_latest_daily_batch_progress(spreadsheet=None, records=None):
    """Get the latest saved record for each stock, without Apps Script."""
    if records is None:
        spreadsheet = spreadsheet or connect_to_spreadsheet()
        records = get_all_daily_batch_progress(spreadsheet)

    latest_by_code = {}
    for row in records:
        stock_code = str(row.get("stockCode", "")).strip()
        if not stock_code:
            continue
        current = latest_by_code.get(stock_code)
        row_date = _normalise_daily_log_date(row.get("runDate"))
        current_date = (
            _normalise_daily_log_date(current.get("runDate"))
            if current else ""
        )
        if current is None or row_date >= current_date:
            latest_by_code[stock_code] = row

    return list(latest_by_code.values())


def save_daily_batch_progress(
    run_date,
    stock_code,
    stock_name,
    weekly_change,
    priority,
    status,
    analysis=None,
    telegram_sent_at=None,
    error="",
    news_fingerprint=None,
    spreadsheet=None
):
    """Upsert a stock's daily progress directly into Google Sheets."""
    if not _normalise_daily_log_date(run_date):
        raise ValueError("Invalid Daily_Batch_Log run date.")
    if not str(stock_code or "").strip():
        raise ValueError("Daily_Batch_Log stock code cannot be empty.")
    if not str(status or "").strip():
        raise ValueError("Daily_Batch_Log status cannot be empty.")

    spreadsheet = spreadsheet or connect_to_spreadsheet()
    worksheet, column = _get_daily_batch_log_worksheet(spreadsheet)
    values = worksheet.get_all_values()

    target_row = None
    existing = [""] * 11
    target_date = _normalise_daily_log_date(run_date)
    target_code = str(stock_code).strip()

    for row_number, row in enumerate(values[1:], start=2):
        date_index = column["rundate"]
        code_index = column["stockcode"]
        row_date = (
            _normalise_daily_log_date(row[date_index])
            if date_index < len(row) else ""
        )
        row_code = (
            str(row[code_index] or "").strip()
            if code_index < len(row) else ""
        )
        if row_date == target_date and row_code == target_code:
            target_row = row_number
            existing = (row + [""] * 11)[:11]
            break

    def old_value(name):
        index = column[name]
        return existing[index] if index < len(existing) else ""

    record = {
        "rundate": target_date,
        "stockcode": target_code,
        "stockname": str(stock_name or old_value("stockname") or ""),
        "weeklychange": (
            weekly_change
            if weekly_change is not None
            else old_value("weeklychange")
        ),
        "priority": str(priority or old_value("priority") or ""),
        "status": str(status).strip(),
        "analysis": (
            str(analysis)
            if analysis is not None
            else str(old_value("analysis") or "")
        ),
        "telegramsentat": (
            telegram_sent_at
            if telegram_sent_at is not None
            else old_value("telegramsentat")
        ),
        "updatedat": datetime.now(IST).isoformat(),
        "error": str(error or ""),
        "newsfingerprint": (
            str(news_fingerprint)
            if news_fingerprint is not None
            else str(old_value("newsfingerprint") or "")
        )
    }

    row_values = [""] * 11
    for name, value in record.items():
        row_values[column[name]] = value

    if target_row is None:
        worksheet.append_row(row_values, value_input_option="RAW")
        action = "appended"
    else:
        worksheet.update(
            range_name=f"A{target_row}:K{target_row}",
            values=[row_values],
            value_input_option="RAW"
        )
        action = "updated"

    logging.info(
        "Daily batch progress %s: %s (%s) -> %s.",
        action,
        stock_name,
        target_code,
        status
    )

    return {
        "success": True,
        "updated": target_row is not None,
        "stockCode": target_code,
        "status": status
    }



def parse_news_datetime(value):
    published = str(value).strip()

    if not published:
        raise ValueError("Missing published date")

    try:
        published_dt = parsedate_to_datetime(published)
    except (TypeError, ValueError, OverflowError):
        published_dt = datetime.fromisoformat(
            published.replace("Z", "+00:00")
        )

    if published_dt.tzinfo is None:
        published_dt = published_dt.replace(tzinfo=IST)

    return published_dt.astimezone(IST)

# Frequent Watchlist analysis looks back seven days.
# The daily MainWatchlist batch retains the default 48-hour window.
WATCHLIST_NEWS_LOOKBACK_HOURS = 24 * 7


def is_within_news_window(article, now=None, hours=48):
    published = str(article.get("published", "")).strip()

    if not published:
        return False
    try:
        published_dt = parse_news_datetime(published)
    except (TypeError, ValueError, OverflowError):
        return False

   
    ist = ZoneInfo("Asia/Kolkata")

    if published_dt.tzinfo is None:
        published_dt = published_dt.replace(tzinfo=ist)

    current = now or datetime.now(ist)

    if current.tzinfo is None:
        current = current.replace(tzinfo=ist)

    age = current.astimezone(ist) - published_dt.astimezone(ist)

    return timedelta(0) <= age <= timedelta(hours=hours)

def canonicalize_news_url(value):
    """Shared canonical URL key; the archived/original article URL is preserved."""
    return canonicalize_url(value)


def collect_newsdata_breaking_business_news():
    """Fetch bounded paginated India/English business-breaking news for the daily batch only."""
    provider = "NewsData.io"
    if _news_provider_is_disabled(provider):
        return []
    api_key = os.getenv("NEWSDATA_API_KEY") or os.getenv("NEWS_DATA_API_KEY")
    if not api_key:
        logging.info("NewsData.io skipped: NEWSDATA_API_KEY is not configured.")
        return []

    stats = _news_usage_entry(provider)
    try:
        stats["attempts"] += 1
        stats.setdefault("requests", 0)
        checkpoint_path = os.getenv(
            "NEWSDATA_CHECKPOINT_PATH",
            ".cache/stock-intel/newsdata-checkpoint.json"
        )
        report = fetch_latest_business_news(
            api_key,
            max_requests=200,
            request_interval_seconds=32,
            checkpoint_path=checkpoint_path,
            before_request=lambda: reserve_provider_credit(
                "NewsData.io", "mainwatchlist_daily"
            ),
        )
        stats["requests"] += int(report.get("requests_this_invocation", 0) or 0)
        if report.get("request_status") not in {"success", "partial_success"}:
            stats["failures"] += 1
            http_status = report.get("http_status")
            if http_status == 429 or (
                isinstance(http_status, int) and 400 <= http_status < 500
            ):
                NEWS_PROVIDER_DISABLED[provider] = (
                    f"HTTP {http_status}: {str(report.get('error_message') or 'provider rejected request')[:180]}"
                )
                logging.warning(
                    "NewsData.io disabled for the remainder of this run: %s",
                    NEWS_PROVIDER_DISABLED[provider]
                )
            logging.warning(
                "NewsData.io request did not succeed: status=%s http=%s code=%s message=%s",
                report.get("request_status"), http_status,
                report.get("error_code"), report.get("error_message")
            )
            return []
        stats["successes"] += 1
        counters = report.get("counters", {})
        articles = report.get("articles", [])
        logging.info(
            "NEWSDATA_V2_NEWS request_status=%s coverage_status=%s total_results=%s "
            "accepted=%s rejected_metadata=%s rejected_date=%s rejected_duplicate=%s "
            "request_count_total=%s credits_used_total=%s requests_this_run=%s "
            "checkpoint=%s resumed=%s stop_reason=%s",
            report.get("request_status"),
            report.get("coverage_status"),
            report.get("total_results", 0),
            counters.get("accepted", len(articles)),
            counters.get("rejected_metadata", 0),
            counters.get("rejected_date", 0),
            counters.get("rejected_duplicate", 0),
            report.get("request_count", 0),
            report.get("credits_used", report.get("request_count", 0)),
            report.get("requests_this_invocation", 0),
            report.get("checkpoint_status", "not_configured"),
            report.get("resumed_from_checkpoint", False),
            report.get("stop_reason", "unknown"),
        )
        return articles
    except Exception as error:
        if stats["attempts"] > stats["successes"] + stats["failures"]:
            _record_news_provider_failure(provider, error)
        logging.warning("NewsData.io v2 business-news collection failed safely: %s", error)
        return []


def collect_daily_batch_news(stocks):
    """Collect recent RSS and one Marketaux batch for MainWatchlist."""
    all_news = []
    collectors = [
        collect_google_news_rss,
        collect_exchange_rss,
        collect_media_rss,
        collect_government_rss,
    ]
    # NewsData.io is called only in this daily MainWatchlist collection path.
    # Keep the dynamic lookup so focused AST-based tests can load this function
    # without importing optional provider integrations.
    newsdata_collector = globals().get("collect_newsdata_breaking_business_news")
    if callable(newsdata_collector):
        collectors.append(newsdata_collector)
    seen_urls = {}

    def add_recent_articles(articles, collector_name):
        added = 0
        duplicates_merged = 0
        for article in articles or []:
            if not is_within_news_window(article):
                continue
            url = str(article.get("link", "")).strip()
            dedupe_key = canonicalize_news_url(url)
            if not url or not dedupe_key:
                continue
            source_name = str(article.get("source") or collector_name).strip()
            existing_index = seen_urls.get(dedupe_key)
            if existing_index is not None:
                existing = all_news[existing_index]
                sources = set(existing.get("source_names", []))
                if existing.get("source"):
                    sources.add(str(existing["source"]))
                if source_name:
                    sources.add(source_name)
                existing["source_names"] = sorted(sources)
                providers = set(existing.get("providers", []))
                providers.add(str(article.get("provider") or collector_name))
                providers.update(article.get("providers", []) or [])
                existing["providers"] = sorted(providers)
                for field in ("description", "summary", "entities", "company_names", "security_codes"):
                    if not existing.get(field) and article.get(field):
                        existing[field] = article[field]
                for field in ("sector_hint_tags", "macro_event_tags", "ai_tag", "category"):
                    merged_tags = set(existing.get(field, []) or [])
                    merged_tags.update(article.get(field, []) or [])
                    if merged_tags:
                        existing[field] = sorted(merged_tags)
                for field in ("description", "summary", "provider_article_id", "sentiment"):
                    if not existing.get(field) and article.get(field):
                        existing[field] = article[field]
                if article.get("breaking_news"):
                    existing["breaking_news"] = True
                duplicates_merged += 1
                continue
            article_copy = dict(article)
            article_copy["source_names"] = [source_name] if source_name else []
            article_copy["providers"] = [str(article.get("provider") or collector_name)]
            seen_urls[dedupe_key] = len(all_news)
            all_news.append(article_copy)
            added += 1
        if duplicates_merged:
            logging.info("Daily batch: %s merged %s duplicate article(s) across providers.", collector_name, duplicates_merged)
        return added

    for collector in collectors:
        try:
            articles = collector()
            added = add_recent_articles(articles, collector.__name__)
            logging.info(
                "Daily batch: %s completed; %s recent unique articles added "
                "(%s total).",
                collector.__name__, added, len(all_news)
            )
        except Exception as error:
            logging.warning(
                "Daily batch: %s failed: %s",
                collector.__name__, error
            )

    # Marketaux is deliberately one request for the entire MainWatchlist,
    # not one request per stock. Its 3-article free-tier response is merged
    # into the same deduplication and relevance-matching pipeline.
    try:
        marketaux_articles = collect_marketaux_news(stocks)
        marketaux_added = add_recent_articles(
            marketaux_articles, "collect_marketaux_news"
        )
        logging.info(
            "Daily batch: Marketaux completed; %s recent unique articles added "
            "(%s returned, %s total).",
            marketaux_added, len(marketaux_articles), len(all_news)
        )
    except Exception as error:
        # A Marketaux outage or quota limit must not block working RSS feeds.
        logging.warning("Daily batch: Marketaux failed safely: %s", error)

    logging.info(
        "Daily batch news collection completed: %s unique articles",
        len(all_news)
    )
    if not all_news:
        raise RuntimeError(
            "Daily batch aborted: no news articles were collected. "
            "Check RSS and optional Marketaux availability before marking stocks as processed."
        )
    return all_news

def _daily_article_search_text(article):
    """Build searchable text from the article fields collected by the RSS feeds."""
    return re.sub(
        r"[^a-z0-9]+",
        " ",
        " ".join([
            str(article.get("title", "")),
            str(article.get("description", "")),
            str(article.get("summary", "")),
            str(article.get("content", "")),
            str(article.get("entities", "")),
            str(article.get("matched_entities", "")),
            str(article.get("company_names", "")),
            str(article.get("security_codes", "")),
            str(article.get("sector_hint_tags", "")),
            str(article.get("macro_event_tags", "")),
            str(article.get("ai_tag", ""))
        ]).lower()
    ).strip()


def _daily_company_match_score(stock_row, article):
    """Return a transparent direct-identity score; zero means no direct match."""
    searchable = _daily_article_search_text(article)
    identity_names = [
        str(value or "").strip().lower()
        for value in (
            stock_row.get("STOCK", ""),
            stock_row.get("COMPANY", ""),
            *str(stock_row.get("ALIASES", "")).split(",")
        )
        if str(value or "").strip()
    ]

    for name in identity_names:
        normalised = re.sub(r"[^a-z0-9]+", " ", name).strip()
        if normalised and re.search(
            r"\b" + re.escape(normalised) + r"\b",
            searchable
        ):
            return 100

    code_parts = re.sub(
        r"[^a-z0-9]+", " ", str(stock_row.get("CODE", "")).lower()
    ).split()
    ticker = code_parts[-1] if code_parts else ""
    if ticker and len(ticker) >= 3 and re.search(
        r"\b" + re.escape(ticker) + r"\b",
        searchable
    ):
        # Reject code-only matches when exchange issuer metadata conflicts.
        if _exchange_issuer_conflicts(stock_row, article):
            logging.warning(
                "Rejected ticker match for %s: exchange issuer metadata conflicts with stock identity",
                stock_row.get("CODE", "")
            )
            return 0
        return 90

    generic_words = {
        "limited", "ltd", "industries", "industry", "company",
        "corporation", "corporate", "enterprises", "enterprise",
        "india", "indian", "group", "services", "service",
        "holdings", "holding", "private", "public"
    }
    distinctive_terms = {
        word
        for name in identity_names
        for word in re.sub(r"[^a-z0-9]+", " ", name).split()
        if len(word) >= 5 and word not in generic_words
    }
    matched_terms = {
        term for term in distinctive_terms
        if re.search(r"\b" + re.escape(term) + r"\b", searchable)
    }
    return 70 if len(matched_terms) >= 2 else 0


def _daily_has_company_identity(stock_row, article):
    """Identify direct company, stock-name, alias or ticker references."""
    return _daily_company_match_score(stock_row, article) > 0

    identity_names = [
        str(value or "").strip().lower()
        for value in (
            stock_row.get("STOCK", ""),
            stock_row.get("COMPANY", ""),
            *str(stock_row.get("ALIASES", "")).split(",")
        )
        if str(value or "").strip()
    ]

    for name in identity_names:
        normalised = re.sub(r"[^a-z0-9]+", " ", name).strip()
        if normalised and re.search(
            r"\b" + re.escape(normalised) + r"\b",
            searchable
        ):
            return True

    code_parts = re.sub(
        r"[^a-z0-9]+", " ", str(stock_row.get("CODE", "")).lower()
    ).split()
    ticker = code_parts[-1] if code_parts else ""

    if ticker and len(ticker) >= 3 and re.search(
        r"\b" + re.escape(ticker) + r"\b",
        searchable
    ):
        return True

    generic_words = {
        "limited", "ltd", "industries", "industry", "company",
        "corporation", "corporate", "enterprises", "enterprise",
        "india", "indian", "group", "services", "service",
        "holdings", "holding", "private", "public"
    }
    distinctive_terms = {
        word
        for name in identity_names
        for word in re.sub(r"[^a-z0-9]+", " ", name).split()
        if len(word) >= 5 and word not in generic_words
    }

    matched_terms = {
        term for term in distinctive_terms
        if re.search(r"\b" + re.escape(term) + r"\b", searchable)
    }

    return len(matched_terms) >= 2


def _daily_has_sector_match(stock_row, article):
    """Match the most specific sector/industry or a tagged official policy sector."""
    sector_parts = [
        re.sub(r"[^a-z0-9]+", " ", part.lower()).strip()
        for part in re.split(r"[-,/|]", str(stock_row.get("Sector", "") or ""))
        if part.strip()
    ]
    industry = re.sub(r"[^a-z0-9]+", " ", str(stock_row.get("Industry", "") or "").lower()).strip()
    stock_terms = {
        term for term in ([sector_parts[-1]] if sector_parts else []) + ([industry] if industry else [])
        if len(term) >= 4
    }
    if not stock_terms:
        return False

    def normalise_tag(value):
        term = re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()
        aliases = {
            "banks": "banking", "bank": "banking",
            "nbfcs": "nbfc", "non banking financial companies": "nbfc",
            "mutual fund": "capital markets", "securities market": "capital markets",
            "renewable": "renewable energy", "renewables": "renewable energy", "pharma": "pharmaceuticals",
            "auto": "automobiles", "it services": "information technology",
        }
        return aliases.get(term, term)

    normalized_stock_terms = {normalise_tag(term) for term in stock_terms}
    article_hints = {
        normalise_tag(tag) for tag in article.get("sector_hint_tags", []) or []
    }
    if normalized_stock_terms.intersection(article_hints):
        return True

    # Preserve the existing deterministic text match for non-government feeds.
    specific_sector = sector_parts[-1] if sector_parts else ""
    searchable = _daily_article_search_text(article)
    return bool(
        specific_sector
        and len(specific_sector) >= 4
        and re.search(r"\b" + re.escape(specific_sector) + r"\b", searchable)
    )


DAILY_MARKET_CONTEXT_TERMS = (
    "reserve bank of india",
    "rbi",
    "repo rate",
    "monetary policy",
    "policy rate",
    "interest rate decision",
    "inflation",
    "consumer price index",
    "wholesale price index",
    "cpi",
    "wpi",
    "gross domestic product",
    "gdp",
    "fiscal deficit",
    "union budget",
    "interim budget",
    "government policy",
    "government spending",
    "gst",
    "sebi",
    "securities and exchange board",
    "supreme court",
    "high court",
    "nclt",
    "nclat",
    "rupee",
    "inr",
    "currency",
    "bond yield",
    "government bond",
    "foreign institutional investor",
    "foreign portfolio investor",
    "fii",
    "fpi",
    "dii",
    "crude oil",
    "brent crude",
    "opec",
    "import duty",
    "export duty",
    "customs duty",
    "trade tariff",
    "tariffs",
    "trade war",
    "geopolitical",
    "sanctions",
    "military conflict",
    "armed conflict",
    "earthquake",
    "cyclone",
    "flood",
    "drought",
    "pandemic",
    "extreme weather",
    "market wide",
    "market-wide",
    "nifty",
    "sensex",
    "systemic liquidity",
    "banking system liquidity"
)


def _daily_has_market_context(article):
    """Detect broad Indian macro, regulatory or systemic market events."""
    searchable = _daily_article_search_text(article)

    for term in DAILY_MARKET_CONTEXT_TERMS:
        normalised_term = re.sub(r"[^a-z0-9]+", " ", term.lower()).strip()
        if normalised_term and re.search(
            r"\b" + re.escape(normalised_term) + r"\b",
            searchable
        ):
            return True

    return False


def get_daily_stock_news(stock_row, daily_news):
    """Select daily company, specific-sector and broad-market context news."""

    if is_excluded_from_news(stock_row):
        return []

    direct_matches = []
    sector_matches = []
    market_matches = []

    for article in daily_news:
        direct_score = _daily_company_match_score(stock_row, article)
        if direct_score:
            direct_matches.append({
                **article,
                "daily_relevance": "DIRECT_COMPANY",
                "daily_relevance_score": direct_score,
                "daily_relevance_reason": (
                    "Direct company, stock, alias, ticker or distinctive-name match."
                )
            })
        elif _daily_has_sector_match(stock_row, article):
            sector_matches.append({
                **article,
                "daily_relevance": "RELATED_SECTOR",
                "daily_relevance_score": 45,
                "daily_relevance_reason": (
                    "The article refers to the stock's specific sector "
                    "or sub-sector; it is context, not company-specific evidence."
                )
            })
        elif _daily_has_market_context(article):
            market_matches.append({
                **article,
                "daily_relevance": "MARKET_WIDE",
                "daily_relevance_score": 25,
                "daily_relevance_reason": (
                    "The article appears to concern a broad macroeconomic, "
                    "regulatory, geopolitical or systemic market event."
                )
            })

    # Keep a balanced, bounded context pack for each stock:
    # up to 4 direct, 2 specific-sector and 2 market-wide articles.
    selected = (
        direct_matches[:4]
        + sector_matches[:2]
        + market_matches[:2]
    )

    # Fill any unused places, retaining direct-news priority.
    if len(selected) < 8:
        selected.extend(direct_matches[4:8 - len(selected)])
    if len(selected) < 8:
        selected.extend(sector_matches[2:2 + (8 - len(selected))])
    if len(selected) < 8:
        selected.extend(market_matches[2:2 + (8 - len(selected))])

    logging.info(
        "Daily batch news match: %s (%s) — direct=%s, sector=%s, market-wide=%s, selected=%s",
        stock_row.get("STOCK", "Unknown"),
        stock_row.get("CODE", ""),
        len(direct_matches),
        len(sector_matches),
        len(market_matches),
        len(selected)
    )

    return selected


def create_news_fingerprint(news_items):
    """Create a stable fingerprint from a stock's matched news URLs."""

    urls = sorted({
        str(item.get("link", "")).strip()
        for item in news_items
        if str(item.get("link", "")).strip()
    })

    if not urls:
        return ""

    fingerprint_source = "\n".join(urls)

    return hashlib.sha256(
        fingerprint_source.encode("utf-8")
    ).hexdigest()


def has_new_weekly_decline_crossing(current_change, previous_change, previous_date, run_date, threshold=-20.0, lookback_days=7):
    """True only for a fresh <=threshold reading without a recent prior breach."""
    current = parse_percentage(current_change)
    previous = parse_percentage(previous_change)
    if current is None or current > float(threshold):
        return False
    prior_day = _normalise_daily_log_date(previous_date)
    run_day = _normalise_daily_log_date(run_date)
    if not prior_day or not run_day or previous is None:
        return True
    try:
        age_days = (datetime.strptime(run_day, "%Y-%m-%d").date() - datetime.strptime(prior_day, "%Y-%m-%d").date()).days
    except ValueError:
        return True
    return not (0 <= age_days <= int(lookback_days) and previous <= float(threshold))


def should_retry_mainwatchlist_priority(
    previous_record,
    run_date,
    outbox_record=None,
    lookback_days=7
):
    """Retry an unfinished priority event using its original crossing evidence."""
    previous_record = previous_record or {}
    if str(previous_record.get("priority", "")).strip().upper() != "PRIORITY":
        return False

    status = str(previous_record.get("status", "")).strip().upper()
    current_day = _normalise_daily_log_date(run_date)
    if not current_day:
        return False

    if status == "ALERT_PENDING":
        # ALERT_PENDING may represent a Telegram request that succeeded before
        # the daily log update failed. Retry only when the durable outbox proves
        # the original event exists; never create a new row for legacy pending.
        if not isinstance(outbox_record, dict):
            return False
        original_crossing = parse_percentage(outbox_record.get("eventValue"))
        previous_day = _normalise_daily_log_date(outbox_record.get("eventDate"))
        if original_crossing is None or original_crossing > -20.0:
            return False
        if not previous_day:
            return False
        try:
            age_days = (
                datetime.strptime(current_day, "%Y-%m-%d").date()
                - datetime.strptime(previous_day, "%Y-%m-%d").date()
            ).days
        except ValueError:
            return False
        return 0 <= age_days <= int(lookback_days)

    if status not in {"ERROR", "ANALYSED"}:
        return False

    # ERROR/ANALYSED records have not reached the pre-send ALERT_PENDING
    # transition, so creating their first outbox record is safe.
    original_crossing = parse_percentage(previous_record.get("weeklyChange"))
    if original_crossing is None or original_crossing > -20.0:
        return False
    previous_day = _normalise_daily_log_date(previous_record.get("runDate"))
    if not previous_day:
        return False
    try:
        age_days = (
            datetime.strptime(current_day, "%Y-%m-%d").date()
            - datetime.strptime(previous_day, "%Y-%m-%d").date()
        ).days
    except ValueError:
        return False
    return 0 < age_days <= int(lookback_days)


def enrich_mainwatchlist_news_with_tavily(stocks, daily_news):
    """Search only fresh weekly -20% priority events, never normal rotation stocks."""
    explanations = {}
    if not os.getenv("TAVILY_API_KEY") or not stocks:
        return daily_news, explanations

    # A two-credit Advanced Search is charged per trigger, not per crossed
    # threshold. The existing 30-search daily guard is now expressed in credits.
    max_searches = MAINWATCHLIST_TAVILY_DAILY_CREDIT_LIMIT // TAVILY_ADVANCED_SEARCH_CREDITS
    priority_stocks = [
        stock for stock in stocks
        if bool(stock.get("_fresh_weekly_crossing", False))
    ]
    seen_urls = {
        canonicalize_news_url(str(article.get("link", "")))
        for article in daily_news
        if str(article.get("link", "")).strip()
    }
    searched = 0
    added = 0

    for stock in priority_stocks:
        if searched >= max_searches:
            logging.warning(
                "MainWatchlist Tavily daily burst cap reached; %s priority "
                "trigger(s) remain without Tavily enrichment.",
                len(priority_stocks) - searched
            )
            break
        code = str(stock.get("CODE", "")).strip()
        name = str(stock.get("STOCK", code)).strip()
        if not code:
            continue

        search_result = search_tavily_stock_news(
            stock_name=name,
            stock_code=code,
            company_name=str(stock.get("COMPANY", "")).strip(),
            aliases=str(stock.get("ALIASES", "")).strip(),
            purpose="mainwatchlist_daily",
            time_range="week",
            movement_change=stock.get("_priority_crossing_value"),
            movement_window="week",
            return_answer=True,
        )
        searched += 1
        explanations[code] = format_tavily_trigger_summary(search_result)
        results = search_result.get("articles", [])
        if _news_provider_is_disabled("Tavily"):
            break

        for article in results:
            if not is_within_news_window(article, hours=48):
                continue
            url = str(article.get("link", "")).strip()
            canonical = canonicalize_news_url(url)
            if not url or not canonical or canonical in seen_urls:
                continue
            seen_urls.add(canonical)
            article_copy = dict(article)
            article_copy["provider"] = "Tavily"
            article_copy["breaking_news"] = False
            daily_news.append(article_copy)
            added += 1

    logging.info(
        "MainWatchlist trigger-only Tavily searches completed: priority_triggers=%s "
        "searched=%s daily_max=%s new_recent_articles=%s; normal rotation uses "
        "no Tavily credits.",
        len(priority_stocks), searched, max_searches, added
    )
    return daily_news, explanations


def run_daily_mainwatchlist_batch():
    """Update every MainWatchlist stock daily; Telegram only on a -20% weekly crossing."""

    run_date = datetime.now(IST).strftime("%Y-%m-%d")
    logging.info("Starting daily MainWatchlist batch: %s", run_date)

    spreadsheet = connect_to_spreadsheet()
    all_stocks = prioritise_main_watchlist_stocks(
        get_main_watchlist_stocks(spreadsheet)
    )
    daily_news = collect_daily_batch_news(all_stocks)

    # Hold all MainWatchlist stock-specific analysis and priority Telegram
    # handling until after market hours, regardless of how early collection
    # finishes or whether an optional news provider is unavailable.
    wait_until_mainwatchlist_ai_start()

    # News collection is intentionally long-paced to use the free-tier daily
    # NewsData allowance. Refresh the MainWatchlist snapshot after collection
    # so weekly -20% crossings, price context and the AI priority queue use
    # post-market values rather than the pre-collection snapshot.
    all_stocks = prioritise_main_watchlist_stocks(
        get_main_watchlist_stocks(spreadsheet)
    )
    logging.info(
        "Refreshed MainWatchlist snapshot after news collection: %s stocks.",
        len(all_stocks)
    )

    # Reuse existing sheet data. Daily_Batch_Log is the per-stock daily record;
    # News_History archives evidence; Volume_History enriches priority alerts.
    progress_records = get_all_daily_batch_progress(spreadsheet)
    prior_records = [
        row for row in progress_records
        if _normalise_daily_log_date(row.get("runDate")) < run_date
    ]
    previous_by_code = {
        str(row.get("stockCode", "")).strip(): row
        for row in get_latest_daily_batch_progress(records=prior_records)
    }
    today_by_code = {
        str(row.get("stockCode", "")).strip(): row
        for row in get_daily_batch_progress(run_date, records=progress_records)
    }

    # The outbox retains the original crossing date/value when a pending alert
    # is retried on later days. A missing outbox row for a legacy ALERT_PENDING
    # record is deliberately not recreated, because its prior delivery may be
    # ambiguous and a blind resend could duplicate a Telegram message.
    try:
        mainwatchlist_outbox_records = get_mainwatchlist_outbox_records(run_date)
    except Exception as error:
        logging.warning(
            "Could not read MainWatchlist Telegram outbox retry records; "
            "legacy ALERT_PENDING rows will not be retried: %s",
            error
        )
        mainwatchlist_outbox_records = []
    outbox_by_code = {}
    for outbox_record in mainwatchlist_outbox_records:
        outbox_code = str(outbox_record.get("stockCode", "")).strip()
        outbox_date = _normalise_daily_log_date(outbox_record.get("eventDate"))
        if not outbox_code or not outbox_date:
            continue
        existing_outbox = outbox_by_code.get(outbox_code)
        existing_outbox_date = (
            _normalise_daily_log_date(existing_outbox.get("eventDate"))
            if existing_outbox else ""
        )
        if not existing_outbox or outbox_date > existing_outbox_date:
            outbox_by_code[outbox_code] = outbox_record

    # Check the weekly threshold across the full universe before any AI call.
    # Fresh crossings and eligible retries are selected first. The normal
    # rotation follows, with a dynamic quota that covers the whole universe
    # within fourteen calendar days.
    fresh_crossing_count = 0
    for stock in all_stocks:
        code = str(stock.get("CODE", "")).strip()
        previous = previous_by_code.get(code, {})
        previous_status = str(previous.get("status", "")).strip().upper()
        outbox_record = outbox_by_code.get(code)
        today_record = today_by_code.get(code, {})
        legacy_pending_without_outbox = (
            (
                previous_status == "ALERT_PENDING" or
                str(today_record.get("status", "")).strip().upper() == "ALERT_PENDING"
            )
            and not outbox_record
        )
        fresh_crossing = has_new_weekly_decline_crossing(
            stock.get("Weekly % Change"),
            previous.get("weeklyChange"),
            previous.get("runDate"),
            run_date,
            threshold=-20.0,
            lookback_days=7
        )
        if legacy_pending_without_outbox:
            fresh_crossing = False
        # ERROR/ANALYSED retries are safe to create because they never reached
        # the pre-send ALERT_PENDING state. ALERT_PENDING retries require the
        # existing durable outbox record and retain its original event key.
        retry_record = (
            today_record
            if str(today_record.get("status", "")).strip().upper() == "ALERT_PENDING"
            else previous
        )
        retry_status = str(retry_record.get("status", "")).strip().upper()
        retry_priority = (
            not fresh_crossing
            and not legacy_pending_without_outbox
            and should_retry_mainwatchlist_priority(
                retry_record, run_date, outbox_record=outbox_record
            )
        )
        stock["_fresh_weekly_crossing"] = fresh_crossing or retry_priority
        stock["_retry_priority"] = retry_priority
        stock["_outbox_record"] = outbox_record
        stock["_legacy_pending_without_outbox"] = legacy_pending_without_outbox
        if fresh_crossing:
            crossing_value = parse_percentage(stock.get("Weekly % Change"))
            crossing_date = run_date
            allow_outbox_create = True
            tavily_eligible = not bool(today_by_code.get(code, {}).get("analysis"))
        elif retry_priority and retry_status == "ALERT_PENDING":
            crossing_value = parse_percentage(outbox_record.get("eventValue"))
            crossing_date = _normalise_daily_log_date(outbox_record.get("eventDate"))
            allow_outbox_create = False
            tavily_eligible = False
        elif retry_priority:
            crossing_value = parse_percentage(previous.get("weeklyChange"))
            crossing_date = _normalise_daily_log_date(previous.get("runDate"))
            allow_outbox_create = True
            tavily_eligible = not bool(previous.get("analysis"))
        else:
            crossing_value = None
            crossing_date = ""
            allow_outbox_create = False
            tavily_eligible = False

        stock["_priority_crossing_value"] = crossing_value
        stock["_priority_crossing_date"] = crossing_date
        stock["_allow_outbox_create"] = allow_outbox_create
        stock["_tavily_eligible"] = tavily_eligible
        if stock["_fresh_weekly_crossing"]:
            fresh_crossing_count += 1

    normal_batch_size = calculate_mainwatchlist_daily_batch_size(
        len(all_stocks), MAINWATCHLIST_ROTATION_DAYS
    )
    stocks = select_mainwatchlist_batch(
        all_stocks,
        run_date,
        progress_records,
        max_normal_stocks=normal_batch_size
    )
    normal_selected_count = max(0, len(stocks) - fresh_crossing_count)
    logging.info(
        "MainWatchlist AI queue: priority fresh -20%% crossings/retries=%s first; "
        "normal daily rotation=%s (dynamic quota=%s; universe=%s; target cycle=%s days).",
        fresh_crossing_count,
        normal_selected_count,
        normal_batch_size,
        len(all_stocks),
        MAINWATCHLIST_ROTATION_DAYS
    )

    # Do not repeat a Tavily search for a trigger whose Telegram delivery is
    # already confirmed or awaiting reconciliation on this run date.
    tavily_eligible_stocks = [
        stock for stock in stocks
        if bool(stock.get("_tavily_eligible", False))
        and today_by_code.get(str(stock.get("CODE", "")).strip(), {}).get("status")
        not in ("TELEGRAM_SENT", "ALERT_PENDING")
    ]
    # Tavily Advanced Search is reserved exclusively for fresh weekly
    # -20% crossings and their eligible completion retries; normal rotation
    # stocks never spend this trigger-only allocation.
    daily_news, tavily_explanations = enrich_mainwatchlist_news_with_tavily(
        tavily_eligible_stocks, daily_news
    )

    volume_rows = spreadsheet.worksheet(VOLUME_TAB).get_all_values()
    # News_History is an archive; sentiment inference is not run over the
    # full MainWatchlist news universe in this batch.

    # Archive matched news for the full MainWatchlist independently of AI.
    # Only the priority queue below is allowed to invoke stock-specific AI.
    articles_to_archive = {}
    matched_news_by_code = {}
    for archive_stock in all_stocks:
        archive_code = str(archive_stock.get("CODE", "")).strip()
        archive_name = str(archive_stock.get("STOCK", archive_code)).strip()
        archive_company = str(archive_stock.get("COMPANY", "")).strip()
        if not archive_code:
            continue
        matched_items = get_daily_stock_news(archive_stock, daily_news)
        matched_news_by_code[archive_code] = matched_items
        for article in matched_items:
            article_url = str(article.get("link", "")).strip()
            if not article_url.startswith(("https://", "http://")):
                continue
            if article_url not in articles_to_archive:
                articles_to_archive[article_url] = {
                    **article,
                    "matched_stock_codes": set(),
                    "matched_stock_names": set(),
                    "relevance_score": int(article.get("daily_relevance_score", 0)),
                    "alert_status": "MATCHED"
                }
            else:
                articles_to_archive[article_url]["relevance_score"] = max(
                    int(articles_to_archive[article_url].get("relevance_score", 0)),
                    int(article.get("daily_relevance_score", 0))
                )
            articles_to_archive[article_url]["matched_stock_codes"].add(archive_code)
            if archive_name:
                articles_to_archive[article_url]["matched_stock_names"].add(archive_name)
            if archive_company:
                articles_to_archive[article_url]["matched_stock_names"].add(archive_company)

    # Archive the complete matched-news set in batches of at most 100 articles.
    # Watchlist alert archiving continues to use the established single-row route.
    archive_rows = []
    for article in articles_to_archive.values():
        article["matched_stock_codes"] = ", ".join(sorted(article["matched_stock_codes"]))
        article["matched_stock_names"] = ", ".join(sorted(article["matched_stock_names"]))
        archive_rows.append(article)

    try:
        archive_result = record_news_articles_batch(archive_rows, chunk_size=100)
        logging.info(
            "MainWatchlist News_History bulk archive: submitted=%s appended=%s merged=%s rejected=%s success=%s",
            archive_result.get("submitted", 0),
            archive_result.get("appended", 0),
            archive_result.get("merged", 0),
            archive_result.get("rejected", 0),
            archive_result.get("success", False),
        )
    except Exception as error:
        logging.exception(
            "MainWatchlist bulk News_History archive failed; %s article(s) may need replay: %s",
            len(archive_rows), error
        )

        # Preserve the article archive without running broad sentiment AI.
        # Provider quota is reserved for fresh-crossing stock analysis first,
        # followed by the selected fortnightly stock-analysis rotation.


    processed = 0
    skipped = 0
    sent = 0
    failed = 0

    for stock in stocks:
        code = str(stock.get("CODE", "")).strip()
        name = str(stock.get("STOCK", code)).strip()
        company = str(stock.get("COMPANY", "")).strip()
        aliases = str(stock.get("ALIASES", "")).strip()
        weekly_change = stock["_weekly_change_parsed"]
        is_fresh_priority = bool(stock.get("_fresh_weekly_crossing", False))
        priority = "PRIORITY" if is_fresh_priority else "NORMAL"

        if not code:
            continue

        crossed_weekly_threshold = is_fresh_priority

        today_record = today_by_code.get(code, {})
        previous_record = previous_by_code.get(code, {})
        if today_record.get("status") == "TELEGRAM_SENT":
            skipped += 1
            logging.info(
                "Skipping %s (%s): Telegram delivery is already confirmed.",
                name, code
            )
            continue
        if stock.get("_legacy_pending_without_outbox"):
            skipped += 1
            logging.warning(
                "Skipping %s (%s): legacy ALERT_PENDING has no outbox record; "
                "manual reconciliation is required to avoid a duplicate.",
                name, code
            )
            continue

        analysis_saved = False
        telegram_sent = False
        alert_pending = False
        telegram_sent_at = None
        fingerprint = ""
        try:
            # Reuse a saved analysis for same-day pending alerts and eligible
            # prior-day retries. A delivery retry must not spend AI quota again.
            reusable_record = (
                today_record
                if today_record.get("analysis")
                else previous_record
                if stock.get("_retry_priority")
                else {}
            )
            if (
                reusable_record.get("status") in (
                    "ANALYSED", "UNCHANGED", "NO_RELEVANT_NEWS", "ALERT_PENDING"
                )
                and reusable_record.get("analysis")
            ):
                analysis = reusable_record["analysis"]
                fingerprint = str(reusable_record.get("newsFingerprint", "")).strip()
                analysis_saved = True
            else:
                matched_news = matched_news_by_code.get(code, [])
                fingerprint = create_news_fingerprint(matched_news)

                # This queue contains only fresh -20% crossings or eligible
                # retries. Always obtain a fresh stock-specific AI assessment.
                analysis = clean_stock_analysis_output(
                    analyze_weekly_stock_change(
                        name, code, company, aliases,
                        weekly_change, matched_news,
                        volume_metrics=calculate_volume_metrics(volume_rows, code),
                        sector=str(stock.get("Sector", "")).strip(),
                        daily_change=parse_percentage(stock.get("Change")),
                        market_snapshot=format_market_snapshot(
                            stock, parse_percentage(stock.get("Change"))
                        ),
                        external_catalyst_summary=tavily_explanations.get(code, "")
                    )
                )
                if not analysis or "AI analysis unavailable" in analysis:
                    raise RuntimeError("AI analysis failed")
                status = "ANALYSED" if matched_news else "NO_RELEVANT_NEWS"

                # Save a dated record for every stock, including those without news.
                save_daily_batch_progress(
                    run_date, code, name, weekly_change,
                    priority, status,
                    analysis=analysis,
                    news_fingerprint=fingerprint,
                    spreadsheet=spreadsheet
                )
                analysis_saved = True
                today_by_code[code] = {
                    "status": status,
                    "analysis": analysis,
                    "newsFingerprint": fingerprint
                }

            # MainWatchlist alerts require successful AI analysis. Persist
            # ALERT_PENDING before sending so a timeout cannot cause a blind
            # duplicate on the next workflow run.
            if crossed_weekly_threshold:
                save_daily_batch_progress(
                    run_date, code, name, weekly_change,
                    priority, "ALERT_PENDING",
                    analysis=analysis,
                    news_fingerprint=fingerprint,
                    spreadsheet=spreadsheet
                )
                alert_pending = True

                day_volume_change, average_multiple = calculate_volume_metrics(
                    volume_rows, code
                )
                latest_volume = get_latest_volume(volume_rows, code)
                daily_change = parse_percentage(stock.get("Change"))
                message = (
                    f"STOCK ALERT: {name}\n"
                    f"{format_market_snapshot(stock, daily_change)}\n"
                    f"Current weekly % change: {weekly_change:+.2f}%\n"
                    f"Original -20% crossing: "
                    f"{stock.get('_priority_crossing_value') if stock.get('_priority_crossing_value') is not None else weekly_change:.2f}% "
                    f"on {stock.get('_priority_crossing_date') or run_date}\n"
                )
                message += (
                    f"Volume vs Previous Session: {day_volume_change:+.1f}%\n"
                    if day_volume_change is not None
                    else "Volume vs Previous Session: Not available\n"
                )
                message += (
                    f"Volume vs 20-Day Average: {average_multiple:.2f}x\n"
                    if average_multiple is not None
                    else "Volume vs 20-Day Average: Not available\n"
                )
                message += (
                    f"Latest Volume: {latest_volume:,.0f}\n"
                    if latest_volume is not None
                    else "Latest Volume: Not available\n"
                )
                explanation = format_trigger_explanation(
                    tavily_explanations.get(code), analysis
                )
                message += f"\n{explanation}\n"

                crossing_date = (
                    stock.get("_priority_crossing_date") or run_date
                )
                delivery = send_telegram_message(
                    message,
                    alert_key=f"mainwatchlist|{crossing_date}|{code.upper()}",
                    source="MAINWATCHLIST",
                    stock_code=code,
                    event_date=crossing_date,
                    event_value=stock.get("_priority_crossing_value"),
                    levels=[],
                    allow_create=bool(stock.get("_allow_outbox_create", True))
                )
                telegram_sent = True
                sent_at_value = delivery.get("sent_at")
                try:
                    sent_at_parsed = (
                        datetime.fromisoformat(str(sent_at_value).replace("Z", "+00:00"))
                        if sent_at_value else datetime.now(IST)
                    )
                    telegram_sent_at = (
                        sent_at_parsed.astimezone(IST).isoformat()
                        if sent_at_parsed.tzinfo
                        else sent_at_parsed.replace(tzinfo=IST).isoformat()
                    )
                except (TypeError, ValueError):
                    telegram_sent_at = datetime.now(IST).isoformat()
                save_daily_batch_progress(
                    run_date, code, name, weekly_change,
                    priority, "TELEGRAM_SENT",
                    analysis=analysis,
                    telegram_sent_at=telegram_sent_at,
                    news_fingerprint=fingerprint,
                    spreadsheet=spreadsheet
                )
                if not delivery.get("already_sent"):
                    sent += 1
                logging.info(
                    "MainWatchlist priority alert confirmed for %s (%s): original crossing=%s%% on %s; current weekly change=%.2f%%; already_sent=%s",
                    name, code,
                    stock.get("_priority_crossing_value"),
                    stock.get("_priority_crossing_date"),
                    weekly_change,
                    delivery.get("already_sent", False)
                )
            else:
                logging.info(
                    "MainWatchlist processed without Telegram: %s (%s), weekly change=%.2f%%",
                    name, code, weekly_change
                )

            processed += 1

        except Exception as error:
            failed += 1
            logging.exception("Daily MainWatchlist processing failed for %s (%s)", name, code)
            failure_status = (
                "TELEGRAM_SENT" if telegram_sent
                else "ALERT_PENDING" if alert_pending
                else "ANALYSED" if analysis_saved
                else "ERROR"
            )
            try:
                save_daily_batch_progress(
                    run_date, code, name, weekly_change,
                    priority, failure_status,
                    telegram_sent_at=telegram_sent_at,
                    error=str(error),
                    spreadsheet=spreadsheet
                )
            except Exception:
                logging.exception("Could not save failure status for %s (%s)", name, code)

    logging.info(
        "Daily MainWatchlist batch finished. Processed=%s Skipped=%s Telegram sent=%s Failed=%s",
        processed, skipped, sent, failed
    )


# --------------------------------------------------
# Main alert engine
# --------------------------------------------------

def is_market_hours(now=None):
    """Return True Monday-Friday, 09:00-15:30 IST (no exchange holiday lookup)."""
    current = now or datetime.now(IST)
    if current.tzinfo is None:
        current = current.replace(tzinfo=IST)
    current = current.astimezone(IST)

    if current.weekday() >= 5:
        return False

    minutes_since_midnight = current.hour * 60 + current.minute
    return 9 * 60 <= minutes_since_midnight < 15 * 60 + 30


def run_watchlist_monitor():
    now_ist = datetime.now(IST)
    if not is_market_hours(now_ist):
        logging.info(
            "Skipping frequent Watchlist monitor outside market hours or on weekend. "
            "Current IST time: %s",
            now_ist.isoformat()
        )
        return

    logging.info("Starting Indian Stock Intelligence Agent")
    if DAILY_BATCH_RUN:
        logging.info("RUN MODE: Daily MainWatchlist batch")
    else:
        logging.info("RUN MODE: Frequent filtered Watchlist monitor")
        
    spreadsheet = connect_to_spreadsheet()

    mainwatchlist_lookup = load_mainwatchlist_lookup(spreadsheet)
    watchlist = enrich_stocks_from_mainwatchlist(
        spreadsheet.worksheet(WATCHLIST_TAB).get_all_records(),
        mainwatchlist_lookup
    )

    
    volume_rows = spreadsheet.worksheet(
        VOLUME_TAB
    ).get_all_values()

    alert_rows = spreadsheet.worksheet(
        ALERT_LOG_TAB
    ).get_all_values()

    news_history_rows = spreadsheet.worksheet(
        "News_History"
    ).get_all_values()
    
    analysed_article_urls = {
        str(row[4]).strip()
        for row in news_history_rows[1:]
        if (
            len(row) >= 13
            and str(row[4]).strip()
            and str(row[10]).strip()
            and str(row[11]).strip()
            and str(row[12]).strip()
        )
    }
    
    today, already_sent = read_existing_alerts(alert_rows)

    logging.info(
        "Existing alert records for today: %s",
        len(already_sent)
    )
    if already_sent:
        logging.info(
            "Already-recorded stock/threshold pairs today: %s",
            sorted(already_sent)
        )

    logging.info(
        "Read %s watchlist rows and %s volume rows",
        len(watchlist),
        max(0, len(volume_rows) - 1)
    )

    
    alerts_sent = 0
    pending_ai_updates = []

    # Collect broad RSS news on every scheduled run.
    # Marketaux is intentionally excluded here to protect its free quota.
    alert_news = []

    news_collectors = [
        collect_google_news_rss,
        collect_exchange_rss,
        collect_media_rss
        
    ]

    for collector in news_collectors:
        try:
            collected = collector()
            recent_news = [
                article for article in collected
                if is_within_news_window(
                    article,
                    hours=WATCHLIST_NEWS_LOOKBACK_HOURS
                )
            ]
            alert_news.extend(recent_news)

            logging.info(
                "%s: %s articles collected, %s within %s days",
                collector.__name__,
                len(collected),
                len(recent_news),
                WATCHLIST_NEWS_LOOKBACK_HOURS // 24
            )
                        
            if collector.__name__ == "collect_google_news_rss":
                for index, article in enumerate(collected[:60], start=1):
                    logging.info(
                        "GOOGLE NEWS %02d | %s",
                        index,
                        article.get("title", "No title")
                    )
        except Exception as error:
            logging.warning(
                "%s failed: %s",
                collector.__name__,
                error
            )

    
    # Match collected news only against the filtered Watchlist.
    matched_stock_count = 0
    matched_article_count = 0
    articles_to_archive = {}

    for stock_row in watchlist:   
        if is_excluded_from_news(stock_row):
            continue

        matched_articles = match_news_to_stock(
            stock_row,
            alert_news
        )

        if matched_articles:
            matched_stock_count += 1
            matched_article_count += len(matched_articles)

            stock_code = str(stock_row.get("CODE", "")).strip()
            stock_name = str(stock_row.get("STOCK", "")).strip()
            company_name = str(stock_row.get("COMPANY", "")).strip()

            logging.info(
                "News matched: %s (%s) - %s articles",
                stock_name,
                stock_code,
                len(matched_articles)
            )

            for relevance_score, article in matched_articles:
                article_url = str(article.get("link", "")).strip()

                if not article_url.startswith(("https://", "http://")):
                    continue

                if article_url not in articles_to_archive:
                    articles_to_archive[article_url] = {
                        **article,
                        "matched_stock_codes": set(),
                        "matched_stock_names": set(),
                        "relevance_score": relevance_score,
                        "alert_status": "MATCHED"
                    }
                else:
                    articles_to_archive[article_url]["relevance_score"] = max(
                        articles_to_archive[article_url]["relevance_score"],
                        relevance_score
                    )
                
                if stock_code:
                    articles_to_archive[article_url][
                        "matched_stock_codes"
                    ].add(stock_code)

                if stock_name:
                    articles_to_archive[article_url][
                        "matched_stock_names"
                    ].add(stock_name)

                if company_name:
                    articles_to_archive[article_url][
                        "matched_stock_names"
                    ].add(company_name)

    for article in articles_to_archive.values():
        article["matched_stock_codes"] = ", ".join(
            sorted(article["matched_stock_codes"])
        )
        article["matched_stock_names"] = ", ".join(
            sorted(article["matched_stock_names"])
        )
    
        try:
            record_news_article(article)
        except Exception as error:
            logging.warning(
                "Could not archive article '%s': %s",
                article.get("title", "Unknown"),
                error
            )
            continue
        
        article_url = str(article.get("link", "")).strip()
        
        if article_url and article_url not in analysed_article_urls:
            try:
                sentiment, sentiment_score = analyze_news_sentiment(article)
                record_news_sentiment(
                    article,
                    sentiment,
                    sentiment_score
                )
                analysed_article_urls.add(article_url)

            except Exception as error:
                logging.warning(
                    "Could not analyse sentiment for '%s': %s",
                    article.get("title", "Unknown"),
                    error
                )
        
    logging.info(
        "News scan completed: %s articles collected; "
        "%s stocks matched; %s stock-article matches",
        len(alert_news),
        matched_stock_count,
        matched_article_count
    )

    
    for stock_row in watchlist:
        stock = str(stock_row.get("CODE", "")).strip()
        stock_name = str(stock_row.get("STOCK", stock)).strip()

        if not stock:
            continue

        raw_price_change = stock_row.get("Change")
        price_change = parse_percentage(raw_price_change)

        if price_change is None:
            logging.warning(
                "Watchlist threshold check: %s (%s) has an invalid Change value: %r",
                stock_name,
                stock,
                raw_price_change
            )
            continue

        # Find all newly breached thresholds.
        already_recorded_levels = [
            level for _, level in THRESHOLDS
            if (stock, level) in already_sent
        ]
        new_levels = [
            (threshold, level)
            for threshold, level in THRESHOLDS
            if price_change <= threshold
            and (stock, level) not in already_sent
        ]

        logging.info(
            "Watchlist threshold check: stock=%s (%s), Change raw=%r, parsed=%.2f%%, "
            "already_recorded=%s, new_thresholds=%s",
            stock_name,
            stock,
            raw_price_change,
            price_change,
            already_recorded_levels,
            [level for _, level in new_levels]
        )

        if not new_levels:
            logging.info(
                "No new Telegram alert for %s (%s): no threshold newly crossed.",
                stock_name,
                stock
            )
            continue

        # One Advanced Tavily Search per newly triggered stock event, even
        # when multiple thresholds are crossed in the same monitoring run.
        # All Watchlist levels (-2%, -5%, -10%) receive the same explanation.
        tavily_result = search_tavily_stock_news(
            stock_name=stock_name,
            stock_code=stock,
            company_name=str(
                stock_row.get("COMPANY", "")
            ).strip(),
            aliases=str(
                stock_row.get("ALIASES", "")
            ).strip(),
            purpose="watchlist_alert",
            time_range="week",
            movement_change=price_change,
            movement_window="day",
            return_answer=True,
        )
        tavily_news = tavily_result.get("articles", [])
        tavily_summary = format_tavily_trigger_summary(tavily_result)

        # Send one consolidated message if several levels
        # were crossed between scheduled scans.
        breached_levels = [
            level for _, level in new_levels
        ]

        day_volume_change, average_multiple = (
            calculate_volume_metrics(volume_rows, stock)
        )
        latest_volume = get_latest_volume(volume_rows, stock)

        company_name = str(
            stock_row.get("COMPANY", "")
        ).strip()

        aliases = str(
            stock_row.get("ALIASES", "")
        ).strip()

        # Deliver the price alert immediately. AI analysis is optional
        # enrichment and runs only after the notification is confirmed.
        message = (
            f"STOCK ALERT: {stock_name}\n"
            f"{format_market_snapshot(stock_row, price_change)}\n"
            f"New Threshold(s) Crossed: {', '.join(breached_levels)}\n"
        )

        if day_volume_change is not None:
            message += f"Volume vs Previous Session: {day_volume_change:+.1f}%\n"
        else:
            message += "Volume vs Previous Session: Not available\n"

        if average_multiple is not None:
            message += f"Volume vs 20-Day Average: {average_multiple:.2f}x\n"
        else:
            message += "Volume vs 20-Day Average: Not available\n"

        message += (
            f"Latest Volume: {latest_volume:,.0f}\n"
            if latest_volume is not None
            else "Latest Volume: Not available\n"
        )

        explanation_placeholder = (
            "Analysis pending. The alert is based on the detected price movement."
        )
        message += f"\n{explanation_placeholder}\n"

        try:
            delivery = send_telegram_message(
                message,
                alert_key=f"watchlist|{today}|{stock.upper()}",
                source="WATCHLIST",
                stock_code=stock,
                event_date=today,
                event_value=price_change,
                levels=[level for _, level in new_levels],
                allow_create=True
            )
            telegram_message_id = delivery["message_id"]
        except Exception:
            logging.exception(
                "Telegram outbox delivery failed or requires reconciliation for %s (%s); "
                "no blind resend will be attempted.",
                stock_name,
                stock
            )
            continue

        if not delivery.get("already_sent"):
            alerts_sent += 1
        logging.info(
            "Telegram delivery confirmed for %s (%s) at %.2f%%; already_sent=%s",
            stock_name,
            stock,
            price_change,
            delivery.get("already_sent", False)
        )

        # Reconcile every threshold known to have been delivered by the outbox,
        # including levels whose Alert_Log write may have failed on an earlier run.
        for level in delivery.get("delivered_levels", []):
            try:
                record_alert(
                    today,
                    stock,
                    level,
                    price_change
                )
                already_sent.add((stock, level))
            except Exception:
                logging.exception(
                    "Telegram was delivered for %s (%s), but Alert_Log "
                    "recording failed for threshold %s.",
                    stock_name,
                    stock,
                    level
                )

        pending_ai_updates.append({
            "message_id": telegram_message_id,
            "message": message,
            "explanation_placeholder": explanation_placeholder,
            "tavily_summary": tavily_summary,
            "stock_row": dict(stock_row),
            "stock_name": stock_name,
            "stock": stock,
            "company_name": company_name,
            "aliases": aliases,
            "sector": str(stock_row.get("Sector", "")).strip(),
            "weekly_change": parse_percentage(stock_row.get("Weekly % Change")),
            "price_change": price_change,
            "volume_metrics": {
                "day_volume_change": day_volume_change,
                "average_multiple": average_multiple
            },
            "news_items": select_watchlist_context(
                stock_row, (alert_news or []) + tavily_news
            )
        })

    # All eligible price alerts have now been sent. Enrich them with AI
    # independently; a slow or failed provider cannot block any alert.
    for alert in pending_ai_updates:
        try:
            drop_analysis = analyze_stock_drop(
                alert["stock_name"],
                alert["stock"],
                alert["company_name"],
                alert["aliases"],
                alert["price_change"],
                alert["news_items"],
                include_watchlist_context=True,
                volume_metrics=alert["volume_metrics"],
                sector=alert["sector"],
                weekly_change=alert["weekly_change"],
                market_snapshot=format_market_snapshot(
                    alert["stock_row"], alert["price_change"]
                ),
                external_catalyst_summary=alert.get("tavily_summary", "")
            )
        except Exception:
            logging.exception(
                "AI analysis raised an unexpected error for %s (%s); "
                "the delivered Telegram alert will remain valid.",
                alert["stock_name"],
                alert["stock"]
            )
            drop_analysis = (
                "AI analysis unavailable. The alert is based on the "
                "Watchlist threshold; no cause has been verified."
            )

        combined_explanation = format_trigger_explanation(
            alert.get("tavily_summary", ""), drop_analysis
        )
        update_watchlist_alert_with_analysis(
            alert["message_id"],
            alert["message"],
            alert["explanation_placeholder"],
            combined_explanation,
            alert["stock_name"],
            alert["stock"]
        )


    logging.info(
        "Agent completed. Notifications sent: %s",
        alerts_sent
    )


def main():
    logging.info("Starting Indian Stock Intelligence Agent")
    AI_PROVIDER_USAGE.clear()
    NEWS_PROVIDER_USAGE.clear()
    NEWS_PROVIDER_DISABLED.clear()

    try:
        if DAILY_BATCH_RUN:
            logging.info("RUN MODE: Daily MainWatchlist batch")
            run_daily_mainwatchlist_batch()
            return

        logging.info("RUN MODE: Frequent filtered Watchlist monitor")
        run_watchlist_monitor()
    finally:
        _log_ai_provider_usage_summary()
        _log_news_provider_usage_summary()


if __name__ == "__main__":
    main()
