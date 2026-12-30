"""High-precision issuer matching. Fuzzy similarity creates review candidates only."""
from __future__ import annotations

import re
from rapidfuzz import fuzz

COMMON_OR_AMBIGUOUS_ALIASES = {"sail", "igl", "agi", "on", "it", "all", "one", "the", "can", "yes"}


def normalize_name(value: str) -> str:
    value = re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()
    value = re.sub(r"\b(limited|ltd|private|pvt|public|plc|incorporated|inc|company|co|corporation|corp)\b", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def _safe_alias(alias: str) -> bool:
    value = normalize_name(alias)
    if not value or value in COMMON_OR_AMBIGUOUS_ALIASES:
        return False
    return len(value.replace(" ", "")) >= 6 or len(value.split()) >= 2


def match_article_to_issuer(article: dict, issuers: list[dict],
                             fuzzy_review_threshold: int = 92) -> dict:
    """Exact issuer metadata can verify; fuzzy matching and short tickers only review."""
    title = str(article.get("title") or "")
    body = str(article.get("body") or article.get("summary") or article.get("description") or "")
    searchable = normalize_name(f"{title} {body}")
    article_isin = str(article.get("isin") or "").strip().upper()
    article_symbol = str(article.get("symbol") or "").strip().upper()
    article_exchange = str(article.get("exchange") or "").strip().upper()
    article_company = normalize_name(article.get("company") or "")
    source_type = str(article.get("source_type") or "").strip().lower()
    verified, candidates = [], []

    for issuer in issuers:
        code = str(issuer.get("CODE") or issuer.get("code") or "").strip().upper()
        parts = code.split(":")
        exchange = "BSE" if parts[0] in {"BSE", "BOM"} else parts[0]
        ticker = parts[-1] if parts else ""
        company = str(issuer.get("COMPANY") or issuer.get("company") or issuer.get("STOCK") or "")
        names = [company, str(issuer.get("STOCK") or issuer.get("stock") or "")]
        aliases = issuer.get("ALIASES", issuer.get("aliases", [])) or []
        if isinstance(aliases, str):
            aliases = [x.strip() for x in aliases.split(",")]
        names.extend(str(x) for x in aliases if str(x).strip())
        normalized_names = {normalize_name(x): x for x in names if normalize_name(x)}
        isins = {str(x).strip().upper() for x in (issuer.get("ISINs") or issuer.get("isins") or []) if str(x).strip()}
        if issuer.get("ISIN") or issuer.get("isin"):
            isins.add(str(issuer.get("ISIN") or issuer.get("isin")).strip().upper())

        if article_isin and article_isin in isins:
            verified.append((issuer, "exact_isin"))
            continue

        if article_symbol and article_symbol == ticker and article_exchange == exchange:
            if (not article_company or article_company in normalized_names) and source_type in {"nse", "bse", "exchange"}:
                verified.append((issuer, "exchange_symbol"))
                continue
            if article_company and article_company not in normalized_names:
                continue

        if article_company and article_company in normalized_names:
            if source_type in {"nse", "bse", "exchange"}:
                verified.append((issuer, "exact_source_issuer_name"))
            else:
                candidates.append((issuer, "source_company_field_review", 100))
            continue

        exact_names = [
            (norm, original) for norm, original in normalized_names.items()
            if _safe_alias(original) and f" {norm} " in f" {searchable} "
        ]
        if exact_names:
            # A name appearing in editorial text is not exchange-verified issuer metadata.
            # Keep it as a review candidate to avoid assigning competitor/customer mentions.
            candidates.append((issuer, "distinctive_name_text_review", 100))
            continue

        if ticker and len(ticker) >= 4 and ticker.lower() not in COMMON_OR_AMBIGUOUS_ALIASES:
            if re.search(rf"\b{re.escape(ticker.lower())}\b", searchable):
                candidates.append((issuer, "ticker_only_review", 100))
        for norm, original in normalized_names.items():
            if _safe_alias(original):
                score = fuzz.token_set_ratio(norm, searchable)
                if score >= fuzzy_review_threshold:
                    candidates.append((issuer, "fuzzy_name_review", int(score)))
                    break

    unique_verified = {str(item[0].get("CODE") or item[0].get("code")): item for item in verified}
    if len(unique_verified) == 1:
        issuer, method = next(iter(unique_verified.values()))
        return {"status": "VERIFIED", "issuer": issuer, "method": method,
                "confidence": 100, "alternatives": []}
    if len(unique_verified) > 1:
        return {"status": "AMBIGUOUS", "issuer": None, "method": None,
                "confidence": None, "alternatives": list(unique_verified.values())}
    deduped = {}
    for issuer, method, score in candidates:
        key = str(issuer.get("CODE") or issuer.get("code"))
        prior = deduped.get(key)
        if prior is None or score > prior[2]:
            deduped[key] = (issuer, method, score)
    if deduped:
        return {"status": "REVIEW", "issuer": None, "method": None,
                "confidence": None, "alternatives": list(deduped.values())}
    return {"status": "UNMATCHED", "issuer": None, "method": None,
            "confidence": None, "alternatives": []}
