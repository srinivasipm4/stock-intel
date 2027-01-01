# MainWatchlist tooling-pilot benchmark (read-only)

Benchmark date: 2026-12-29  
Input workbook: user-provided `Stock Analysis(4).xlsx` (not copied into this repository)  
Sheets used: `MainWatchlist`, `News_History`

## Dataset profile

- MainWatchlist issuer rows with unique codes: 192 (including index rows)
- Company rows excluding index instruments: 180
- News_History article records: 413
- Headline records with at least one exact multiword issuer-name/alias mention: 169
- Exact issuer mentions in those headlines: 193

## Method

1. Build aliases from each MainWatchlist row's COMPANY, STOCK and comma-separated ALIASES fields.
2. Treat an exact normalized multiword issuer alias appearing in a headline as a positive label for that issuer.
3. Run the isolated fuzzy candidate matcher on the same headline and aliases.
4. Count candidate predictions against those exact-title labels. Candidates remain unconfirmed and must be corroborated before downstream matching.

This is an exact-title proxy benchmark, not a manually adjudicated article-body gold set. Headlines without an exact issuer alias were excluded rather than automatically labelled negative. It therefore measures precision/recall only on the explicitly identifiable subset.

## Results

| Candidate threshold | True positives | False positives | False negatives | Precision | Recall |
|---:|---:|---:|---:|---:|---:|
| 92 | 193 | 6 | 0 | 96.98% | 100% |
| 94 | 193 | 5 | 0 | 97.47% | 100% |
| 95 | 193 | 1 | 0 | 99.48% | 100% |
| 96 | 193 | 0 | 0 | 100% | 100% |

The default threshold was raised from 92 to 96. Regression tests now cover near-name collisions observed in the workbook, including Steel Authority of India / GAIL, Motilal Oswal / HDFC AMC, and Bharti Airtel / EPL.

## Interpretation and limitations

- The 96 threshold removed all six observed near-name false candidates without losing any of the 193 exact-title issuer mentions.
- Fuzzy matches are still candidates only; the module marks every result as requiring corroboration.
- This benchmark does not establish full-article relevance, sentiment accuracy, or false-negative rates for articles whose issuer is mentioned only in the article body.
- It does not justify automatic stock attribution or production integration.
- A larger manually labelled set with article-body review is still required before any production adoption.
