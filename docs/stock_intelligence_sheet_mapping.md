# Stock_Intelligence sheet schema mapping

## Verification record

The staging spreadsheet tab Stock_Intelligence was inspected read-only on 2027-01-01. Its row 1 contains the 26 headers below in this exact order. No cells were changed.

This records the verified header-to-column mapping only. The repository has no Stock_Intelligence writer, so the current code does not establish value sources, formulas, types, null handling, or update keys for these fields. The descriptions below group fields by their labels; they are not evidence of a verified write contract. Do not add a writer or write staging data until those value semantics and the stock key/upsert policy have been checked against the existing sheet contents and intended application behavior.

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

## Safe next step

Before implementing a writer, inspect existing staging rows read-only and verify the expected value encoding and source for each field, the unique stock key, whether rows are updated or appended, and whether formulas or formatting occupy any target cells. Then add an offline row-builder and upsert regression tests before any staging write. Production remains outside this verification.
