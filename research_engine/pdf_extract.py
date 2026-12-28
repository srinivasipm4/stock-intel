"""Two-stage PDF page location and selected-page extraction.

PyMuPDF is deliberately not a mandatory runtime dependency because its AGPL /
commercial licensing must be reviewed. pypdfium2 is used as the optional page
locator; pdfplumber remains the selected-page table/text extractor.
"""
from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

import requests


STATEMENT_PATTERNS = {
    "consolidated_profit_and_loss": re.compile(r"consolidated\s+(?:statement\s+of\s+)?profit\s+and\s+loss|consolidated\s+income\s+statement", re.I),
    "consolidated_balance_sheet": re.compile(r"consolidated\s+balance\s+sheet", re.I),
    "consolidated_cash_flow": re.compile(r"consolidated\s+(?:statement\s+of\s+)?cash\s+flows?", re.I),
    "shareholding_pattern": re.compile(r"shareholding\s+pattern|statement\s+showing\s+shareholding", re.I),
}


def download_public_pdf(url: str, allowed_hosts: set[str], timeout: int = 45,
                       max_bytes: int = 30_000_000) -> dict:
    """Download a PDF from an explicitly allowlisted HTTPS host with bounded redirects."""
    current = str(url or "").strip()
    allowed = {str(host).lower() for host in allowed_hosts}
    if not allowed:
        raise ValueError("At least one allowed PDF host is required")
    response = None
    try:
        for _ in range(6):
            parts = urlsplit(current)
            if (parts.scheme != "https" or parts.hostname not in allowed
                    or parts.username or parts.password or parts.port not in (None, 443)):
                raise ValueError("PDF URL host is not allowlisted")
            response = requests.get(
                current,
                headers={"User-Agent": "Mozilla/5.0 (compatible; StockIntelResearch/1.0)",
                         "Accept": "application/pdf,application/octet-stream;q=0.9,*/*;q=0.5"},
                timeout=timeout, allow_redirects=False, stream=True,
            )
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location")
                response.close()
                response = None
                if not location:
                    raise ValueError("PDF redirect omitted its Location header")
                current = urljoin(current, location)
                continue
            response.raise_for_status()
            final = urlsplit(response.url or current)
            if final.scheme != "https" or final.hostname not in allowed:
                raise ValueError("PDF response redirected outside the allowlist")
            chunks, size = [], 0
            for chunk in response.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                size += len(chunk)
                if size > max_bytes:
                    raise ValueError("PDF response exceeds maximum size")
                chunks.append(chunk)
            payload = b"".join(chunks)
            if not payload.startswith(b"%PDF-"):
                raise ValueError("Downloaded content is not a PDF")
            return {"content": payload, "url": current, "byte_count": size}
        raise ValueError("PDF download exceeded maximum redirect count")
    finally:
        if response is not None:
            response.close()


STATEMENT_EVIDENCE = {
    "consolidated_profit_and_loss": (
        "revenue from operations", "profit before tax", "profit after tax",
        "profit for the year", "total income",
    ),
    "consolidated_balance_sheet": (
        "total assets", "total equity", "total liabilities",
        "total equity and liabilities",
    ),
    "consolidated_cash_flow": (
        # Operating, investing and financing sections use different labels
        # across Indian annual reports. Keep the phrases specific enough to
        # avoid treating a contents-page heading as financial-statement proof.
        "net cash from operating activities",
        "net cash flow from operating activities",
        "net cash generated from operating activities",
        "net cash used in operating activities",
        "cash flows from operating activities",
        "net cash from investing activities",
        "net cash used in investing activities",
        "cash flows from investing activities",
        "net cash from financing activities",
        "net cash used in financing activities",
        "cash flows from financing activities",
        "cash and cash equivalents at the beginning of the year",
        "cash and cash equivalents at the end of the year",
        "net increase in cash and cash equivalents",
        "net decrease in cash and cash equivalents",
    ),
}
STATEMENT_MIN_EVIDENCE = {
    "consolidated_profit_and_loss": 2,
    "consolidated_balance_sheet": 2,
    # Require evidence from at least two distinct cash-flow line items.
    # A heading plus one generic operating-cash phrase is not enough to
    # distinguish a statement page from a contents page or narrative note.
    "consolidated_cash_flow": 2,
}


def score_statement_page_text(statement_key: str, page_text: str) -> int:
    """Count statement-specific line items; table-of-contents headings score zero."""
    if statement_key not in STATEMENT_EVIDENCE:
        raise ValueError(f"Unknown statement key: {statement_key}")
    normalized = re.sub(r"\s+", " ", str(page_text or "").lower())
    return sum(term in normalized for term in STATEMENT_EVIDENCE[statement_key])


def locate_statement_pages(pdf_path: str, pages_to_scan: int = 500) -> dict:
    """Find statement pages using both a heading and statement line-item evidence."""
    import pypdfium2 as pdfium
    document = pdfium.PdfDocument(pdf_path)
    found = {key: [] for key in STATEMENT_PATTERNS}
    heading_matches = {key: [] for key in STATEMENT_PATTERNS}
    evidence_scores = {key: {} for key in STATEMENT_PATTERNS}
    evidence_candidates = {key: [] for key in STATEMENT_PATTERNS}
    scanned = min(len(document), max(1, int(pages_to_scan)))
    try:
        for index in range(scanned):
            page = document[index]
            textpage = page.get_textpage()
            try:
                text = textpage.get_text_range()
                for key, pattern in STATEMENT_PATTERNS.items():
                    if not pattern.search(text):
                        continue
                    page_number = index + 1
                    heading_matches[key].append(page_number)
                    score = score_statement_page_text(key, text)
                    if score >= STATEMENT_MIN_EVIDENCE[key]:
                        found[key].append(page_number)
                        evidence_scores[key][page_number] = score
                    else:
                        relevant_lines = [
                            line.strip() for line in str(text).splitlines()
                            if (
                                re.search(r"(cash|operat|flow|net)", line, re.I)
                                and not pattern.search(line)
                            )
                        ]
                        if relevant_lines:
                            evidence_candidates[key].append({
                                "page": page_number, "score": score,
                                "relevant_lines": relevant_lines[:12],
                            })
            finally:
                textpage.close()
                page.close()
    finally:
        document.close()
    for key in found:
        found[key].sort(key=lambda page_number: (
            -evidence_scores[key][page_number], page_number
        ))
    return {
        "page_count_scanned": scanned,
        "matches": found,
        "heading_matches": heading_matches,
        "evidence_scores": evidence_scores,
        "evidence_candidates": evidence_candidates,
    }


def extract_selected_pages(pdf_path: str, page_numbers: list[int]) -> dict:
    import pdfplumber
    output = []
    with pdfplumber.open(pdf_path) as pdf:
        for page_number in sorted(set(int(p) for p in page_numbers)):
            if page_number < 1 or page_number > len(pdf.pages):
                raise ValueError(f"Page number out of bounds: {page_number}")
            page = pdf.pages[page_number - 1]
            output.append({"page": page_number, "text": page.extract_text() or "",
                           "tables": page.extract_tables() or []})
    return {"pages": output, "count": len(output)}


def extract_scanned_page_ocr(image_path: str) -> str:
    """Optional OCR fallback; requires the pytesseract package and Tesseract binary."""
    import pytesseract
    from PIL import Image
    return pytesseract.image_to_string(Image.open(image_path))
