/**
 * Indian Stock Intelligence — additive Apps Script patch.
 *
 * Canonical route implementations are kept in apps_script/staging/Code.gs.
 * This file mirrors only the two production-installable route functions.
 * Do not paste this into production until staging acceptance and explicit
 * approval. Preserve the existing CONFIG, authentication, and doPost routes.
 *
 * Required existing helpers: CONFIG.SPREADSHEET_ID, jsonResponse(data).
 * Required Apps Script services: LockService, PropertiesService, SpreadsheetApp,
 * Utilities, and Date.
 *
 * Supported routes to add after the existing shared-secret check:
 *   news_batch             -> saveNewsArticlesBatch(data)
 *   provider_usage_reserve -> reserveProviderCredit(data)
 *
 * Both functions support dryRun:true. Quota ledger corruption or loss fails
 * closed. Tavily reserves 2 credits/request; NewsData.io reserves 1 request.
 */

function reserveProviderCredit(data) {
  const dryRun = data.dryRun === true;
  const provider = String(data.provider || "").trim().toUpperCase();
  if (provider !== "TAVILY" && provider !== "NEWSDATA.IO") {
    return jsonResponse({
      success: false,
      allowed: false,
      dryRun: dryRun,
      error: "Unsupported provider."
    });
  }

  const requestedCredits = data.credits === undefined
    ? 1
    : Number(data.credits);
  if (
    !Number.isSafeInteger(requestedCredits) ||
    requestedCredits < 1 ||
    requestedCredits > 2 ||
    (provider === "TAVILY" && requestedCredits !== 2) ||
    (provider === "NEWSDATA.IO" && requestedCredits !== 1)
  ) {
    return jsonResponse({
      success: false,
      allowed: false,
      dryRun: dryRun,
      error: "Invalid provider credit reservation amount."
    });
  }

  const lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) {
    return jsonResponse({
      success: false,
      allowed: false,
      dryRun: dryRun,
      error: "Could not acquire provider quota lock; fail closed."
    });
  }

  try {
    const properties = PropertiesService.getScriptProperties();

    if (provider === "TAVILY") {
      const purpose = String(data.purpose || "").trim().toUpperCase();
      let bucket = "";
      let monthlyAllocation = 0;
      let dailyLimit = 0;

      if (purpose === "MAINWATCHLIST_DAILY") {
        bucket = "MAINWATCHLIST";
        monthlyAllocation = 300;
        dailyLimit = 30;
      } else if (purpose === "WATCHLIST_ALERT") {
        bucket = "WATCHLIST";
        monthlyAllocation = 500;
        dailyLimit = 50;
      } else {
        return jsonResponse({
          success: false,
          allowed: false,
      dryRun: dryRun,
          error: "Unsupported Tavily purpose."
        });
      }

      // Monthly and daily quota windows use the India-market calendar (IST).
      // This keeps the month aggregate aligned with IST daily burst keys.
      const monthKey = Utilities.formatDate(new Date(), "Asia/Kolkata", "yyyyMM");
      const usageKey = "TAVILY_MONTHLY_USAGE_" + monthKey;
      const monthlyInitializedKey = "TAVILY_MONTHLY_LEDGER_INITIALIZED_" + monthKey;
      const hardMonthlyLimit = 950;
      const reserveLimit = 150;
      const dailyDateKey = Utilities.formatDate(
        new Date(),
        "Asia/Kolkata",
        "yyyyMMdd"
      );
      // Use a new namespace so the next month's legacy migration cannot
      // re-import daily burst counters written by this monthly-ledger version.
      const dailyKey = "TAVILY_BURST_CREDITS_" + bucket + "_" + dailyDateKey;

      function validatedCounter(value, label) {
        const parsed = Number(value);
        if (!Number.isSafeInteger(parsed) || parsed < 0) {
          throw new Error("Invalid saved Tavily counter: " + label);
        }
        return parsed;
      }

      function cleanupObsoleteTavilyDailyCounters() {
        const allProperties = properties.getProperties();
        const obsoleteDailyKey = /^TAVILY_(?:DAILY_CREDITS|BURST_CREDITS)_(?:MAINWATCHLIST|WATCHLIST)_(\d{8})(?:_INITIALIZED)?$/;
        Object.keys(allProperties).forEach(key => {
          const match = key.match(obsoleteDailyKey);
          if (match && match[1].slice(0, 6) < monthKey) {
            properties.deleteProperty(key);
          }
        });
      }

      let ledger;
      const storedLedger = properties.getProperty(usageKey);
      if (storedLedger === null &&
          properties.getProperty(monthlyInitializedKey) === "true") {
        throw new Error("Tavily monthly ledger is marked initialized but is missing; fail closed.");
      }
      if (storedLedger === null) {
        // If newer daily counters exist but the monthly aggregate vanished,
        // their history cannot be reconstructed safely. Refuse rather than
        // quietly undercounting usage.
        const existingProperties = properties.getProperties();
        const hasUnreconciledBurstCounter = Object.keys(existingProperties).some(key => {
          const match = key.match(
            /^TAVILY_BURST_CREDITS_(?:MAINWATCHLIST|WATCHLIST)_(\d{8})(?:_INITIALIZED)?$/
          );
          return match && match[1].slice(0, 6) === monthKey;
        });
        if (hasUnreconciledBurstCounter) {
          throw new Error("Tavily monthly ledger is missing while current-month burst counters exist; fail closed.");
        }

        // One-time migration preserves this month's legacy per-day usage.
        let legacyMain = 0;
        let legacyWatch = 0;
        Object.keys(existingProperties).forEach(key => {
          const match = key.match(
            /^TAVILY_DAILY_CREDITS_(MAINWATCHLIST|WATCHLIST)_(\d{8})$/
          );
          if (!match || match[2].slice(0, 6) !== monthKey) {
            return;
          }
          const amount = validatedCounter(existingProperties[key], key);
          if (match[1] === "MAINWATCHLIST") {
            legacyMain += amount;
          } else {
            legacyWatch += amount;
          }
        });
        ledger = {
          mainwatchlist: legacyMain,
          watchlist: legacyWatch,
          reserve: 0
        };
      } else {
        let parsedLedger;
        try {
          parsedLedger = JSON.parse(storedLedger);
        } catch (error) {
          throw new Error("Tavily monthly ledger is unreadable; fail closed.");
        }
        if (
          !parsedLedger ||
          typeof parsedLedger !== "object" ||
          Array.isArray(parsedLedger)
        ) {
          throw new Error("Tavily monthly ledger has an invalid shape; fail closed.");
        }
        ledger = {
          mainwatchlist: validatedCounter(parsedLedger.mainwatchlist, "mainwatchlist"),
          watchlist: validatedCounter(parsedLedger.watchlist, "watchlist"),
          reserve: validatedCounter(parsedLedger.reserve, "reserve")
        };
      }

      let monthlyUsed =
        ledger.mainwatchlist + ledger.watchlist + ledger.reserve;
      if (!Number.isSafeInteger(monthlyUsed)) {
        throw new Error("Tavily monthly ledger total is invalid; fail closed.");
      }

      const storedDaily = properties.getProperty(dailyKey);
      const dailyInitializedKey = dailyKey + "_INITIALIZED";
      if (storedDaily === null &&
          properties.getProperty(dailyInitializedKey) === "true") {
        throw new Error("Tavily daily burst counter is marked initialized but is missing; fail closed.");
      }
      // Carry forward the previous deployment's same-day burst counter on
      // first use. Without this migration a deployment midway through a day
      // could reset the 30/50-credit burst guard until midnight IST.
      const legacyDailyKey = "TAVILY_DAILY_CREDITS_" + bucket + "_" + dailyDateKey;
      const legacyDaily = storedDaily === null
        ? properties.getProperty(legacyDailyKey)
        : null;
      const dailyUsed = validatedCounter(
        storedDaily !== null
          ? storedDaily
          : legacyDaily === null
            ? 0
            : legacyDaily,
        storedDaily !== null ? dailyKey : legacyDailyKey
      );
      if (!dryRun) {
        // Persist migrated monthly totals before pruning the old daily keys.
        // Past-month daily counters no longer affect the current monthly cap.
        if (storedLedger === null) {
          properties.setProperty(usageKey, JSON.stringify(ledger));
        }
        properties.setProperty(monthlyInitializedKey, "true");
        if (storedDaily !== null) {
          properties.setProperty(dailyInitializedKey, "true");
        }
        cleanupObsoleteTavilyDailyCounters();
      }

      if (monthlyUsed > hardMonthlyLimit) {
        return jsonResponse({
          success: true,
          allowed: false,
          dryRun: dryRun,
          provider: "Tavily",
          purpose: purpose,
          used: monthlyUsed,
          limit: hardMonthlyLimit,
          remaining: 0,
          error: "Saved monthly usage is already above the hard cap."
        });
      }
      if (dailyUsed + requestedCredits > dailyLimit) {
        return jsonResponse({
          success: true,
          allowed: false,
          dryRun: dryRun,
          provider: "Tavily",
          purpose: purpose,
          requestedCredits: requestedCredits,
          used: monthlyUsed,
          limit: hardMonthlyLimit,
          remaining: hardMonthlyLimit - monthlyUsed,
          dailyUsed: dailyUsed,
          dailyLimit: dailyLimit,
          dailyRemaining: Math.max(0, dailyLimit - dailyUsed)
        });
      }
      if (monthlyUsed + requestedCredits > hardMonthlyLimit) {
        return jsonResponse({
          success: true,
          allowed: false,
          dryRun: dryRun,
          provider: "Tavily",
          purpose: purpose,
          requestedCredits: requestedCredits,
          used: monthlyUsed,
          limit: hardMonthlyLimit,
          remaining: Math.max(0, hardMonthlyLimit - monthlyUsed),
          dailyUsed: dailyUsed,
          dailyLimit: dailyLimit,
          dailyRemaining: dailyLimit - dailyUsed
        });
      }

      const ledgerField = bucket.toLowerCase();
      const baseAvailable = Math.max(
        0, monthlyAllocation - ledger[ledgerField]
      );
      const baseCharge = Math.min(requestedCredits, baseAvailable);
      const reserveCharge = requestedCredits - baseCharge;
      if (ledger.reserve + reserveCharge > reserveLimit) {
        return jsonResponse({
          success: true,
          allowed: false,
          dryRun: dryRun,
          provider: "Tavily",
          purpose: purpose,
          requestedCredits: requestedCredits,
          used: monthlyUsed,
          limit: hardMonthlyLimit,
          remaining: hardMonthlyLimit - monthlyUsed,
          dailyUsed: dailyUsed,
          dailyLimit: dailyLimit,
          dailyRemaining: dailyLimit - dailyUsed,
          reserveUsed: ledger.reserve,
          reserveLimit: reserveLimit,
          error: "Purpose allocation and shared reserve are exhausted."
        });
      }

      // A two-credit request is all-or-nothing. When only one credit remains
      // in the protected allocation, charge that credit plus one from reserve.
      ledger[ledgerField] += baseCharge;
      ledger.reserve += reserveCharge;
      monthlyUsed += requestedCredits;
      const nextDailyUsed = dailyUsed + requestedCredits;
      const chargedBucket = reserveCharge === 0
        ? bucket
        : baseCharge === 0
          ? "RESERVE"
          : "BASE+RESERVE";

      if (!dryRun) properties.setProperty(usageKey, JSON.stringify(ledger));
      if (!dryRun) properties.setProperty(dailyKey, String(nextDailyUsed));
      if (!dryRun) properties.setProperty(monthlyInitializedKey, "true");
      if (!dryRun) properties.setProperty(dailyInitializedKey, "true");

      return jsonResponse({
        success: true,
        allowed: true,
        dryRun: dryRun,
        provider: "Tavily",
        purpose: purpose,
        requestedCredits: requestedCredits,
        used: monthlyUsed,
        limit: hardMonthlyLimit,
        remaining: hardMonthlyLimit - monthlyUsed,
        chargedBucket: chargedBucket,
        chargedBaseCredits: baseCharge,
        chargedReserveCredits: reserveCharge,
        mainwatchlistUsed: ledger.mainwatchlist,
        mainwatchlistLimit: 300,
        watchlistUsed: ledger.watchlist,
        watchlistLimit: 500,
        reserveUsed: ledger.reserve,
        reserveLimit: reserveLimit,
        dailyUsed: nextDailyUsed,
        dailyLimit: dailyLimit,
        dailyRemaining: dailyLimit - nextDailyUsed
      });
    }

    // NewsData is protected by a rolling 24-hour ledger, not just a per-run
    // limit. This prevents overlapping/manual runs from exceeding 200 calls.
    const NEWS_DATA_LIMIT = 200;
    const WINDOW_MS = 24 * 60 * 60 * 1000;
    const propertyKey = "NEWSDATA_CREDIT_TIMESTAMPS";
    const initializedKey = "NEWSDATA_CREDIT_LEDGER_INITIALIZED";
    const now = Date.now();
    const storedTimestamps = properties.getProperty(propertyKey);
    const needsInitialization = properties.getProperty(initializedKey) !== "true";
    if (!needsInitialization && storedTimestamps === null) {
      throw new Error("NewsData credit ledger is marked initialized but is missing; fail closed.");
    }
    let timestamps = [];

    if (storedTimestamps !== null) {
      let parsedTimestamps;
      try {
        parsedTimestamps = JSON.parse(storedTimestamps);
      } catch (error) {
        throw new Error("NewsData credit ledger is unreadable; fail closed.");
      }
      if (!Array.isArray(parsedTimestamps)) {
        throw new Error("NewsData credit ledger has an invalid shape; fail closed.");
      }
      timestamps = parsedTimestamps.map((value, index) => {
        const parsed = Number(value);
        if (
          !Number.isSafeInteger(parsed) ||
          parsed <= 0 ||
          parsed > now + 60000
        ) {
          throw new Error(
            "NewsData credit ledger contains an invalid timestamp at index " + index + "."
          );
        }
        return parsed;
      }).filter(value => value > now - WINDOW_MS);
    }

    if (timestamps.length > NEWS_DATA_LIMIT) {
      throw new Error("NewsData credit ledger exceeds its hard limit; fail closed.");
    }

    // Seed the one real NewsData smoke-test request once, only while it remains
    // inside the rolling window. This prevents an accidental 201st call if the
    // additive Apps Script patch is deployed during that period.
    if (needsInitialization) {
      const priorSmokeCreditAt = Date.parse("2026-12-30T15:55:19Z");
      if (
        Number.isFinite(priorSmokeCreditAt) &&
        priorSmokeCreditAt <= now &&
        priorSmokeCreditAt > now - WINDOW_MS &&
        !timestamps.includes(priorSmokeCreditAt)
      ) {
        timestamps.push(priorSmokeCreditAt);
      }
    }

    const used = timestamps.length;
    if (used >= NEWS_DATA_LIMIT) {
      if (!dryRun) properties.setProperty(propertyKey, JSON.stringify(timestamps));
      if (needsInitialization) {
        if (!dryRun) properties.setProperty(initializedKey, "true");
      }
      return jsonResponse({
        success: true,
        allowed: false,
        dryRun: dryRun,
        provider: "NewsData.io",
        purpose: String(data.purpose || ""),
        used: used,
        limit: NEWS_DATA_LIMIT,
        remaining: 0,
        windowHours: 24
      });
    }

    timestamps.push(now);
    if (!dryRun) properties.setProperty(propertyKey, JSON.stringify(timestamps));
    if (!dryRun && needsInitialization) {
      properties.setProperty(initializedKey, "true");
    }
    return jsonResponse({
      success: true,
      allowed: true,
      dryRun: dryRun,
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
      dryRun: dryRun,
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
  const dryRun = data.dryRun === true;
  if (!Array.isArray(data.articles)) {
    return jsonResponse({
      success: false,
      error: "A news_batch request must provide articles as an array.",
      dryRun: dryRun
    });
  }
  const articles = data.articles;

  if (articles.length > 100) {
    return jsonResponse({
      success: false,
      error: "A news_batch request may contain at most 100 articles.",
      dryRun: dryRun
    });
  }

  if (articles.length === 0) {
    return jsonResponse({
      success: true,
      appended: 0,
      merged: 0,
      rejected: 0,
      dryRun: dryRun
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

    articles.forEach(rawArticle => {
      if (!rawArticle || typeof rawArticle !== "object" || Array.isArray(rawArticle)) {
        rejected += 1;
        return;
      }
      const article = rawArticle;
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
    if (!dryRun && changedExistingOffsets.size > 0) {
      const offsets = Array.from(changedExistingOffsets).sort((a, b) => a - b);
      const first = offsets[0];
      const last = offsets[offsets.length - 1];
      const block = existingMatchValues.slice(first, last + 1);
      sheet.getRange(first + 2, 6, block.length, 2).setValues(block);
    }

    // Append all genuinely new rows in one bulk write.
    if (!dryRun && newRows.length > 0) {
      const startRow = sheet.getLastRow() + 1;
      sheet.getRange(startRow, 1, newRows.length, 14).setValues(newRows);
    }

    return jsonResponse({
      success: true,
      appended: newRows.length,
      merged: merged,
      rejected: rejected,
      dryRun: dryRun
    });
  } catch (error) {
    return jsonResponse({
      success: false,
      error: error.message,
      dryRun: dryRun
    });
  } finally {
    if (lock.hasLock()) {
      lock.releaseLock();
    }
  }
}


/**
 * Staging-only acceptance-test helpers.
 * They are restricted to uniquely tagged example.test URLs and require the
 * normal shared secret. Never use these routes against production.
 */
