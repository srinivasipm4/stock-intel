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
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import gspread
import requests
from google.oauth2.service_account import Credentials

SHEET_ID = "1O6hiefoF3IlStKFJrC7RD827GsOC5asWbEht6Sw_SC8"
MAIN_WATCHLIST_TAB = "MainWatchlist"
FINANCIAL_SOURCES_TAB = "Financial_Sources"
IST = ZoneInfo("Asia/Kolkata")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; StockIntelligence/1.0)"}
TIMEOUT = 30

FEEDS = {
    "NSE Financial Results": "https://nsearchives.nseindia.com/content/RSS/Financial_Results.xml",
    "NSE Annual Reports": "https://nsearchives.nseindia.com/content/RSS/Annual_Reports.xml",
    "NSE Corporate Announcements": "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml",
    "BSE Financial Results": "https://www.bseindia.com/Data/XML/FinancialResultsFeed.aspx",
    "BSE Corporate Announcements": "https://www.bseindia.com/data/xml/announcements.aspx",
}

FINANCIAL_TERMS = re.compile(
    r"financial result|quarterly result|annual result|audited result|"
    r"unaudited result|annual report|integrated report|earnings|"
    r"financial statement|half year|half-year|investor presentation",
    re.I,
)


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
    return re.sub(r"[^a-z0-9]+", " ", clean(value).lower()).strip()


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


def extract_items(root):
    items = []
    for node in root.iter():
        fields = {}
        for child in list(node):
            key = local_name(child.tag)
            val = clean(" ".join(child.itertext()))
            if val and key not in fields:
                fields[key] = val
        title = fields.get("title") or fields.get("subject") or fields.get("headline") or ""
        link = fields.get("link") or fields.get("url") or fields.get("attachment") or ""
        # Some BSE feeds use attributes for URLs.
        if not link:
            for child in list(node):
                if local_name(child.tag) in ("link", "attachment", "url"):
                    link = clean(child.attrib.get("href") or child.attrib.get("url"))
                    if link:
                        break
        if title and link:
            items.append({
                "title": title,
                "link": link,
                "published": fields.get("pubdate") or fields.get("date") or
                             fields.get("broadcastdate") or fields.get("announcementdate") or "",
                "symbol": fields.get("symbol") or fields.get("scripcode") or
                          fields.get("securitycode") or "",
                "company": fields.get("company") or fields.get("companyname") or
                           fields.get("securityname") or "",
            })
    # Deduplicate XML nodes that expose the same article.
    unique = {}
    for item in items:
        unique[item["link"]] = item
    return list(unique.values())


def collect_filings():
    all_items = []
    for source, url in FEEDS.items():
        try:
            response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
            response.raise_for_status()
            root = ET.fromstring(response.content)
            items = extract_items(root)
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
    title = norm(item["title"])
    item_symbol = norm(item.get("symbol", "")).upper()
    item_company = norm(item.get("company", ""))
    for row in stocks:
        ticker, names = stock_identity(row)
        if ticker and item_symbol and ticker == re.sub(r"[^A-Z0-9]", "", item_symbol):
            return row
        if ticker and re.search(r"\b" + re.escape(ticker.lower()) + r"\b", title):
            return row
        for name in names:
            candidate = norm(name)
            if candidate and (
                re.search(r"\b" + re.escape(candidate) + r"\b", title)
                or (item_company and candidate == item_company)
            ):
                return row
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
    additions = []
    for item in candidates:
        if not FINANCIAL_TERMS.search(item["title"]):
            continue
        stock = match_stock(item, stocks)
        if not stock:
            continue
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
        "Financial filing discovery complete: %d feed records, %d new matched filings.",
        len(candidates), len(additions)
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run()
