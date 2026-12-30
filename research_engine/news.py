"""Feed parsing, conservative duplicate detection and deterministic event labels."""
from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode, urljoin
import re

from dateutil import parser as date_parser
import feedparser
import requests
from lxml import etree
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity


TRACKING_KEYS = {"fbclid", "gclid", "ocid", "cmpid"}
TRACKING_PREFIXES = ("utm_",)


def canonicalize_url(url: str) -> str:
    parts = urlsplit(str(url or "").strip())
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        return ""
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k.lower() not in TRACKING_KEYS and not k.lower().startswith(TRACKING_PREFIXES)]
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), netloc, path, urlencode(query), ""))


def normalize_published(value: str, source_timezone=None) -> dict:
    raw = str(value or "").strip()
    if not raw:
        return {"raw": raw, "iso_utc": None, "ist_date": None, "status": "missing"}
    try:
        dt = date_parser.parse(raw, fuzzy=False)
    except (ValueError, OverflowError, TypeError):
        return {"raw": raw, "iso_utc": None, "ist_date": None, "status": "invalid"}
    if dt.tzinfo is None:
        if source_timezone is None:
            return {"raw": raw, "iso_utc": None, "ist_date": None, "status": "timezone_unknown"}
        dt = dt.replace(tzinfo=source_timezone)
    utc = dt.astimezone(timezone.utc)
    ist = dt.astimezone(__import__("zoneinfo").ZoneInfo("Asia/Kolkata"))
    return {"raw": raw, "iso_utc": utc.isoformat(), "ist_date": ist.date().isoformat(), "status": "ok"}


def parse_rss_atom(payload: bytes, source: str, source_timezone=None) -> dict:
    parsed = feedparser.parse(payload)
    entries = []
    for item in parsed.entries:
        raw_date = item.get("published") or item.get("updated") or ""
        if not raw_date and item.get("published_parsed"):
            raw_date = datetime(*item.published_parsed[:6], tzinfo=timezone.utc).isoformat()
        link = item.get("link", "")
        if not link:
            continue
        entries.append({
            "title": str(item.get("title", "")).strip(),
            "summary": str(item.get("summary", "")).strip(),
            "url": link,
            "canonical_url": canonicalize_url(link),
            "published": normalize_published(raw_date, source_timezone),
            "source": source,
        })
    return {"source": source, "entries": entries, "bozo": bool(parsed.bozo),
            "bozo_exception": str(parsed.bozo_exception)[:300] if parsed.bozo else ""}


RSS_ALLOWED_HOSTS = {
    "www.nseindia.com", "nsearchives.nseindia.com",
    "www.bseindia.com", "beta.bseindia.com", "news.google.com",
}
BSE_ANNOUNCEMENTS_RSS = "https://www.bseindia.com/data/xml/announcements.xml"
BSE_NOTICES_RSS = "https://www.bseindia.com/data/xml/notices.xml"


def build_google_news_rss_url(query: str, recency: str = "7d",
                              hl: str = "en-IN", gl: str = "IN",
                              ceid: str = "IN:en") -> str:
    """Build a free Google News RSS search URL for a company or ticker."""
    query = str(query or "").strip()
    if not query:
        raise ValueError("Google News RSS query cannot be empty")
    if recency not in {"1d", "7d", "30d"}:
        raise ValueError("Google News RSS recency must be 1d, 7d or 30d")
    return "https://news.google.com/rss/search?" + urlencode({
        "q": f"{query} when:{recency}",
        "hl": hl, "gl": gl, "ceid": ceid,
    })


def fetch_rss_feed(url: str, source: str, timeout: int = 25,
                   max_bytes: int = 8_000_000) -> dict:
    """Fetch an allowlisted exchange/Google RSS feed with bounded redirects."""
    current = str(url or "").strip()
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; StockIntelResearch/1.0)",
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
    }
    response = None
    try:
        for _ in range(6):
            parts = urlsplit(current)
            if (parts.scheme != "https" or parts.hostname not in RSS_ALLOWED_HOSTS
                    or parts.username or parts.password or parts.port not in (None, 443)):
                raise ValueError("RSS URL host is not allowlisted")
            response = requests.get(
                current, headers=headers, timeout=timeout, allow_redirects=False,
                stream=True,
            )
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location")
                response.close()
                response = None
                if not location:
                    raise ValueError("RSS redirect omitted its Location header")
                current = urljoin(current, location)
                continue
            response.raise_for_status()
            if response.url:
                final = urlsplit(response.url)
                if final.scheme != "https" or final.hostname not in RSS_ALLOWED_HOSTS:
                    raise ValueError("RSS response redirected outside the allowlist")
            chunks, size = [], 0
            for chunk in response.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                size += len(chunk)
                if size > max_bytes:
                    raise ValueError("RSS response exceeds maximum size")
                chunks.append(chunk)
            payload = b"".join(chunks)
            parsed = parse_rss_atom(payload, source)
            parsed["feed_url"] = current
            parsed["byte_count"] = size
            return parsed
        raise ValueError("RSS feed exceeded maximum redirect count")
    finally:
        if response is not None:
            response.close()


def fetch_bse_announcements_rss(timeout: int = 25) -> dict:
    return fetch_rss_feed(BSE_ANNOUNCEMENTS_RSS, "BSE_ANNOUNCEMENTS", timeout)


def fetch_bse_notices_rss(timeout: int = 25) -> dict:
    return fetch_rss_feed(BSE_NOTICES_RSS, "BSE_NOTICES", timeout)


def fetch_google_news_rss(query: str, recency: str = "7d",
                          timeout: int = 25) -> dict:
    url = build_google_news_rss_url(query, recency=recency)
    return fetch_rss_feed(url, "GOOGLE_NEWS", timeout)


def parse_xbrl_xml_safely(payload: bytes) -> etree._Element:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=False, huge_tree=False)
    return etree.fromstring(payload, parser=parser)


def group_duplicate_news(articles: list[dict], threshold: float = 0.90,
                         max_hours: int = 48) -> list[list[int]]:
    """Group near-duplicate stories only when verified issuer and time agree.

    Each article must carry issuer_id and published_utc (aware ISO timestamp).
    Unknown issuer/date is never auto-grouped with another article.
    """
    if not articles:
        return []
    titles = [re.sub(r"\s+", " ", str(a.get("title", "")).lower()).strip() for a in articles]
    if len(articles) == 1:
        return [[0]]
    parent = list(range(len(articles)))
    nonempty = [i for i, title in enumerate(titles) if title]
    if len(nonempty) < 2:
        return [[i] for i in range(len(articles))]
    try:
        matrix = TfidfVectorizer(ngram_range=(1, 2), lowercase=True).fit_transform(
            [titles[i] for i in nonempty]
        )
        compact_similarities = cosine_similarity(matrix)
    except ValueError:  # Empty vocabulary (e.g. punctuation-only titles).
        return [[i] for i in range(len(articles))]
    similarity_by_pair = {
        (nonempty[i], nonempty[j]): compact_similarities[i, j]
        for i in range(len(nonempty)) for j in range(i + 1, len(nonempty))
    }

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(len(articles)):
        for j in range(i + 1, len(articles)):
            a, b = articles[i], articles[j]
            if not a.get("issuer_id") or a.get("issuer_id") != b.get("issuer_id"):
                continue
            try:
                da = datetime.fromisoformat(a["published_utc"].replace("Z", "+00:00"))
                db = datetime.fromisoformat(b["published_utc"].replace("Z", "+00:00"))
                if da.tzinfo is None or db.tzinfo is None:
                    continue
                hours = abs((da - db).total_seconds()) / 3600
            except (KeyError, ValueError, TypeError):
                continue
            similarity = similarity_by_pair.get((i, j), 0.0)
            if hours <= max_hours and similarity >= threshold:
                ra, rb = find(i), find(j)
                parent[rb] = ra
    groups = {}
    for i in range(len(articles)):
        groups.setdefault(find(i), []).append(i)
    return [v for v in groups.values()]


EVENT_RULES = [
    # More specific risk-relief / risk events precede generic pledge language.
    ("promoter_pledge_release", "risk_reduction_candidate", re.compile(r"\b(pledge released|release of pledge|pledged shares released|encumbrance removed|pledge revoked)\b", re.I)),
    ("promoter_pledge_or_encumbrance", "risk", re.compile(r"\b(pledge|encumbrance|invocation of pledge|creation of pledge|shares pledged)\b", re.I)),
    ("default_or_repayment_failure", "risk", re.compile(r"\b(default|failure to pay|repayment failure|loan recall|wilful defaulter|non[- ]payment of dues)\b", re.I)),
    ("order_cancellation_or_delay", "risk", re.compile(r"\b(order cancelled|contract terminated|order cancellation|project delayed|contract rescinded|work order withdrawn)\b", re.I)),
    ("litigation_or_regulatory", "risk", re.compile(r"\b(litigation|court order|show cause|penalty|regulatory action|insolvency|adjudication order)\b", re.I)),
    ("promoter_stake_sale", "needs_review", re.compile(r"\b(promoter|promoter group).{0,60}\b(sell|sells|selling|sold|disposed|stake sale|divested|offloaded)\b|\b(sell|sells|selling|sold|disposed|divested|offloaded).{0,60}\b(promoter|promoter group)\b", re.I)),
    ("promoter_stake_increase", "ownership_event_candidate", re.compile(r"\b(promoter|promoter group).{0,60}\b(acquired|purchased|stake increase|bought)\b|\b(acquired|purchased|bought).{0,60}\b(promoter|promoter group)\b", re.I)),
    ("order_or_contract", "candidate_positive", re.compile(r"\b(order win|receives? (?:an? )?order|awarded? (?:a )?contract|work order|letter of award|purchase order)\b", re.I)),
    ("capacity_or_capex", "candidate_positive", re.compile(r"\b(capacity expansion|commissioning|capex|capital expenditure|new plant|commercial production commenced)\b", re.I)),
    ("acquisition_or_jv", "needs_review", re.compile(r"\b(acquisition|acquires|joint venture|merger|strategic partnership|partnership|memorandum of understanding|mou)\b", re.I)),
    ("fundraising_or_dilution", "needs_review", re.compile(r"\b(qualified institutions placement|qip|preferential issue|rights issue|fundraising|fund raise|issue of shares|convertible warrants)\b", re.I)),
    ("financial_results", "recalculate_metrics", re.compile(r"\b(financial results|quarterly results|audited results|unaudited results)\b", re.I)),
    ("corporate_action", "neutral_event", re.compile(r"\b(dividend|buyback|stock split|subdivision|bonus issue|rights entitlement)\b", re.I)),
]

def classify_exchange_event(title: str, description: str, *,
                            issuer_verified: bool, source_type: str) -> dict:
    """Classify an exchange event without implying investment attractiveness."""
    if not issuer_verified or source_type.lower() not in {"nse", "bse", "exchange"}:
        return {"event_type": "unclassified", "treatment": "quarantine",
                "reason": "verified exchange issuer identity is required"}
    text = f"{title or ''} {description or ''}"
    for event_type, treatment, pattern in EVENT_RULES:
        if pattern.search(text):
            return {"event_type": event_type, "treatment": treatment,
                    "matched_rule": pattern.pattern,
                    "investment_impact": "not_assessed"}
    return {"event_type": "unclassified", "treatment": "manual_review",
            "reason": "no deterministic rule matched",
            "investment_impact": "not_assessed"}


# Strict schema for optional AI interpretation. Deterministic facts and rules
# remain the source of record; this schema only validates response structure.
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class AIResearchSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    issuer_id: str = Field(min_length=1, max_length=80)
    sentiment: Literal["Positive", "Neutral", "Negative"]
    sentiment_score: int = Field(ge=-100, le=100)
    materiality: Literal["High", "Medium", "Low", "Unknown"]
    factual_claims: list[str] = Field(default_factory=list, max_length=20)
    evidence_urls: list[str] = Field(min_length=1, max_length=10)
    caveats: list[str] = Field(default_factory=list, max_length=20)
