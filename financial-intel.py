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

from rss_cache import fetch_feed, deduplicate_articles

from financial_facts import extract_xbrl_facts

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
NSE_INTEGRATED_API = "https://www.nseindia.com/api/integrated-filing-results"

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
        "NSE Integrated Filing API",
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
    for fmt in (
        "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d",
        "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M",
        "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M",
        "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
    ):
        try:
            return datetime.strptime(value[:len(datetime.now().strftime(fmt))], fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    # ISO timestamps with timezone offsets.
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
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


def collect_nse_integrated_api(session):
    """Optional structured NSE fallback; endpoint is undocumented and may be unavailable."""
    params = {
        "index": "equities",
        "type": "Integrated Filing- Financials",
        "symbol": "",
        "page": 1,
        "size": 500,
    }
    api_headers = {
        **HEADERS,
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.nseindia.com/companies-listing/corporate-integrated-filing",
    }
    try:
        response = session.get(
            NSE_INTEGRATED_API, params=params, headers=api_headers, timeout=TIMEOUT
        )
        response.raise_for_status()
        payload = response.json()
        records = payload.get("data", []) if isinstance(payload, dict) else []
        items = []
        for record in records:
            if not isinstance(record, dict):
                continue
            symbol = clean(record.get("symbol") or record.get("symbolName"))
            company = clean(record.get("cmName") or record.get("companyName") or
                            record.get("company_name") or record.get("issuer"))
            xbrl = clean(record.get("xbrl") or record.get("xbrlFile") or
                         record.get("xbrl_url"))
            if not symbol or not xbrl:
                continue
            quarter = clean(record.get("qe_Date") or record.get("quarterEndDate") or
                            record.get("period_ended"))
            basis = clean(record.get("consolidated") or record.get("consolidation") or
                          record.get("basis"))
            audited = clean(record.get("audited") or record.get("auditStatus"))
            submission = clean(record.get("type_Sub") or record.get("submissionType"))
            title_parts = ["Integrated Filing - Financials"]
            if quarter:
                title_parts.append(quarter)
            if basis:
                title_parts.append(basis)
            if audited:
                title_parts.append(audited)
            if submission:
                title_parts.append(submission)
            items.append({
                "title": " | ".join(title_parts),
                "link": urljoin("https://nsearchives.nseindia.com/", xbrl),
                "published": clean(record.get("creation_Date") or
                                   record.get("broadcastDate") or
                                   record.get("broadcast_date")),
                "description": "NSE structured integrated filing metadata",
                "symbol": symbol,
                "company": company,
                "source": "NSE Integrated Filing API",
                "reporting_period": quarter,
                "reporting_basis": basis,
                "audited_status": audited,
                "submission_type": submission,
                "field_names": sorted(record.keys()),
            })
        logging.info("NSE Integrated Filing API: parsed %d structured records", len(items))
        return items
    except Exception as exc:
        logging.warning("NSE Integrated Filing API unavailable; RSS fallback retained: %s", exc)
        return []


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
            response = fetch_feed(
                client, source, url, headers=HEADERS, timeout=TIMEOUT
            )
            response.raise_for_status()
            root = ET.fromstring(response.content)
            items = extract_items(root, url)
            for item in items:
                item["source"] = source
            all_items.extend(items)
            logging.info("%s: parsed %d candidate records", source, len(items))
        except Exception as exc:
            logging.warning("%s feed unavailable or unparseable: %s", source, exc)
    # Disabled: recent sheet audit exposed symbol/company mismatches in the
    # undocumented API response. RSS discovery remains active until the API
    # schema is independently validated against official NSE records.
    # Shared canonical-URL deduplication preserves publisher/source provenance.
    return deduplicate_articles(all_items)


def company_name_score(left, right):
    """Exact normalized issuer-name comparison; never use fuzzy identity matching."""
    a, b = norm(left), norm(right)
    return 1.0 if a and b and a == b else 0.0


def match_stock(item, stocks):
    """Match filings only on exact issuer identity or corroborated exact symbol."""
    title_raw = clean(item.get("title", ""))
    description_raw = clean(item.get("description", ""))
    symbol = re.sub(r"[^A-Z0-9]", "", clean(item.get("symbol", "")).upper())
    company_raw = clean(item.get("company", ""))
    title_norm = norm(title_raw)

    eligible = [row for row in stocks
                if not clean(row.get("CODE", "")).upper().startswith("INDEX")]

    def row_names(row):
        values = [clean(row.get("COMPANY", "")), clean(row.get("STOCK", ""))]
        values += [clean(x) for x in str(row.get("ALIASES", "")).split(",")]
        return {norm(value) for value in values if norm(value)}

    # An explicit symbol is not sufficient when the feed also supplies a name.
    if symbol:
        symbol_rows = []
        for row in eligible:
            ticker, _ = stock_identity(row)
            if re.sub(r"[^A-Z0-9]", "", ticker.upper()) == symbol:
                symbol_rows.append(row)
        if len(symbol_rows) == 1:
            row = symbol_rows[0]
            if not company_raw or norm(company_raw) in row_names(row):
                return row
            logging.warning(
                "Rejected symbol/company conflict: symbol=%s company=%r watchlist=%r",
                symbol, company_raw, row.get("COMPANY") or row.get("STOCK", "")
            )
            return None
        if len(symbol_rows) > 1:
            logging.warning("Rejected ambiguous symbol %s", symbol)
            return None

    # Company field: exact normalized company or explicitly maintained alias only.
    if company_raw:
        matches = [row for row in eligible if norm(company_raw) in row_names(row)]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            logging.warning(
                "Rejected ambiguous exact company match %r; watchlist candidates=%s",
                company_raw,
                [
                    {
                        "CODE": clean(row.get("CODE", "")),
                        "STOCK": clean(row.get("STOCK", "")),
                        "COMPANY": clean(row.get("COMPANY", "")),
                        "ALIASES": clean(row.get("ALIASES", "")),
                    }
                    for row in matches
                ],
            )
        return None

    # RSS title fallback is exact only. Never compare a company name with a
    # long description or use fuzzy similarity: those caused false positives.
    if title_norm:
        matches = [row for row in eligible if title_norm in row_names(row)]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            logging.warning(
                "Rejected ambiguous exact title match %r; watchlist candidates=%s",
                title_raw,
                [
                    {
                        "CODE": clean(row.get("CODE", "")),
                        "STOCK": clean(row.get("STOCK", "")),
                        "COMPANY": clean(row.get("COMPANY", "")),
                        "ALIASES": clean(row.get("ALIASES", "")),
                    }
                    for row in matches
                ],
            )
    return None

def source_company_name(item, stock):
    """Prefer the verified stock name when the feed title identifies that issuer."""
    title = clean(item.get("title", "")).split("(")[0].strip()
    title_norm = norm(title)
    stock_name = clean(stock.get("STOCK", ""))
    aliases = [clean(x) for x in str(stock.get("ALIASES", "")).split(",")]
    if title_norm and title_norm in {norm(stock_name), *(norm(x) for x in aliases)}:
        return stock_name or clean(stock.get("COMPANY", ""))
    feed_company = clean(item.get("company", ""))
    if feed_company and norm(feed_company) in {
        norm(stock_name), norm(stock.get("COMPANY", "")),
        *(norm(x) for x in aliases)
    }:
        return feed_company
    return clean(stock.get("COMPANY") or stock_name or stock.get("CODE", ""))


def source_id(stock_code, url):
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:12].upper()
    ticker = re.sub(r"[^A-Z0-9]", "", stock_code.upper())[:12] or "STOCK"
    return f"DISC_{ticker}_{digest}"



def inspect_xbrl_source(url):
    """Inspect XBRL identity, contexts, dimensions and sample facts; read-only."""
    try:
        response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        response.raise_for_status()
        root = ET.fromstring(response.content)
        extracted_facts = extract_xbrl_facts(response.content)
        logging.info(
            "Validated-parser XBRL diagnostic: entities=%s contexts=%d numeric_facts=%d",
            extracted_facts.get("entity_ids", []),
            len(extracted_facts.get("contexts", {})),
            len(extracted_facts.get("facts", []))
        )

        def child_text(node, wanted):
            for child in node.iter():
                if local_name(child.tag) == wanted:
                    return clean("".join(child.itertext()))
            return ""

        units = {}
        for node in root.iter():
            if local_name(node.tag) == "unit":
                unit_id = clean(node.attrib.get("id", ""))
                measures = [clean("".join(x.itertext())) for x in node.iter()
                            if local_name(x.tag) == "measure"]
                if unit_id:
                    units[unit_id] = measures

        contexts = {}
        entity_ids = set()
        context_summaries = []
        for node in root.iter():
            if local_name(node.tag) != "context":
                continue
            context_id = clean(node.attrib.get("id", ""))
            identifier = child_text(node, "identifier")
            if identifier:
                entity_ids.add(identifier)
            period = {}
            for part in node.iter():
                name = local_name(part.tag)
                if name in ("startdate", "enddate", "instant"):
                    period[name] = clean("".join(part.itertext()))
            dimensions = []
            for part in node.iter():
                if local_name(part.tag) == "explicitmember":
                    dimensions.append({
                        "dimension": clean(part.attrib.get("dimension", "")),
                        "member": clean("".join(part.itertext())),
                    })
                elif local_name(part.tag) == "typedmember":
                    dimensions.append({
                        "dimension": clean(part.attrib.get("dimension", "")),
                        "member": clean(" ".join(part.itertext())),
                    })
            record = {
                "id": context_id, "entity": identifier,
                "period": period, "dimensions": dimensions,
            }
            if context_id:
                contexts[context_id] = record
            context_summaries.append(record)

        facts = []
        numeric_fact_count = 0
        for node in root.iter():
            context_ref = clean(node.attrib.get("contextRef", ""))
            if not context_ref or node is root or len(list(node)) > 0:
                continue
            raw = clean("".join(node.itertext()))
            if not raw:
                continue
            try:
                numeric_value = float(raw.replace(",", ""))
            except ValueError:
                continue
            numeric_fact_count += 1
            if len(facts) < 45:
                facts.append({
                    "name": str(node.tag).split("}")[-1],
                    "value": raw[:80],
                    "contextRef": context_ref,
                    "period": contexts.get(context_ref, {}).get("period", {}),
                    "dimensions": contexts.get(context_ref, {}).get("dimensions", []),
                    "unitRef": clean(node.attrib.get("unitRef", "")),
                    "unit": units.get(clean(node.attrib.get("unitRef", "")), []),
                    "decimals": clean(node.attrib.get("decimals", "")),
                })

        logging.info(
            "XBRL identity inspection: url=%s entity_identifiers=%s "
            "contexts=%d numeric_facts=%d unit_definitions=%s",
            url, sorted(entity_ids), len(contexts), numeric_fact_count, units
        )
        logging.info("XBRL context samples: %s", context_summaries[:12])
        logging.info("XBRL numeric fact samples (first 45): %s", facts)
        return {
            "ok": bool(contexts and numeric_fact_count),
            "entity_identifiers": sorted(entity_ids),
            "context_count": len(contexts),
            "numeric_facts": numeric_fact_count,
            "units": units,
            "contexts": context_summaries,
            "fact_samples": facts,
        }
    except Exception as exc:
        logging.warning("XBRL metadata inspection failed for %s: %s", url, exc)
        return {"ok": False, "error": str(exc)}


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

    # Quarantine all records previously inserted by the undocumented NSE API.
    # Keep the rows for auditability, but prevent downstream use until their
    # issuer identity has been independently checked.
    status_col = headers.index("Verification_Status") + 1
    notes_col = headers.index("Notes") + 1
    quarantine_updates = []
    for row_num, values in enumerate(existing_rows[1:], start=2):
        if len(values) < max(status_col, notes_col):
            continue
        notes = clean(values[notes_col - 1])
        status = clean(values[status_col - 1])
        if "Discovered via NSE Integrated Filing API" in notes and not status.startswith("Quarantined"):
            quarantine_updates.append({
                "range": gspread.utils.rowcol_to_a1(row_num, status_col),
                "values": [["Quarantined - issuer identity review"]],
            })
            quarantine_updates.append({
                "range": gspread.utils.rowcol_to_a1(row_num, notes_col),
                "values": [[notes + " | Quarantined because the prior API symbol/company mapping was not validated."]],
            })
    if quarantine_updates:
        source_ws.batch_update(quarantine_updates, value_input_option="USER_ENTERED")
    logging.warning("Legacy NSE API rows quarantined in this run: %d",
                    len(quarantine_updates) // 2)
    # First validation pilot: inspect existing MTAR Technologies NSE XBRL
    # source only. This is diagnostic metadata inspection; no sheet values change.
    mtar_rows = [
        row for row in existing_rows[1:]
        if len(row) > max(headers.index("Stock_Code"), headers.index("Source_URL"),
                          headers.index("Document_Name"), headers.index("Verification_Status"))
        and clean(row[headers.index("Stock_Code")]) == "NSE:MTARTECH"
        and clean(row[headers.index("Verification_Status")]).startswith("Discovered")
        and clean(row[headers.index("Source_URL")]).lower().endswith(".xml")
    ]
    logging.info("MTAR XBRL validation pilot: %d discovered XML source(s)", len(mtar_rows))
    for row in mtar_rows:
        inspect_xbrl_source(clean(row[headers.index("Source_URL")]))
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
    # Repair legacy rows where the matched ticker was correct but the displayed
    # company name was copied from a conflicting MainWatchlist COMPANY cell.
    stock_by_code = {
        clean(row.get("CODE", "")): row for row in stocks
        if clean(row.get("CODE", ""))
    }
    company_col = headers.index("Company") + 1
    document_col = headers.index("Document_Name")
    code_col = headers.index("Stock_Code")
    repair_updates = []
    for row_num, values in enumerate(existing_rows[1:], start=2):
        if len(values) <= max(document_col, code_col, company_col - 1):
            continue
        stock = stock_by_code.get(clean(values[code_col]))
        if not stock:
            continue
        document_name = clean(values[document_col]).split("(")[0].strip()
        stock_name = clean(stock.get("STOCK", ""))
        aliases = [clean(x) for x in str(stock.get("ALIASES", "")).split(",")]
        if norm(document_name) in {norm(stock_name), *(norm(x) for x in aliases)}:
            correct_name = stock_name or clean(stock.get("COMPANY", ""))
            current_name = clean(values[company_col - 1])
            if correct_name and current_name != correct_name:
                repair_updates.append({
                    "range": gspread.utils.rowcol_to_a1(row_num, company_col),
                    "values": [[correct_name]],
                })
    if repair_updates:
        source_ws.batch_update(repair_updates, value_input_option="USER_ENTERED")
        logging.info("Corrected existing Financial_Sources company labels: %d",
                     len(repair_updates))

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
        company = source_company_name(item, stock) or code
        filed = parse_date(item.get("published"))
        row_data = {
            "Source_ID": source_id(code, url),
            "Stock_Code": code,
            "Company": company,
            "Document_Name": clean(item["title"]),
            "Source_URL": url,
            "Filing_Date": filed,
            "Reporting_Period": clean(item.get("reporting_period", "")),
            "Reporting_Basis": clean(item.get("reporting_basis", "")),
            "Extraction_Date": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
            "Verification_Status": "Discovered",
            "Notes": (
                f"Discovered via {item['source']}. "
                f"Audited status: {clean(item.get('audited_status', 'not supplied')) or 'not supplied'}; "
                f"submission type: {clean(item.get('submission_type', 'not supplied')) or 'not supplied'}. "
                "Metadata only; figures have not been added to Financial_Data."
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
