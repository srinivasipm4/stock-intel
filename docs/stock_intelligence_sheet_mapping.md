# Stock_Intelligence sheet schema mapping

## Verification record

The staging and production `Stock_Intelligence` tabs were inspected read-only on 2027-01-02 using the Google Sheets `spreadsheets.readonly` scope (GitHub Actions run 53303175546). Both returned the same 26 headers, row/key counts and value shapes. Exact sanitized row-2 formulas and source ranges were captured in the accompanying formula inventory. No cells, formulas, formatting or sheet structure were changed.

The repository has no `Stock_Intelligence` writer or existing upsert implementation. Column A is a formula-generated candidate lookup key, not an existing application upsert key. The observed formula/value contract is recorded below; intended scoring semantics are separately marked as approved or unresolved. Do not add a sheet writer or write staging data until the offline row-builder and upsert regression tests pass.

## Header mapping

| Column | Header | Label-based field meaning |
| ---: | --- | --- |
| A | Stock_Code | Stock identifier |
| B | Company | Company name |
| C | Sector | Sector classification |
| D | Industry | Industry classification |
| E | Fundamental_Score | Fundamental score |
| F | Growth_Score | Growth score |
| G | Valuation_Score | Valuation score |
| H | Technical_Score | Technical score |
| I | News_Sentiment_Score | News sentiment score |
| J | Sector_Strength_Score | Sector strength score |
| K | Overall_Score | Overall score |
| L | Rating | Overall rating label |
| M | Data_Confidence | Data confidence indicator |
| N | Price_Change | Price movement |
| O | Distance_From_52W_High | Distance from 52-week high |
| P | Distance_From_52W_Low | Distance from 52-week low |
| Q | SMA_Trend | Simple moving average trend |
| R | Technical_Signal | Technical signal |
| S | News_Article_Count | News article count |
| T | News_Sentiment | News sentiment label or content |
| U | Weighted_News_Sentiment | Weighted news sentiment |
| V | News_24h | News field for the last 24 hours |
| W | News_2_3d | News field for the 2–3 day window |
| X | News_4_7d | News field for the 4–7 day window |
| Y | News_8_90d | News field for the 8–90 day window |
| Z | News_91_365d | News field for the 91–365 day window |

## Read-only value-shape audit (2027-01-02)

The staging and production spreadsheets were both inspected read-only using the Google Sheets `spreadsheets.readonly` OAuth scope. Both returned the same observed structure and value counts. No cells, formulas, formatting, or sheet structure were changed.

### Key and row alignment

- Column A (`Stock_Code`) contains 192 nonblank text identifiers in rows 2–193; all 192 are unique. A formula is present in A2. This is a candidate identifier, not an approved upsert key: the formula source and ownership must be preserved, and the application currently has no writer.
- Column B (`Company`) has 191 text values; columns C and D each have 192 text values.
- `Data_Confidence` has 250 numeric formula results through row 251, so 58 results extend beyond the Stock_Code range. All 58 extra results are zero. M2 uses MAP over H2:H251, S2:S251 and E2:G251, with COUNTA to detect empty inputs but no Stock_Code guard. This is consistent with formula-generated empty strings being treated as populated inputs.
- `Price_Change` has 36,068 numeric formula results through row 36,069. N2 contains an ARRAYFORMULA/VLOOKUP over the open-ended A2:A range. The formula applies `/100` after the IF expression, so blank keys are converted to numeric zero. The audit found 35,876 zero results beyond the last Stock_Code row (plus four zero results within rows 2–193).
- The read-only audit counted 35,876 rows with a blank Stock_Code and at least one other value or formula. This is the Price_Change formula spill, not 35,876 independent stock records. Do not clear the spill or change the formulas without a controlled staging test.

### Observed value types and completeness

| Column(s) | Observed shape |
| --- | --- |
| A | 192 text identifiers; formula at A2; unique in the observed populated range |
| B | 191 text values |
| C–D | 192 text values each |
| E–G, J | Entirely blank; no formula cells detected |
| H | 188 numeric values; formula at H2 |
| I | 176 numeric values; formula at I2; formula result blank |
| K | 191 numeric values; formula at K2 |
| L | 191 text values; formula at L2 |
| M | 250 numeric values, range 0–70; formula at M2; extends 58 rows beyond the key range |
| N | 36,068 numeric values, range -0.0555 to 0.0925; formula at N2; populated through row 36,069 |
| O–P | 192 numeric values each; formulas at O2 and P2 |
| Q | 189 text values; formula at Q2 |
| R | 192 text values; formula at R2 |
| S | 192 numeric values, range 0–177; formula at S2 |
| T | 186 numeric values, range -5.23256 to 5.72581; formula at T2; formula result blank |
| U | 176 numeric values, range 45.5426–53.6139; formula at U2; formula result blank |
| V–W | Entirely blank; formulas at V2 and W2 return blank |
| X | 176 numeric values, range -12.5 to 12.5; formula at X2; formula result blank |
| Y | 176 numeric values, range -6.07143 to 6.33929; formula at Y2; formula result blank |
| Z | Entirely blank; formula at Z2 returns blank |

The audit distinguishes blank cells from formula cells whose evaluated result is blank. It does not infer units or business meaning from numeric ranges. In particular, `News_Sentiment`, `Weighted_News_Sentiment`, `News_4_7d`, and `News_8_90d` contain numeric values despite the label-only descriptions in the header mapping.

### Formula and write-safety findings

- Formula cells were observed in row 2 of A, H, I, K–Z. B–D contain values without formulas; E–G and J are blank without formulas.
- Several formulas are array-producing even though there is only one formula cell in row 2: A2 uses FILTER; I2, N2, O2, P2, Q2 and R2 use ARRAYFORMULA; H2, K2, L2, M2, S2–Z2 use MAP (among other functions). The evaluated result ranges must therefore be distinguished from individual formula cells.
- A2 uses a FILTER formula over the MainWatchlist source to generate the Stock_Code list. Its output ends at row 193 (192 codes).
- N2 uses ARRAYFORMULA/VLOOKUP over the open-ended A2:A range and divides the result by 100 after the IF expression. The audit confirmed 35,876 zero outputs below row 193, consistent with blank keys being coerced to numeric zero.
- M2 uses MAP over rows 2–251 and COUNTA across formula-fed inputs. The audit confirmed 58 zero outputs in rows 194–251, where Stock_Code is blank. Add a Stock_Code blank guard before evaluating the confidence formula if this is corrected.
- Suggested staging-only formula corrections should keep blank keys blank: move the Price_Change division inside its IFERROR branch, and include Stock_Code as an input to the Data_Confidence MAP with an early blank-key return. These corrections have not been applied.
- The formula source ranges and intended row alignment must be verified before a writer is designed. No formulas have been changed.
- The 192 populated Stock_Code values are unique, but column A is formula-driven. Do not write into A or assume a row-append/upsert policy from uniqueness alone.
- No repository code writes to the `Stock_Intelligence` tab. The existing documentation is a header mapping, not an implemented or verified writer contract.
- The origin and intended meaning of the 35,876 keyless populated rows, the 58 extra Data_Confidence values, the formula references, numeric units, score scales, and null semantics remain unresolved. Preserve these cells while tracing their source.


## Approved score contract and current formula conflict

The following scoring rules were agreed on 2027-01-02:

- Every component score uses a 0–100 scale: 0 bearish, 50 neutral, 100 bullish.
- Component weights: Fundamental 20%, Growth 30%, Valuation 10%, Technical 15%, News Sentiment 15%, Sector Strength 10%.
- Calculate `Overall_Score` only when at least 4 of 6 component scores are present and the available components cover at least 60% of the original total weight. Otherwise return `Insufficient Data`.
- Missing components are not zero. When eligibility is met, normalize the weighted sum by the weights of the available components.
- `Data_Confidence` is a separate completeness/freshness/reliability indicator; it must not be substituted for a missing component or folded into `Overall_Score`.

**Critical mismatch:** the live K2 formula currently averages only H (Technical_Score) and I (News_Sentiment_Score). It ignores E, F, G and J and has no 4-of-6 / 60%-coverage eligibility rule. With only H and I populated, the available weight is 30% and only 2 of 6 components, so the 191 current numeric Overall_Score results do not satisfy the agreed contract. The current L2 rating is therefore based on an ineligible overall score. Do not treat these values as valid final weighted scores.

The current H2 formula calculates Technical_Score from MainWatchlist inputs. I2 simply copies U (Weighted_News_Sentiment). E, F, G and J are blank input columns with no formulas. The intended calculation methods for Fundamental, Growth, Valuation and Sector Strength remain to be defined and validated; do not invent them in the row-builder.

## Exact formula/source audit

The exact sanitized formulas and source ranges are captured in `docs/stock_intelligence_formula_inventory_2027-01-02.md`. Key findings:

- A2 is a four-column array formula that spills across A:D from `MainWatchlist` columns B, R, P and Q. Therefore B:D are formula-owned spill results even though only A2 contains a formula cell.
- H2 derives Technical_Score from MainWatchlist B:M, B:K and B:L lookups.
- I2 copies U2:U251; U2 computes a normalized weighted news sentiment from V:Z using 40%, 25%, 20%, 10% and 5% weights.
- K2 averages only H and I. This is the critical conflict described above.
- M2 computes Data_Confidence from H, S, E, F and G; it omits J and does not guard blank Stock_Code rows.
- N2 applies `/100` outside the IF expression. Google Sheets converts the empty-string branch to numeric zero, producing 35,876 keyless zero results. The safe formula shape is to keep division inside the nonblank-key branch, e.g. `=ARRAYFORMULA(IF(A2:A="","",IFERROR(VLOOKUP(A2:A,{MainWatchlist!B2:B,MainWatchlist!F2:F},2,FALSE)/100,"")))`. This is a proposed correction only; it has not been applied.
- S2 counts news articles using wildcard substring matching on News_History column F. T2 averages numeric sentiment from News_History column L for exact stock-code token matches. V:Z average News_History column L over the stated date windows.
- Staging and production formulas are identical except for the fixed News_History end row: S2 and V:Z use row 4986 in staging and row 5000 in production. T2 uses open-ended ranges in both. Verify the News_History last populated row and replace fixed limits with a safe dynamic range in a separately tested staging change; do not silently harmonize production and staging.

## Source-sheet verification — 2027-01-02

The same read-only audit verified the source headers used by the formulas.

**MainWatchlist A:R:** A SNO; B CODE; C STOCK; D QTY; E PRICE; F Change; G Day High; H 52 Week High; I Day Low%; J 52 Wk Low; K SMA; L 52WK Range; M Weekly % Change; N PE; O Volume; P Sector; Q Industry; R COMPANY.

This confirms the formula mapping: A:D are sourced from MainWatchlist B/R/P/Q; H uses M/K/L; N uses F; O uses E/H; P uses E/J; Q uses K. The Stock_Intelligence formula dependencies are therefore consistent with these actual header labels.

**News_History A:L:** A Published_Date; B Collected_Date; C Headline; D Source; E Article_URL; F Matched_Stock_Codes; G Matched_Stock_Names; H Relevance_Score; I Alert_Status; J Last_Analysed_Date; K AI_Sentiment; L AI_Sentiment_Score.

Read-only row audit:
- Staging grid: 986 rows; last nonblank A (Published_Date) row 692; F (Matched_Stock_Codes) row 694; L (AI_Sentiment_Score) row 544.
- Production grid: 1000 rows; last nonblank A row 692; F row 692; L row 544.
- Staging has two rows (693–694) with a stock-code field but no article date. The News_Article_Count formula S2 reads F only, so these incomplete rows may be counted. They were not modified or deleted; their origin needs inspection before any cleanup.
- The S2 and V:Z formula ranges ending at row 4986 (staging) and 5000 (production) extend well beyond the current grid and last populated rows. Both ranges cover all currently observed rows, so there is no present truncation. The differing bounds are stale formula drift, not a current missing-data defect. Prefer a tested dynamic/open-ended range in a later staging-only formula change.
- V2's label is News_24h, but its formula uses `TODAY()-1` through `TODAY()`, not `NOW()`. It is a calendar-date window, not a true rolling 24-hour window. W:Z are also calendar-day windows.

## Writer boundary and upsert status

- The 192 nonblank Stock_Code values in A2:A193 are unique in both spreadsheets. A2 is formula-generated from MainWatchlist, so the application must never write to A or append a new Stock_Intelligence row.
- No application code currently writes to this sheet; therefore there is no existing upsert key or implemented update/append behavior to preserve.
- The proposed restricted writer boundary is E, F, G and J only, matched to an existing row by Stock_Code. It must fail closed if the key is missing or duplicated, and must preserve all formula-owned columns A:D and H:Z.
- The offline row-builder is implemented in `stock_intelligence_contract.py` with regression tests in `tests/test_stock_intelligence_contract.py`. It validates finite numeric scores in [0,100], emits only blank E/F/G/J cells, never overwrites existing values, omits missing inputs rather than coercing them to zero, and fails closed on missing/duplicate Stock_Code or formula-owned target cells. It performs no Google Sheets writes. The four component-score calculation methods and AI output schema remain undefined and are not invented by this helper.
- No staging or production write is authorized by this audit. The 35,876 keyless rows are formula spill, not stock records; do not clear them.

## Safe next step

The read-only audit is complete for both staging and production, including exact formula/source capture. The pure offline row-builder and weighted-score eligibility helper are now implemented and covered by unit tests; they do not connect to Google Sheets. Next, define and approve the individual Fundamental/Growth/Valuation/Sector Strength scoring methods and AI output schema, then build an isolated staging-only writer and test its backup/rollback. Production remains untouched.
