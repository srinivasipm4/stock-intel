"""Read-only live check of every configured NSE/BSE feed and Google News."""
import ast
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

SOURCE = Path("stock-intel.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)

def assigned_literal(name):
    for node in TREE.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name
            for target in node.targets
        ):
            return ast.literal_eval(node.value)
    raise RuntimeError(f"Could not read {name} from stock-intel.py")

HELPER_NAMES = {"_xml_local_name", "_xml_element_text", "_extract_exchange_feed_items"}
HELPERS = [
    node for node in TREE.body
    if isinstance(node, ast.FunctionDef) and node.name in HELPER_NAMES
]
NAMESPACE = {"re": re}
exec(compile(ast.Module(body=HELPERS, type_ignores=[]), "stock-intel.py", "exec"), NAMESPACE)
parse_exchange = NAMESPACE["_extract_exchange_feed_items"]

FEEDS = [
    (name, url, "exchange")
    for name, url in {
        **assigned_literal("NSE_RSS_FEEDS"),
        **assigned_literal("BSE_RSS_FEEDS"),
    }.items()
]
# Alternate archive host for the NSE corporate-announcements feed.
FEEDS.append((
    "NSE Corporate Announcements (alternate archive host)",
    "https://archives.nseindia.com/content/RSS/Online_announcements.xml",
    "exchange",
))
FEEDS.append((
    "Google News seven-day search",
    "https://news.google.com/rss/search?q=Indian+stock+market+OR+NSE+OR+BSE+OR+Nifty+OR+Sensex+when%3A7d&hl=en-IN&gl=IN&ceid=IN%3Aen",
    "google",
))

def main():
    passed = 0
    for name, url, feed_type in FEEDS:
        last_error = None
        for attempt in range(2):
            try:
                request = urllib.request.Request(
                    url,
                    headers={"User-Agent": "Mozilla/5.0 (compatible; StockIntelligence/1.0)"},
                )
                with urllib.request.urlopen(request, timeout=20) as response:
                    status = response.status
                    payload = response.read()
                try:
                    root = ET.fromstring(payload)
                except ET.ParseError as error:
                    last_error = f"malformed XML: {error}"
                    if attempt == 0:
                        time.sleep(1)
                        continue
                    print(f"[MALFORMED] {name}: HTTP {status}; {last_error}")
                    break

                records = (
                    parse_exchange(root, name)
                    if feed_type == "exchange"
                    else root.findall(".//item")
                )
                if not records:
                    print(f"[EMPTY] {name}: HTTP {status}; valid XML, zero recognized records")
                    if name == "BSE Insider Trading":
                        print(
                            "     root tag/attributes: "
                            f"{root.tag} {root.attrib}"
                        )
                        for child in list(root)[:5]:
                            print(
                                "     root child: "
                                f"{child.tag} {child.attrib} "
                                f"text={(' '.join(''.join(child.itertext()).split()))[:500]!r}"
                            )
                            for nested in list(child)[:8]:
                                print(
                                    "       nested: "
                                    f"{nested.tag} {nested.attrib} "
                                    f"text={(' '.join(''.join(nested.itertext()).split()))[:300]!r}"
                                )
                    break

                passed += 1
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
                    if (
                        (name.startswith("BSE") and (
                            not sample.get("published") or not sample.get("company_names")
                        ))
                        or (name.startswith("NSE") and not sample.get("company_names"))
                    ):
                        raw_record = next(
                            (element for element in root.iter()
                             if element.tag.rsplit("}", 1)[-1].lower()
                             in {"item", "entry", "announcement", "record", "row"}),
                            None
                        )
                        if raw_record is not None:
                            print(
                                "     BSE sample XML fields: "
                                + str([
                                    (child.tag.rsplit("}", 1)[-1],
                                     " ".join("".join(child.itertext()).split())[:80])
                                    for child in list(raw_record)
                                ][:20])
                            )
                break
            except urllib.error.HTTPError as error:
                last_error = f"HTTP {error.code}: {error.reason}"
                if attempt == 0 and error.code >= 500:
                    time.sleep(1)
                    continue
                print(f"[HTTP FAIL] {name}: {last_error}")
                break
            except Exception as error:
                last_error = f"{type(error).__name__}: {error}"
                if attempt == 0:
                    time.sleep(1)
                    continue
                print(f"[FETCH FAIL] {name}: {last_error}")
                break

    total = len(FEEDS)
    print(f"Live feed check: {passed}/{total} feeds returned parseable records.")
    return 0 if passed == total else 1

if __name__ == "__main__":
    sys.exit(main())
