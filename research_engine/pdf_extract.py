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


def locate_statement_pages(pdf_path: str, pages_to_scan: int = 500) -> dict:
    import pypdfium2 as pdfium
    document = pdfium.PdfDocument(pdf_path)
    found = {key: [] for key in STATEMENT_PATTERNS}
    scanned = min(len(document), max(1, int(pages_to_scan)))
    try:
        for index in range(scanned):
            page = document[index]
            textpage = page.get_textpage()
            try:
                text = textpage.get_text_range()
                for key, pattern in STATEMENT_PATTERNS.items():
                    if pattern.search(text):
                        found[key].append(index + 1)
            finally:
                textpage.close()
                page.close()
    finally:
        document.close()
    return {"page_count_scanned": scanned, "matches": found}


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
