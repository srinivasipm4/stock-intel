/**
 * Indian Stock Intelligence — additive Apps Script patch.
 *
 * IMPORTANT:
 * 1. Back up the current deployed Apps Script project first.
 * 2. In the existing doPost(e), add these routes after the existing
 *    `if (data.type === "news") { return saveNewsArticle(data); }` route:
 *
 *    if (data.type === "news_batch") {
 *      return saveNewsArticlesBatch(data);
 *    }
 *    if (data.type === "provider_usage_reserve") {
 *      return reserveProviderCredit(data);
 *    }
 *
 * 3. Paste the two functions below into the same Apps Script project.
 * 4. Deploy a new web-app version and verify both routes with test payloads.
 *
 * The existing price-alert, daily-batch and single-news routes are not changed.
 */

/**
 * Atomically reserves one Tavily Basic-search credit for the current IST day.
 *
 * Shared by the 10-minute Watchlist alert job and the evening MainWatchlist
 * enrichment. Daily project ceiling = 8 Basic credits: five reserved for
 * MainWatchlist and three for intraday Watchlist alerts. This keeps worst-case
 * use to 248 credits in a 31-day month, below the 1,000-credit free allowance.
 */
function reserveProviderCredit(data) {
  const provider = String(data.provider || "").trim().toUpperCase();
  if (provider !== "TAVILY" && provider !== "NEWSDATA.IO") {
    return jsonResponse({
      success: false,
      allowed: false,
      error: "Unsupported provider."
    });
  }

  const lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) {
    return jsonResponse({
      success: false,
      allowed: false,
      error: "Could not acquire provider quota lock; fail closed."
    });
  }

  try {
    const properties = PropertiesService.getScriptProperties();

    if (provider === "TAVILY") {
      const purpose = String(data.purpose || "").trim().toUpperCase();
      let dailyLimit = 0;
      let bucket = "";

      // Protect both use cases: keep five daily credits for MainWatchlist
      // enrichment and three for the higher-priority intraday Watchlist alerts.
      if (purpose === "MAINWATCHLIST_DAILY") {
        dailyLimit = 5;
        bucket = "MAINWATCHLIST";
      } else if (purpose === "WATCHLIST_ALERT") {
        dailyLimit = 3;
        bucket = "WATCHLIST";
      } else {
        return jsonResponse({
          success: false,
          allowed: false,
          error: "Unsupported Tavily purpose."
        });
      }

      const dateKey = Utilities.formatDate(
        new Date(),
        "Asia/Kolkata",
        "yyyyMMdd"
      );
      const propertyKey = "TAVILY_DAILY_CREDITS_" + bucket + "_" + dateKey;
      const used = Number(properties.getProperty(propertyKey) || 0);

      if (!Number.isFinite(used) || used < 0) {
        throw new Error("Invalid saved Tavily daily usage counter.");
      }
      if (used >= dailyLimit) {
        return jsonResponse({
          success: true,
          allowed: false,
          provider: "Tavily",
          purpose: purpose,
          used: used,
          limit: dailyLimit,
          remaining: 0
        });
      }

      const reserved = used + 1;
      properties.setProperty(propertyKey, String(reserved));
      return jsonResponse({
        success: true,
        allowed: true,
        provider: "Tavily",
        purpose: purpose,
        used: reserved,
        limit: dailyLimit,
        remaining: dailyLimit - reserved,
        projectDailyLimit: 8
      });
    }

    // NewsData's daily credit allocation is protected with a rolling 24-hour
    // window, avoiding assumptions about the provider's calendar-day timezone.
    // Python's own run cap is also 200. This shared ledger protects retries and
    // overlapping/manual runs if a GitHub Actions cache cannot be restored.
    const NEWS_DATA_LIMIT = 200;
    const WINDOW_MS = 24 * 60 * 60 * 1000;
    const propertyKey = "NEWSDATA_CREDIT_TIMESTAMPS";
    const initializedKey = "NEWSDATA_CREDIT_LEDGER_INITIALIZED";
    const now = Date.now();
    let timestamps = [];

    try {
      const stored = JSON.parse(properties.getProperty(propertyKey) || "[]");
      timestamps = Array.isArray(stored)
        ? stored.map(Number).filter(value => Number.isFinite(value) && value > now - WINDOW_MS)
        : [];
    } catch (error) {
      throw new Error("NewsData credit ledger is unreadable; fail closed.");
    }

    // The isolated validation smoke test already consumed one NewsData credit
    // on 2026-12-30. Seed its conservative completion timestamp once, but only
    // while it is still inside the rolling 24-hour window. This avoids a
    // first-deployment 201st request when the patch is installed the same day.
    if (properties.getProperty(initializedKey) !== "true") {
      const priorSmokeCreditAt = Date.parse("2026-12-30T15:55:19Z");
      if (
        Number.isFinite(priorSmokeCreditAt) &&
        priorSmokeCreditAt <= now &&
        priorSmokeCreditAt > now - WINDOW_MS &&
        !timestamps.includes(priorSmokeCreditAt)
      ) {
        timestamps.push(priorSmokeCreditAt);
      }
      properties.setProperty(initializedKey, "true");
    }

    const used = timestamps.length;
    if (used >= NEWS_DATA_LIMIT) {
      properties.setProperty(propertyKey, JSON.stringify(timestamps));
      return jsonResponse({
        success: true,
        allowed: false,
        provider: "NewsData.io",
        purpose: String(data.purpose || ""),
        used: used,
        limit: NEWS_DATA_LIMIT,
        remaining: 0,
        windowHours: 24
      });
    }

    timestamps.push(now);
    properties.setProperty(propertyKey, JSON.stringify(timestamps));
    return jsonResponse({
      success: true,
      allowed: true,
      provider: "NewsData.io",
      purpose: String(data.purpose || ""),
      used: timestamps.length,
      limit: NEWS_DATA_LIMIT,
      remaining: NEWS_DATA_LIMIT - timestamps.length,
      windowHours: 24
    });
  } catch (error) {
    return jsonResponse({
      success: false,
      allowed: false,
      error: error.message
    });
  } finally {
    if (lock.hasLock()) {
      lock.releaseLock();
    }
  }
}


/**
 * Bulk News_History upsert.
 *
 * Input is limited to 100 articles per request. Existing article URLs are
 * indexed once, duplicate stock matches are merged into F:G, and all new
 * rows are appended using one setValues() call. The 14-column schema matches
 * the current News_History layout (A:N).
 */
function saveNewsArticlesBatch(data) {
  const articles = Array.isArray(data.articles) ? data.articles : [];

  if (articles.length > 100) {
    return jsonResponse({
      success: false,
      error: "A news_batch request may contain at most 100 articles."
    });
  }

  if (articles.length === 0) {
    return jsonResponse({
      success: true,
      appended: 0,
      merged: 0,
      rejected: 0
    });
  }

  const lock = LockService.getScriptLock();
  lock.waitLock(30000);

  try {
    const ss = SpreadsheetApp.openById(CONFIG.SPREADSHEET_ID);
    const sheet = ss.getSheetByName("News_History");

    if (!sheet) {
      throw new Error("News_History sheet not found.");
    }
    if (sheet.getMaxColumns() < 14) {
      throw new Error("News_History must retain its existing 14-column A:N schema.");
    }

    const lastRow = sheet.getLastRow();
    const existingRows = lastRow >= 2
      ? sheet.getRange(2, 5, lastRow - 1, 3).getValues()
      : [];

    // URL -> { kind: "existing", offset } or { kind: "new", offset }.
    const urlIndex = new Map();
    existingRows.forEach((row, offset) => {
      const url = String(row[0] || "").trim();
      if (url) {
        urlIndex.set(url, { kind: "existing", offset: offset });
      }
    });

    const existingMatchValues = existingRows.map(row => [
      String(row[1] || ""),
      String(row[2] || "")
    ]);
    const changedExistingOffsets = new Set();
    const newRows = [];
    let merged = 0;
    let rejected = 0;

    articles.forEach(article => {
      const headline = String(article.headline || "").trim();
      const source = String(article.source || "").trim();
      const articleUrl = String(article.articleUrl || "").trim();
      const relevanceScore = Number(
        article.relevanceScore === undefined ? 0 : article.relevanceScore
      );

      if (
        !headline ||
        !source ||
        !/^https?:\/\//i.test(articleUrl) ||
        !Number.isFinite(relevanceScore)
      ) {
        rejected += 1;
        return;
      }

      const stockCodes = String(article.matchedStockCodes || "").trim();
      const stockNames = String(article.matchedStockNames || "").trim();
      const existing = urlIndex.get(articleUrl);

      if (existing) {
        let currentCodes;
        let currentNames;

        if (existing.kind === "existing") {
          currentCodes = existingMatchValues[existing.offset][0];
          currentNames = existingMatchValues[existing.offset][1];
        } else {
          currentCodes = String(newRows[existing.offset][5] || "");
          currentNames = String(newRows[existing.offset][6] || "");
        }

        const mergedCodes = [...new Set(
          currentCodes.split(",").map(value => value.trim()).filter(Boolean)
            .concat(stockCodes.split(",").map(value => value.trim()).filter(Boolean))
        )];
        const mergedNames = [...new Set(
          currentNames.split(",").map(value => value.trim()).filter(Boolean)
            .concat(stockNames.split(",").map(value => value.trim()).filter(Boolean))
        )];

        if (existing.kind === "existing") {
          existingMatchValues[existing.offset] = [
            mergedCodes.join(", "),
            mergedNames.join(", ")
          ];
          changedExistingOffsets.add(existing.offset);
        } else {
          newRows[existing.offset][5] = mergedCodes.join(", ");
          newRows[existing.offset][6] = mergedNames.join(", ");
        }

        merged += 1;
        return;
      }

      const row = [
        String(article.publishedDate || ""),
        String(article.collectedDate || ""),
        headline,
        source,
        articleUrl,
        stockCodes,
        stockNames,
        relevanceScore,
        String(article.alertStatus || "COLLECTED"),
        String(article.lastAnalysedDate || ""),
        "",
        "",
        "",
        String(article.publishedTimestamp || "")
      ];

      const newOffset = newRows.length;
      newRows.push(row);
      urlIndex.set(articleUrl, { kind: "new", offset: newOffset });
    });

    // Update all pre-existing stock-match cells in one bounded setValues call.
    if (changedExistingOffsets.size > 0) {
      const offsets = Array.from(changedExistingOffsets).sort((a, b) => a - b);
      const first = offsets[0];
      const last = offsets[offsets.length - 1];
      const block = existingMatchValues.slice(first, last + 1);
      sheet.getRange(first + 2, 6, block.length, 2).setValues(block);
    }

    // Append all genuinely new rows in one bulk write.
    if (newRows.length > 0) {
      const startRow = sheet.getLastRow() + 1;
      sheet.getRange(startRow, 1, newRows.length, 14).setValues(newRows);
    }

    return jsonResponse({
      success: true,
      appended: newRows.length,
      merged: merged,
      rejected: rejected
    });
  } catch (error) {
    return jsonResponse({
      success: false,
      error: error.message
    });
  } finally {
    if (lock.hasLock()) {
      lock.releaseLock();
    }
  }
}
