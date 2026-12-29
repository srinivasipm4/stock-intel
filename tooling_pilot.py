"""Isolated experiments for selected news/financial data libraries.

These helpers are not wired into stock-intel.py. They are benchmark targets
for labelled samples and offline fixtures before production adoption.
"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from urllib.parse import urlsplit
from typing import Literal

import pandas as pd
import spacy
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from rapidfuzz import fuzz


OFFICIAL_EXTRACTION_HOSTS = {
    "pib.gov.in",
    "rbi.org.in",
    "sebi.gov.in",
    "mospi.gov.in",
    "data.gov.in",
}


class NewsEvidenceRecord(BaseModel):
    """Validated metadata for a source item before downstream processing."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=3, max_length=500)
    source_name: str = Field(min_length=2, max_length=150)
    source_url: str = Field(min_length=12, max_length=1000)
    published_at: str | None = Field(default=None, max_length=80)
    matched_stock_code: str | None = Field(default=None, max_length=40)
    match_type: Literal["direct_company", "specific_sector", "macro_context", "unmatched"]
    source_type: Literal["exchange", "official_government", "licensed_api", "publisher_rss", "other"]

    @field_validator("source_url")
    @classmethod
    def validate_https_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise ValueError("source_url must be an absolute HTTPS URL")
        return value


class NormalizedFinancialFact(BaseModel):
    """A validated financial fact candidate; not automatically approved for storage."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    issuer_id: str = Field(min_length=4, max_length=80)
    issuer_scheme: str = Field(min_length=3, max_length=500)
    concept_qname: str = Field(min_length=2, max_length=300)
    value: Decimal
    period_type: Literal["instant", "duration"]
    instant_date: date | None = None
    period_start: date | None = None
    period_end: date | None = None
    unit_measures: list[str] = Field(min_length=1, max_length=4)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    consolidation_basis: Literal["consolidated", "standalone", "unknown"] = "unknown"
    decimals: str | None = Field(default=None, max_length=20)
    taxonomy_url: str | None = Field(default=None, max_length=1000)
    validation_status: Literal["candidate", "validated", "rejected"] = "candidate"

    @model_validator(mode="after")
    def validate_period_shape(self):
        if self.period_type == "instant":
            if self.instant_date is None or self.period_start is not None or self.period_end is not None:
                raise ValueError("instant facts require instant_date only")
        else:
            if self.period_start is None or self.period_end is None or self.instant_date is not None:
                raise ValueError("duration facts require period_start and period_end only")
            if self.period_start > self.period_end:
                raise ValueError("period_start cannot be after period_end")
        if self.validation_status == "validated" and self.consolidation_basis == "unknown":
            raise ValueError("a validated fact must have an identified consolidation basis")
        return self


def _normalise_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def fuzzy_company_candidates(
    article_text: str,
    aliases_by_code: dict[str, list[str]],
    *,
    min_score: float = 92.0,
    max_candidates: int = 5,
) -> list[dict]:
    """Return conservative fuzzy candidates only; never confirms issuer identity.

    Exact ticker/legal-name checks and exchange issuer metadata remain primary.
    A fuzzy candidate must be corroborated before it can be treated as a match.
    """
    text = _normalise_text(article_text)
    if not text:
        return []

    candidates = []
    for code, aliases in aliases_by_code.items():
        best_score = 0.0
        best_alias = ""
        for alias in aliases or []:
            normalized_alias = _normalise_text(alias)
            # Avoid matching short/generic aliases such as "IT", "ABC", or "India".
            if len(normalized_alias) < 7 or len(normalized_alias.split()) < 2:
                continue
            score = float(fuzz.partial_ratio(normalized_alias, text))
            if score > best_score:
                best_score, best_alias = score, alias
        if best_score >= min_score:
            candidates.append({
                "stock_code": str(code),
                "alias": best_alias,
                "score": round(best_score, 2),
                "requires_corroboration": True,
            })

    candidates.sort(key=lambda item: (-item["score"], item["stock_code"]))
    return candidates[:max(1, int(max_candidates))]


def build_spacy_alias_matcher(aliases_by_code: dict[str, list[str]]):
    """Create a lightweight spaCy EntityRuler; no downloaded NER model required."""
    nlp = spacy.blank("en")
    ruler = nlp.add_pipe("entity_ruler", config={"overwrite_ents": True})
    patterns = []
    for stock_code, aliases in aliases_by_code.items():
        for alias in aliases or []:
            name = str(alias).strip()
            if len(name) >= 3:
                patterns.append({"label": "ORG", "pattern": name, "id": str(stock_code)})
    ruler.add_patterns(patterns)
    return nlp


def extract_official_article_text(url: str, html: str, *, max_chars: int = 20_000) -> str:
    """Extract supplied HTML only from selected official government domains.

    This function does not make a network request or crawl a page. The caller
    must separately establish that it is authorised to obtain the HTML.
    """
    parsed = urlsplit(str(url or ""))
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError("Only absolute HTTPS URLs are accepted")
    host = parsed.hostname.lower()
    allowed = any(host == domain or host.endswith("." + domain) for domain in OFFICIAL_EXTRACTION_HOSTS)
    if not allowed:
        raise ValueError("Article extraction is restricted to the official-domain allowlist")
    if not isinstance(html, str) or not html.strip() or len(html) > 1_000_000:
        raise ValueError("HTML must be non-empty and no larger than 1 MB")

    import trafilatura

    extracted = trafilatura.extract(
        html,
        output_format="txt",
        include_comments=False,
        include_tables=True,
        favor_precision=True,
    )
    return (extracted or "").strip()[:max(1, int(max_chars))]


def calculate_volume_metrics(volumes, *, average_window: int = 20) -> dict:
    """Calculate deterministic latest-vs-prior-session and prior-N-session metrics."""
    series = pd.to_numeric(pd.Series(volumes), errors="coerce").dropna()
    window = max(1, int(average_window))
    if len(series) < window + 1:
        return {
            "available": False,
            "reason": f"Need at least {window + 1} valid sessions.",
            "latest_volume": None,
            "previous_session_volume": None,
            "average_previous_sessions": None,
            "change_vs_previous_session_pct": None,
            "change_vs_average_pct": None,
        }

    latest = float(series.iloc[-1])
    previous = float(series.iloc[-2])
    prior = series.iloc[-(window + 1):-1]
    average = float(prior.mean())
    pct_previous = ((latest - previous) / previous * 100.0) if previous else None
    pct_average = ((latest - average) / average * 100.0) if average else None
    return {
        "available": True,
        "reason": "",
        "latest_volume": latest,
        "previous_session_volume": previous,
        "average_previous_sessions": average,
        "change_vs_previous_session_pct": pct_previous,
        "change_vs_average_pct": pct_average,
    }
