# Stock_Intelligence formula inventory — 2027-01-02

Source: read-only Google Sheets audit of staging and production, GitHub Actions run [53303175546](https://github.com/srinivasipm4/stock-intel/actions/runs/53303175546). The audit used only the `spreadsheets.readonly` scope. Formula strings below are sanitized of any long IDs. No cells, formulas, formatting or sheet structure were changed.

Both sheets contain the same 19 formula cells in row 2. The only formula differences between staging and production are the News_History upper bounds in S2 and V2:Z2 (staging row 4986; production row 5000).

## Formula ownership and sources

| Cell | Header | Source / behavior |
|---|---|---|
| A2 | Stock_Code | Four-column FILTER spill from MainWatchlist B, R, P, Q into A:D |
| H2 | Technical_Score | Weighted calculation from MainWatchlist B:M, B:K, B:L |
| I2 | News_Sentiment_Score | Copies U (Weighted_News_Sentiment) |
| K2 | Overall_Score | Averages only H and I; conflicts with approved 6-component contract |
| L2 | Rating | Converts K to Strong Bullish/Bullish/Neutral/Bearish/Strong Bearish |
| M2 | Data_Confidence | Uses H, S, E, F, G; omits J and lacks a Stock_Code blank guard |
| N2 | Price_Change | MainWatchlist B/F lookup divided by 100; division currently outside the IF blank guard |
| O2 | Distance_From_52W_High | MainWatchlist B/E/H lookups |
| P2 | Distance_From_52W_Low | MainWatchlist B/E/J lookups |
| Q2 | SMA_Trend | MainWatchlist B/K lookup |
| R2 | Technical_Signal | Derived from Q and N |
| S2 | News_Article_Count | COUNTIF over News_History column F using wildcard ticker matching |
| T2 | News_Sentiment | Average numeric News_History L for exact ticker tokens in F |
| U2 | Weighted_News_Sentiment | Weighted combination of V:Z, normalized to 0–100 |
| V2:Z2 | News time windows | Average News_History L by date window and stock code in F |

## Exact formulas observed in staging

### A2 — Stock_Code (spills into A:D)

```gs
=FILTER({MainWatchlist!B2:B,MainWatchlist!R2:R,MainWatchlist!P2:P,MainWatchlist!Q2:Q},MainWatchlist!B2:B<>"")
```

### H2 — Technical_Score

```gs
=MAP(A2:A251,LAMBDA(code,IF(code="","",IFERROR(0.4*MAX(0,MIN(100,50+250*VLOOKUP(code,MainWatchlist!B:M,12,FALSE)))+0.3*MAX(0,MIN(100,50+2.5*VLOOKUP(code,MainWatchlist!B:K,10,FALSE)))+0.3*VLOOKUP(code,MainWatchlist!B:L,11,FALSE),""))))
```

### I2 — News_Sentiment_Score

```gs
=ARRAYFORMULA(IF(A2:A251="","",IF(U2:U251="","",U2:U251)))
```

### K2 — Overall_Score (current, not approved)

```gs
=MAP(H2:H251,I2:I251,LAMBDA(t,n,IF(COUNT(t,n)=0,"",IF(COUNT(t,n)=1,IF(ISNUMBER(t),t,n),AVERAGE(t,n)))))
```

### L2 — Rating

```gs
=MAP(K2:K251,LAMBDA(score,IF(NOT(ISNUMBER(score)),"",IFS(score>=80,"Strong Bullish",score>=65,"Bullish",score>=45,"Neutral",score>=30,"Bearish",TRUE,"Strong Bearish"))))
```

### M2 — Data_Confidence (current)

```gs
=MAP(H2:H251,S2:S251,E2:E251,F2:F251,G2:G251,LAMBDA(tech,articles,fund,growth,val,IF(COUNTA(tech,articles,fund,growth,val)=0,"",IF(ISNUMBER(tech),40,0)+IF(ISNUMBER(articles),IF(articles>=5,30,IF(articles>=2,20,IF(articles>=1,10,0))),0)+IF(ISNUMBER(fund),10,0)+IF(ISNUMBER(growth),10,0)+IF(ISNUMBER(val),10,0))))
```

### N2 — Price_Change (current; blank-key spill defect)

```gs
=ARRAYFORMULA(IF(A2:A="","",IFERROR(VLOOKUP(A2:A,{MainWatchlist!B2:B,MainWatchlist!F2:F},2,FALSE),""))/100)
```

Proposed correction, not applied:

```gs
=ARRAYFORMULA(IF(A2:A="","",IFERROR(VLOOKUP(A2:A,{MainWatchlist!B2:B,MainWatchlist!F2:F},2,FALSE)/100,"")))
```

### O2 — Distance_From_52W_High

```gs
=ARRAYFORMULA(IF(A2:A="","",IFERROR((VLOOKUP(A2:A,{MainWatchlist!B2:B,MainWatchlist!E2:E},2,FALSE)*0+VLOOKUP(A2:A,{MainWatchlist!B2:B,MainWatchlist!H2:H},2,FALSE)-VLOOKUP(A2:A,{MainWatchlist!B2:B,MainWatchlist!E2:E},2,FALSE))/VLOOKUP(A2:A,{MainWatchlist!B2:B,MainWatchlist!H2:H},2,FALSE),"")))
```

### P2 — Distance_From_52W_Low

```gs
=ARRAYFORMULA(IF(A2:A="","",IFERROR((VLOOKUP(A2:A,{MainWatchlist!B2:B,MainWatchlist!E2:E},2,FALSE)-VLOOKUP(A2:A,{MainWatchlist!B2:B,MainWatchlist!J2:J},2,FALSE))/VLOOKUP(A2:A,{MainWatchlist!B2:B,MainWatchlist!J2:J},2,FALSE),"")))
```

### Q2 — SMA_Trend

```gs
=ARRAYFORMULA(IF(A2:A="","",IFERROR(IF(VALUE(VLOOKUP(A2:A,{MainWatchlist!B2:B,MainWatchlist!K2:K},2,FALSE))>0,"Above SMA",IF(VALUE(VLOOKUP(A2:A,{MainWatchlist!B2:B,MainWatchlist!K2:K},2,FALSE))<0,"Below SMA","At SMA")),"")))
```

### R2 — Technical_Signal

```gs
=ARRAYFORMULA(IF(A2:A="","",IF((Q2:Q="Above SMA")*(N2:N>0),"Bullish",IF((Q2:Q="Below SMA")*(N2:N<0),"Bearish","Neutral"))))
```

### S2 — News_Article_Count

Staging:

```gs
=MAP(A2:A251,LAMBDA(code,IF(code="","",COUNTIF(News_History!F$2:F$4986,"*"&REGEXREPLACE(code,"^NSE:","")&"*"))))
```

Production differs only by the range end: `News_History!F$2:F$5000`.

### T2 — News_Sentiment

```gs
=MAP(A2:A,LAMBDA(code,IF(code="","",IFERROR(AVERAGE(FILTER(News_History!L$2:L,REGEXMATCH(News_History!F$2:F,"(^|, )"&code&"(, |$)"),ISNUMBER(News_History!L$2:L))),""))))
```

### U2 — Weighted_News_Sentiment

```gs
=MAP(V2:V251,W2:W251,X2:X251,Y2:Y251,Z2:Z251,LAMBDA(a,b,c,d,e,IFERROR((100+SUM(IFERROR(a*0.4,0),IFERROR(b*0.25,0),IFERROR(c*0.2,0),IFERROR(d*0.1,0),IFERROR(e*0.05,0))/SUM(IF(ISNUMBER(a),0.4,0),IF(ISNUMBER(b),0.25,0),IF(ISNUMBER(c),0.2,0),IF(ISNUMBER(d),0.1,0),IF(ISNUMBER(e),0.05,0)))/2,"")))
```

### V2 — News_24h

```gs
=MAP(A2:A251,LAMBDA(code,IF(code="","",IFERROR(AVERAGE(FILTER(News_History!L$2:L$4986,ISNUMBER(News_History!L$2:L$4986),REGEXMATCH(News_History!F$2:F$4986,"(^|, )NSE:"&REGEXREPLACE(code,"^NSE:","")&"(, |$)"),News_History!A$2:A$4986>=TODAY()-1,News_History!A$2:A$4986<=TODAY())),""))))
```

### W2 — News_2_3d

```gs
=MAP(A2:A251,LAMBDA(code,IF(code="","",IFERROR(AVERAGE(FILTER(News_History!L$2:L$4986,ISNUMBER(News_History!L$2:L$4986),REGEXMATCH(News_History!F$2:F$4986,"(^|, )NSE:"&REGEXREPLACE(code,"^NSE:","")&"(, |$)"),News_History!A$2:A$4986<TODAY()-1,News_History!A$2:A$4986>=TODAY()-3)),""))))
```

### X2 — News_4_7d

```gs
=MAP(A2:A251,LAMBDA(code,IF(code="","",IFERROR(AVERAGE(FILTER(News_History!L$2:L$4986,ISNUMBER(News_History!L$2:L$4986),REGEXMATCH(News_History!F$2:F$4986,"(^|, )NSE:"&REGEXREPLACE(code,"^NSE:","")&"(, |$)"),News_History!A$2:A$4986<TODAY()-3,News_History!A$2:A$4986>=TODAY()-7)),""))))
```

### Y2 — News_8_90d

```gs
=MAP(A2:A251,LAMBDA(code,IF(code="","",IFERROR(AVERAGE(FILTER(News_History!L$2:L$4986,ISNUMBER(News_History!L$2:L$4986),REGEXMATCH(News_History!F$2:F$4986,"(^|, )NSE:"&REGEXREPLACE(code,"^NSE:", "")&"(, |$)"),News_History!A$2:A$4986<TODAY()-7,News_History!A$2:A$4986>=TODAY()-90)),""))))
```

### Z2 — News_91_365d

```gs
=MAP(A2:A251,LAMBDA(code,IF(code="","",IFERROR(AVERAGE(FILTER(News_History!L$2:L$4986,ISNUMBER(News_History!L$2:L$4986),REGEXMATCH(News_History!F$2:F$4986,"(^|, )NSE:"&REGEXREPLACE(code,"^NSE:", "")&"(, |$)"),News_History!A$2:A$4986<TODAY()-90,News_History!A$2:A$4986>=TODAY()-365)),""))))
```

Production V2:Z2 use the same formulas with the three News_History ranges ending at row 5000 instead of row 4986.

## Verified source headers and actual News_History extent

MainWatchlist A:R headers were read directly from both workbooks: A SNO, B CODE, C STOCK, D QTY, E PRICE, F Change, G Day High, H 52 Week High, I Day Low%, J 52 Wk Low, K SMA, L 52WK Range, M Weekly % Change, N PE, O Volume, P Sector, Q Industry, R COMPANY.

News_History A:L headers: A Published_Date, B Collected_Date, C Headline, D Source, E Article_URL, F Matched_Stock_Codes, G Matched_Stock_Names, H Relevance_Score, I Alert_Status, J Last_Analysed_Date, K AI_Sentiment, L AI_Sentiment_Score.

| Audit field | Staging | Production |
|---|---:|---:|
| News_History grid rows | 986 | 1000 |
| Last nonblank Published_Date (A) | 692 | 692 |
| Last nonblank Matched_Stock_Codes (F) | 694 | 692 |
| Last nonblank AI_Sentiment_Score (L) | 544 | 544 |
| Rows after 4986 with A/F/L data | 0 | 0 |

Staging rows 693–694 have F values but no A date. S2 counts column F without checking A, so those partial rows can affect News_Article_Count. They were not changed or deleted. The fixed formula endpoints 4986/5000 are far beyond the current grid and populated rows; they cover all current data but are inconsistent and unnecessarily oversized. No current data truncation was found.

V2 uses `TODAY()-1` through `TODAY()`, so its “News_24h” label describes a calendar-day window, not a rolling last-24-hours window. W:Z also use calendar-day boundaries.

## Important interpretation notes

- `Stock_Code` is sourced from MainWatchlist B; Company, Sector and Industry are the other three columns in the A2 spill. Do not write to A:D.
- Technical_Score is already a 0–100 composite from MainWatchlist. News_Sentiment_Score copies the 0–100 Weighted_News_Sentiment.
- `News_Sentiment` (T) and the time-window fields (V:Z) are raw sentiment averages; `Weighted_News_Sentiment` (U) remaps their weighted average to 0–100.
- `Price_Change` is a decimal ratio (e.g. 0.01 means 1%), not percentage points. The current formula produces 35,876 numeric zeros after the last Stock_Code because it divides the blank IF result by 100.
- The formula-owned columns are A:D and H:Z. E:G and J are the only blank, formula-free score input columns observed.
- The current K2 formula is not the approved weighted score. Do not rely on current Overall_Score/Rating values as final until K2 is corrected in a separately tested staging change.
- Formula cells returning `""` are still formulas. `COUNTA` can count those results, which explains the extra Data_Confidence values beyond the stock list.
- The 35,876 rows after row 193 are formula spill, not stock rows. Never clear them as a cleanup step.
