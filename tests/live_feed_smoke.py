"""Read-only live feed smoke test. Does not access Sheets or Telegram."""
import ast
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
HELPER_NAMES = {"_xml_local_name", "_xml_element_text", "_extract_exchange_feed_items"}
HELPERS = [
    node for node in TREE.body
    if isinstance(node, ast.FunctionDef) and node.name in HELPER_NAMES
]
NAMESPACE = {"re": re}
exec(compile(ast.Module(body=HELPERS, type_ignores=[]), "stock-intel.py", "exec"), NAMESPACE)
parse_exchange = NAMESPACE["_extract_exchange_feed_items"]

FEEDS = [
    (
        "NSE configured announcements",
        "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml",
        "exchange",
    ),
    (
        "NSE archive-host announcements",
        "https://archives.nseindia.com/content/RSS/Online_announcements.xml",
        "exchange",
    ),
    (
        "BSE announcements",
        "https://www.bseindia.com/data/xml/announcements.aspx",
        "exchange",
    ),
    (
        "Google News seven-day search",
        "https://news.google.com/rss/search?q=Indian+stock+market+OR+NSE+OR+BSE+OR+Nifty+OR+Sensex+when%3A7d&hl=en-IN&gl=IN&ceid=IN%3Aen",
        "google",
    ),
]


def main():
    working = 0
    for name, url, feed_type in FEEDS:
        try:
            request = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; StockIntelligence/1.0)"},
            )
            with urllib.request.urlopen(request, timeout=20) as response:
                status = response.status
                payload = response.read()

            root = ET.fromstring(payload)
            if feed_type == "exchange":
                records = parse_exchange(root, name)
            else:
                records = root.findall(".//item")

            if not records:
                print(f"[EMPTY] {name}: HTTP {status}; XML parsed but no items found")
                continue

            working += 1
            print(f"[OK] {name}: HTTP {status}; {len(records)} records parsed")
            if feed_type == "exchange":
                sample = records[0]
                print(
                    "     sample metadata: "
                    f"title={bool(sample.get('title'))}, "
                    f"date={bool(sample.get('published'))}, "
                    f"link={bool(sample.get('link'))}, "
                    f"company_names={len(sample.get('company_names', []))}, "
                    f"security_codes={len(sample.get('security_codes', []))}"
                )
                if name.startswith("NSE"):
                    entry = next(
                        (
                            element for element in root.iter()
                            if element is not root
                            and any(
                                child.tag.rsplit("}", 1)[-1].lower() in {
                                    "title", "headline", "subject", "newsheadline"
                                }
                                for child in list(element)
                            )
                        ),
                        None
                    )
                    if entry is not None:
                        raw_fields = [
                            (
                                child.tag.rsplit("}", 1)[-1],
                                " ".join("".join(child.itertext()).split())[:100]
                            )
                            for child in list(entry)
                        ]
                        print(f"     NSE raw first-record fields: {raw_fields[:15]}")
        except Exception as error:
            print(f"[FAIL] {name}: {type(error).__name__}: {error}")

    print(f"Live feed smoke test: {working}/{len(FEEDS)} feeds returned parseable records.")
    return 0 if working else 1


if __name__ == "__main__":
    sys.exit(main())

# Trigger one isolated, read-only live-feed verification on the test branch.
