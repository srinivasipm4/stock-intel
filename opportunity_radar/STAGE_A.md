# Opportunity Radar — Stage A

## Isolation contract

This is a separate discovery pipeline inside its own package and manual workflow. It must not import or call `stock-intel.py`, connect to the existing Google Sheet, send Telegram messages, change Stock Intelligence schedules, or consume Stock Intelligence AI-provider quotas.

## Stage A objective

Build a defensible all-market NSE/BSE listed-company universe and a source-attributed collection layer for official announcements and broad news. The universe must extend beyond MainWatchlist. Company identity is based on ISIN where available; names and ticker similarity are never sufficient to merge two issuers.

## Current implementation slice

- Parse NSE equity-master CSV layouts and preserve series.
- Parse BSE scrip-master CSV layouts and retain equity securities only.
- Merge cross-listed records only on exact ISIN; preserve separate exchange listings and original identifiers.
- Parse RSS 2.0 and Atom headline metadata with source URL, article URL, normalized publication timestamp and deterministic content hash.
- Fail closed on malformed/empty masters rather than replacing a known-good universe with an empty result.

## Source qualification still required before unattended collection

1. NSE listed-equity master: use the official NSE archive/security-list download and verify current headers, coverage (main board and SME), and update cadence.
2. BSE master: BSE documents a dated `BSE_EQ_SCRIP_DDMMYYYY.csv` security master and its fields, including scrip code, instrument code, name, ISIN and security type. A stable public download endpoint and permitted automated-use terms have not yet been verified. Do not guess an endpoint.
3. Official announcements: qualify NSE and BSE feeds/pages by event coverage, attachment links, publication timestamps, deduplication and permitted access.
4. Broad news: qualify RSS/Tavily/Marketaux sources separately. Preserve provider/source provenance; do not infer issuer identity from a broad group mention.

## Data contract (proposed)

Each issuer record:
- canonical identity: ISIN when available; otherwise exchange + symbol (unresolved identity, never fuzzy-merged)
- legal/company names and aliases (aliases require evidence)
- one or more exchange listings, symbols, series, scrip codes and source snapshot timestamp
- source URL, retrieval timestamp, source checksum and validation status

Each announcement/news record:
- source/provider, source URL, article/document URL, published timestamp, retrieved timestamp
- headline/title, content hash, attachment metadata and extraction status
- candidate issuer matches separated from verified issuer matches
- match evidence and confidence; ambiguous matches remain unassigned for review

## Acceptance gates

- Reconcile NSE and BSE records using exact ISIN and preserve unmatched records.
- Report counts by exchange, series/security type, missing ISIN and duplicate ISIN.
- Demonstrate no cross-issuer merges in a labelled collision test set (e.g. similar abbreviations and group-company names).
- Every collected item has source provenance and stable deduplication key.
- Bad/empty source responses cannot overwrite the last known-good snapshot.
- No Telegram, no Google Sheets writes, no AI inference, no production workflow changes in Stage A.

## Next Stage A work

- Verify current official NSE/BSE master download mechanics and usage terms.
- Add snapshot persistence and reconciliation report.
- Add source adapters only after each endpoint and its permitted automated use are verified.
- Add an isolated `workflow_dispatch` smoke workflow after the source adapters are qualified. No scheduled trigger in Stage A.
