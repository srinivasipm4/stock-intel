"""Discover NSE/BSE financial filings for MainWatchlist and archive source metadata.

This module deliberately does not extract or score financial figures. A filing
must be reviewed/parsed and its figures validated before Financial_Data changes.
"""
import hashlib
import json
import logging
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import gspread
import requests
from google.oauth2.service_account import Credentials

SHEET_ID = "1O6hiefoF3IlStKFJrC7RD827GsOC5asWbEht6Sw_SC8"
MAIN_WATCHLIST_TAB = "MainWatchlist"
FINANCIAL_SOURCES_TAB = "Financial_Sources"
IST = ZoneInfo("Asia/Kolkata")
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
}
TIMEOUT = 30

FEEDS = {
    "NSE Financial Results": "https://nsearchives.nseindia.com/content/RSS/Financial_Results.xml",
    "NSE Integrated Filing Financials": "https://nsearchives.nseindia.com/content/RSS/Integrated_Filing_Financials.xml",
    "NSE Annual Reports": "https://nsearchives.nseindia.com/content/RSS/Annual_Reports.xml",
    "NSE Corporate Announcements": "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml",
    "BSE Financial Results": "https://www.bseindia.com/Data/XML/FinancialResultsFeed.aspx",
    "BSE Corporate Announcements": "https://www.bseindia.com/data/xml/announcements.aspx",
}

FINANCIAL_TERMS = re.compile(
    r"financial results?|financial statements?|quarterly results?|"
    r"annual reports?|integrated reports?|earnings|audited|unaudited|"
    r"outcome of board meeting|investor presentation|"
    r"half[ -]?year|nine months|six months|"
    r"unaudited financial|audited financial",
    re.I,
)


def is_financial_candidate(item):
    # Dedicated exchange feeds can have company-only titles.
    source = clean(item.get("source", ""))
    if source in {
        "NSE Financial Results",
        "NSE Annual Reports",
        "NSE Integrated Filing Financials",
        "BSE Financial Results",
    }:
        return True
    searchable = " ".join([
        clean(item.get("title", "")),
        clean(item.get("description", "")),
    ])
    return bool(FINANCIAL_TERMS.search(searchable))


def connect_sheet():
    raw = os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]
    info = json.loads(raw)
    creds = Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets"]
    )
    return gspread.authorize(creds).open_by_key(SHEET_ID)


def clean(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def norm(value):
    value = re.sub(r"[^a-z0-9]+", " ", clean(value).lower()).strip()
    # Legal suffixes vary between exchange feeds and the watchlist.
    value = re.sub(
        r"\b(limited|ltd|private|pvt|public|plc|incorporated|inc|"
        r"company|co|corporation|corp)\b", " ", value
    )
    return re.sub(r"\s+", " ", value).strip()


def stock_identity(row):
    code = clean(row.get("CODE", ""))
    ticker = code.split(":")[-1].strip().upper()
    names = [clean(row.get("STOCK", "")), clean(row.get("COMPANY", ""))]
    names += [clean(x) for x in str(row.get("ALIASES", "")).split(",")]
    names = [x for x in names if len(norm(x)) >= 4]
    return ticker, names


def parse_date(value):
    value = clean(value)
    if not value:
        return ""
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(IST).strftime("%Y-%m-%d")
    except Exception:
        pass
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(value[:10], fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


def local_name(tag):
    return str(tag).split("}")[-1].lower()


def extract_items(root, base_url=""):
    """Extract RSS/Atom and BSE-style XML records, including namespaced fields."""
    items = []
    for node in root.iter():
        fields = {}
        for child in list(node):
            key = local_name(child.tag)
            val = clean(" ".join(child.itertext()))
            if val and key not in fields:
                fields[key] = val
            if key in ("link", "attachment", "url") and not val:
                val = clean(child.attrib.get("href") or child.attrib.get("url"))
                if val:
                    fields[key] = val
        title = (fields.get("title") or fields.get("subject") or
                 fields.get("headline") or fields.get("caption") or
                 fields.get("newssub") or fields.get("news_subject") or "")
        link = (fields.get("link") or fields.get("url") or
                fields.get("attachment") or fields.get("pdfurl") or
                fields.get("fileurl") or fields.get("newsurl") or
                fields.get("news_url") or "")
        if title and link:
            items.append({
                "title": title, "link": urljoin(base_url, link),
                "published": (fields.get("pubdate") or fields.get("published") or
                              fields.get("date") or fields.get("dt_tm") or
                              fields.get("news_dt") or fields.get("broadcastdate") or
                              fields.get("announcementdate") or ""),
                "description": (fields.get("description") or fields.get("summary") or ""),
                "symbol": (fields.get("symbol") or fields.get("scripcode") or fields.get("scrip_cd") or
                           fields.get("securitycode") or fields.get("securityid") or
                           fields.get("sc_code") or ""),
                "company": (fields.get("company") or fields.get("companyname") or
                            fields.get("securityname") or fields.get("scripname") or
                            fields.get("slongname") or fields.get("issuername") or ""),
                # Retain field names for diagnostics; feed schemas differ by exchange.
                "field_names": sorted(fields.keys()),
            })
    unique = {}
    for item in items:
        unique[item["link"]] = item
    return list(unique.values())


def collect_filings():
    all_items = []
    # Seed a browser-like session before requesting NSE archive feeds.
    # NSE's web infrastructure may reject bare server-to-server requests.
    session = requests.Session()
    session.headers.update(HEADERS)
    try:
        home = session.get("https://www.nseindia.com/", timeout=TIMEOUT)
        logging.info("NSE session bootstrap: HTTP %s", home.status_code)
    except requests.RequestException as exc:
        logging.warning("NSE session bootstrap failed: %s", exc)

    for source, url in FEEDS.items():
        try:
            client = session if source.startswith("NSE ") else requests
            response = client.get(url, headers=HEADERS, timeout=TIMEOUT)
            response.raise_for_status()
            root = ET.fromstring(response.content)
            items = extract_items(root, url)
            for item in items:
                item["source"] = source
            all_items.extend(items)
            logging.info("%s: parsed %d candidate records", source, len(items))
        except Exception as exc:
            logging.warning("%s feed unavailable or unparseable: %s", source, exc)
    unique = {}
    for item in all_items:
        unique[item["link"]] = item
    return list(unique.values())


def match_stock(item, stocks):
    """Match explicit exchange IDs, then exact/near-exact distinctive names."""
    from difflib import SequenceMatcher

    title = norm(item.get("title", ""))
    description = norm(item.get("description", ""))
    symbol = re.sub(r"[^A-Z0-9]", "", clean(item.get("symbol", "")).upper())
    company = norm(item.get("company", ""))
    text_blob = " ".join(part for part in (title, description, company) if part)

    # Do not match broad market indices as operating companies.
    eligible = [row for row in stocks
                if not clean(row.get("CODE", "")).upper().startswith("INDEX")]

    for row in eligible:
        ticker, names = stock_identity(row)
        ticker_clean = re.sub(r"[^A-Z0-9]", "", ticker.upper())
        if ticker_clean and symbol and ticker_clean == symbol:
            return row

    for row in eligible:
        ticker, _ = stock_identity(row)
        if ticker and re.search(
            r"(?<![a-z0-9])" + re.escape(ticker.lower()) + r"(?![a-z0-9])",
            text_blob
        ):
            return row

    # Exact phrase matching after legal-suffix normalization.
    for row in eligible:
        _, names = stock_identity(row)
        for name in names:
            candidate = norm(name)
            if len(candidate) >= 7 and re.search(
                r"(?<![a-z0-9])" + re.escape(candidate) + r"(?![a-z0-9])",
                text_blob
            ):
                return row

    # Exchange feeds sometimes abbreviate "and", legal suffixes, or a long
    # company name. Permit only a very close, unambiguous name match.
    scored = []
    for row in eligible:
        _, names = stock_identity(row)
        best = 0.0
        for name in names:
            candidate = norm(name)
            if len(candidate) < 9 or len(candidate.split()) < 2:
                continue
            for segment in (title, company):
                if not segment:
                    continue
                score = SequenceMatcher(None, candidate, segment).ratio()
                if candidate in segment or segment in candidate:
                    score = max(score, 0.94)
                best = max(best, score)
        if best >= 0.88:
            scored.append((best, row))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    if scored and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.08):
        return scored[0][1]
    return None


def source_id(stock_code, url):
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:12].upper()
    ticker = re.sub(r"[^A-Z0-9]", "", stock_code.upper())[:12] or "STOCK"
    return f"DISC_{ticker}_{digest}"


def run():
    spreadsheet = connect_sheet()
    stocks = spreadsheet.worksheet(MAIN_WATCHLIST_TAB).get_all_records()
    if not stocks:
        raise RuntimeError("MainWatchlist is empty; refusing to run filing discovery.")

    source_ws = spreadsheet.worksheet(FINANCIAL_SOURCES_TAB)
    existing_rows = source_ws.get_all_values()
    if not existing_rows:
        raise RuntimeError("Financial_Sources needs its header row before discovery.")
    headers = existing_rows[0]
    required = [
        "Source_ID", "Stock_Code", "Company", "Document_Name", "Source_URL",
        "Filing_Date", "Reporting_Period", "Reporting_Basis",
        "Extraction_Date", "Verification_Status", "Notes"
    ]
    missing = [h for h in required if h not in headers]
    if missing:
        raise RuntimeError("Financial_Sources missing columns: " + ", ".join(missing))

    existing_urls = {
        clean(row[headers.index("Source_URL")])
        for row in existing_rows[1:]
        if len(row) > headers.index("Source_URL")
    }
    candidates = collect_filings()
    logging.info("MainWatchlist identity rows loaded: %d", len(stocks))
    logging.info("MainWatchlist identity columns: %s", list(stocks[0].keys()))
    for stock in stocks[:8]:
        logging.info(
            "MainWatchlist identity sample: CODE=%r STOCK=%r COMPANY=%r ALIASES=%r",
            stock.get("CODE", ""), stock.get("STOCK", ""),
            stock.get("COMPANY", ""), stock.get("ALIASES", "")
        )
    for item in candidates[:12]:
        logging.info("Feed sample [%s] title=%r symbol=%r company=%r",
                     item.get("source", ""), item.get("title", "")[:180],
                     item.get("symbol", ""), item.get("company", ""))
    additions = []
    financial_count = 0
    matched_count = 0
    matched_stocks = set()
    matched_by_source = {}
    financial_by_source = {}
    rejected_examples = []
    for item in candidates:
        if not is_financial_candidate(item):
            continue
        financial_count += 1
        source_name = clean(item.get("source", "Unknown"))
        financial_by_source[source_name] = financial_by_source.get(source_name, 0) + 1
        stock = match_stock(item, stocks)
        if not stock:
            if len(rejected_examples) < 12:
                rejected_examples.append(item)
            continue
        matched_count += 1
        matched_stocks.add(clean(stock.get("CODE", "")))
        matched_by_source[source_name] = matched_by_source.get(source_name, 0) + 1
        logging.info(
            "Matched filing [%s] %s -> %s",
            source_name, clean(item.get("title", ""))[:160],
            clean(stock.get("CODE", ""))
        )
        url = clean(item["link"])
        if not url.startswith(("https://", "http://")) or url in existing_urls:
            continue
        code = clean(stock.get("CODE", ""))
        company = clean(stock.get("COMPANY") or stock.get("STOCK") or code)
        filed = parse_date(item.get("published"))
        row_data = {
            "Source_ID": source_id(code, url),
            "Stock_Code": code,
            "Company": company,
            "Document_Name": clean(item["title"]),
            "Source_URL": url,
            "Filing_Date": filed,
            "Reporting_Period": "",
            "Reporting_Basis": "",
            "Extraction_Date": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
            "Verification_Status": "Discovered",
            "Notes": (
                f"Discovered via {item['source']}; reporting period and basis "
                "not yet verified. No figures have been added to Financial_Data."
            ),
        }
        additions.append([row_data.get(h, "") for h in headers])
        existing_urls.add(url)

    if additions:
        source_ws.append_rows(additions, value_input_option="USER_ENTERED")
    logging.info(
        "Financial discovery diagnostics: feed_records=%d financial_title_records=%d "
        "matched_stock_records=%d already_saved_or_invalid=%d",
        len(candidates), financial_count, matched_count,
        max(0, matched_count - len(additions))
    )
    logging.info("Matched MainWatchlist stock codes: %s", sorted(matched_stocks))
    logging.info("Financial candidates by source: %s", financial_by_source)
    logging.info("Matched records by source: %s", matched_by_source)
    for item in rejected_examples:
        parsed_url = urlparse(clean(item.get("link", "")))
        logging.info(
            "Unmatched financial candidate [%s] title=%r symbol=%r company=%r "
            "description=%r url_path=%r fields=%s",
            item.get("source", ""), item.get("title", "")[:180],
            item.get("symbol", ""), item.get("company", ""),
            clean(item.get("description", ""))[:220],
            parsed_url.path[:180], item.get("field_names", [])
        )
    logging.info(
        "Financial filing discovery complete: %d feed records, %d new matched filings.",
        len(candidates), len(additions)
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run()
