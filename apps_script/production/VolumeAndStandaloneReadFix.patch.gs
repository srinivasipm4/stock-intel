/*
 * Production Code.gs corrective patch (not deployed).
 *
 * Applies literal-text protection to untrusted news/AI content and the
 * reviewed date, volume-retry and standalone spreadsheet fixes.
 * Contains no spreadsheet ID. Preserve production CONFIG, authentication,
 * doPost routes and the initial CONFIG lines.
 *
 * Add to the existing production CONFIG:
 *   SPREADSHEET_TIMEZONE: "Asia/Kolkata",
 *   RETRY_BATCH_SIZE: 5,
 *   MAX_VOLUME_RETRY_ATTEMPTS: 3,
 *
 * Insert safeSheetText(value) and replace the functions below. In the
 * existing doPost Alert_Log appendRow, pass safeSheetText(stock) for the
 * stock cell. Verify the actual production spreadsheet timezone before
 * using SPREADSHEET_TIMEZONE. Do not deploy before separate approval.
 */

function safeSheetText(value) {
  const text = String(value === null || value === undefined ? "" : value);
  // Store untrusted feed/AI text literally; never let it become a cell formula.
  return /^\s*[=+\-@]/.test(text) ? "'" + text : text;
}

function normalizeDate(value) {
  if (value === null || value === undefined || value === "") {
    return "";
  }

  let dateText;

  if (value instanceof Date) {
    const timezone = CONFIG.SPREADSHEET_TIMEZONE || "Asia/Kolkata";
    dateText = Utilities.formatDate(value, timezone, "yyyy-MM-dd");
  } else if (typeof value === "object") {
    dateText = JSON.stringify(value);
  } else {
    dateText = String(value);
  }

  const match = dateText.match(/(\d{4}-\d{2}-\d{2})/);

  return match ? match[1] : "";
}


'alert thresholds will be:'
'- Volume up 100% or more versus the previous trading day.'
'- Volume at least 3 times the 20-day average.'
'- Price movement of 2% or more.'

function collectVolumeHistory() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) {
    Logger.log("Another collection is already running.");
    return;
  }

  try {
    const properties = PropertiesService.getScriptProperties();
    const ss = SpreadsheetApp.openById(CONFIG.SPREADSHEET_ID);
    const watchlist = ss.getSheetByName("MainWatchlist");
    const history = ss.getSheetByName(CONFIG.HISTORY_TAB);
    if (!watchlist || !history) {
      throw new Error("Watchlist or Volume_History tab not found.");
    }

    let temp = ss.getSheetByName(CONFIG.TEMP_TAB);
    if (!temp) temp = ss.insertSheet(CONFIG.TEMP_TAB);

    const lastRow = watchlist.getLastRow();
    if (lastRow < 2) {
      Logger.log("No stocks found.");
      properties.deleteProperty("VOLUME_CURSOR");
      properties.deleteProperty("VOLUME_RETRY_TICKERS");
      deleteVolumeContinuationTriggers();
      return;
    }

    const tickers = watchlist.getRange(2, 2, lastRow - 1, 1)
      .getDisplayValues().flat()
      .map(t => String(t || "").trim())
      .filter(t => {
        if (!t) return false;
        if (!/^[A-Za-z0-9][A-Za-z0-9:._-]*$/.test(t)) {
          Logger.log("Skipping invalid MainWatchlist ticker: " + t);
          return false;
        }
        return true;
      });

    if (tickers.length === 0) {
      Logger.log("No valid tickers found in MainWatchlist.");
      properties.deleteProperty("VOLUME_CURSOR");
      properties.deleteProperty("VOLUME_RETRY_TICKERS");
      deleteVolumeContinuationTriggers();
      return;
    }

    const storedCursor = properties.getProperty("VOLUME_CURSOR");
    let cursor = storedCursor === null ? 0 : Number(storedCursor);
    if (!Number.isSafeInteger(cursor) || cursor < 0) {
      throw new Error("Saved volume cursor is invalid; refusing to skip stocks.");
    }
    if (cursor > tickers.length) {
      Logger.log("Volume cursor exceeds the current watchlist size; restarting the current rotation.");
      cursor = 0;
    }

    let retryOnlyMode = storedCursor !== null && cursor === tickers.length;
    const storedRetries = properties.getProperty("VOLUME_RETRY_TICKERS");
    let retryEntries = [];
    if (storedRetries !== null) {
      let parsedRetries;
      try {
        parsedRetries = JSON.parse(storedRetries);
      } catch (error) {
        throw new Error("Saved volume retry queue is unreadable; refusing to discard failed tickers.");
      }
      if (!Array.isArray(parsedRetries)) {
        throw new Error("Saved volume retry queue has an invalid shape; refusing to discard failed tickers.");
      }

      const availableTickers = new Set(tickers);
      const seenRetries = new Set();
      parsedRetries.forEach(entry => {
        if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
          throw new Error("Saved volume retry queue contains a malformed entry.");
        }
        const ticker = String(entry.ticker || "").trim();
        const attempts = Number(entry.attempts);
        if (!ticker || !Number.isSafeInteger(attempts) ||
            attempts < 1 || attempts >= CONFIG.MAX_VOLUME_RETRY_ATTEMPTS) {
          throw new Error("Saved volume retry queue contains an invalid ticker or attempt count.");
        }
        if (availableTickers.has(ticker) && !seenRetries.has(ticker)) {
          seenRetries.add(ticker);
          retryEntries.push({ ticker: ticker, attempts: attempts });
        }
      });
    }

    if (retryOnlyMode && retryEntries.length === 0) {
      // A stale end-of-list cursor without a retry queue must not skip the next full scan.
      cursor = 0;
      retryOnlyMode = false;
      Logger.log("No volume retries remain at the saved end-of-list cursor; restarting the rotation.");
    }

    const existingRows = history.getLastRow() > 1
      ? history.getRange(2, 1, history.getLastRow() - 1, 3).getValues()
      : [];
    const existingKeys = new Set();
    existingRows.forEach(row => {
      const date = normalizeDate(row[0]);
      const stock = String(row[1] || "").trim();
      if (date && stock) existingKeys.add(date + "|" + stock);
    });

    const retryBatchSize = Math.min(CONFIG.RETRY_BATCH_SIZE, CONFIG.BATCH_SIZE, retryEntries.length);
    const retryBatch = retryEntries.slice(0, retryBatchSize);
    const retryTickerSet = new Set(retryEntries.map(entry => entry.ticker));
    const freshSlots = retryOnlyMode ? 0 : Math.max(0, CONFIG.BATCH_SIZE - retryBatch.length);
    const freshBatch = [];
    let nextCursor = retryOnlyMode ? tickers.length : cursor;

    while (nextCursor < tickers.length && freshBatch.length < freshSlots) {
      const ticker = tickers[nextCursor];
      nextCursor += 1;
      if (!retryTickerSet.has(ticker)) freshBatch.push(ticker);
    }

    const newRows = [];
    const failedRetries = [];
    const workItems = retryBatch.map(entry => ({
      ticker: entry.ticker,
      attempts: entry.attempts
    })).concat(freshBatch.map(ticker => ({
      ticker: ticker,
      attempts: 0
    })));

    workItems.forEach(item => {
      const ticker = item.ticker;
      try {
        temp.clear();
        const formula = '=GOOGLEFINANCE("' + ticker +
          '","volume",TODAY()-' + CONFIG.LOOKBACK_DAYS + ',TODAY(),"DAILY")';
        temp.getRange("A1").setFormula(formula);
        SpreadsheetApp.flush();

        let values = [];
        let queryReady = false;
        for (let attempt = 0; attempt < 10; attempt++) {
          Utilities.sleep(1000);
          values = temp.getDataRange().getValues();
          queryReady = values.length > 1 && values.slice(1).some(row => {
            const rawVolume = row[1];
            return row[0] instanceof Date && rawVolume !== "" &&
              rawVolume !== null && rawVolume !== undefined &&
              Number.isFinite(Number(rawVolume));
          });
          if (queryReady) break;
        }

        SpreadsheetApp.flush();
        Utilities.sleep(CONFIG.WAIT_MS);
        if (!queryReady) {
          throw new Error("GOOGLEFINANCE did not return a valid date/volume row after 10 checks.");
        }

        Logger.log("Rows received for " + ticker + ": " + values.length);
        let count = 0;
        for (let r = 1; r < values.length; r++) {
          const date = normalizeDate(values[r][0]);
          const rawVolume = values[r][1];
          const volume = rawVolume === "" || rawVolume === null || rawVolume === undefined
            ? NaN : Number(rawVolume);
          if (!date || !Number.isFinite(volume) || volume <= 0) continue;

          const key = date + "|" + ticker;
          if (!existingKeys.has(key)) {
            newRows.push([date, ticker, volume]);
            existingKeys.add(key);
            count += 1;
          }
        }
        Logger.log(ticker + ": " + count + " new records");
      } catch (error) {
        const nextAttempts = item.attempts + 1;
        if (nextAttempts < CONFIG.MAX_VOLUME_RETRY_ATTEMPTS) {
          failedRetries.push({ ticker: ticker, attempts: nextAttempts });
          Logger.log("Failed for " + ticker + " (attempt " + nextAttempts +
            " of " + CONFIG.MAX_VOLUME_RETRY_ATTEMPTS + "): " + error.message +
            ". Queued for retry.");
        } else {
          Logger.log("Failed for " + ticker + " after " +
            CONFIG.MAX_VOLUME_RETRY_ATTEMPTS + " attempts in this rotation: " +
            error.message + ". It will be attempted again in the next full rotation.");
        }
      }
    });

    if (newRows.length > 0) {
      const startRow = history.getLastRow() + 1;
      history.getRange(startRow, 1, newRows.length, 3).setValues(newRows);
      history.getRange(startRow, 1, newRows.length, 1).setNumberFormat("yyyy-mm-dd");
    }

    const pendingRetries = retryEntries.slice(retryBatch.length).concat(failedRetries);
    if (pendingRetries.length > 0) {
      properties.setProperty("VOLUME_RETRY_TICKERS", JSON.stringify(pendingRetries));
    } else {
      properties.deleteProperty("VOLUME_RETRY_TICKERS");
    }

    if (retryOnlyMode) {
      if (pendingRetries.length > 0) {
        properties.setProperty("VOLUME_CURSOR", String(tickers.length));
        scheduleVolumeContinuation();
        Logger.log("Retry-only volume pass: " + pendingRetries.length +
          " ticker(s) remain queued. Next retry batch scheduled.");
      } else {
        properties.deleteProperty("VOLUME_CURSOR");
        deleteVolumeContinuationTriggers();
        Logger.log("Volume retries completed. All queued tickers succeeded or reached the retry cap.");
      }
    } else if (nextCursor >= tickers.length) {
      if (pendingRetries.length > 0) {
        properties.setProperty("VOLUME_CURSOR", String(tickers.length));
        scheduleVolumeContinuation();
        Logger.log("Completed the MainWatchlist scan; " + pendingRetries.length +
          " failed ticker(s) queued for bounded retries.");
      } else {
        properties.deleteProperty("VOLUME_CURSOR");
        deleteVolumeContinuationTriggers();
        Logger.log("Volume collection completed for all " + tickers.length + " stocks.");
      }
    } else {
      properties.setProperty("VOLUME_CURSOR", String(nextCursor));
      scheduleVolumeContinuation();
      Logger.log("Processed through stock " + nextCursor + " of " + tickers.length +
        ". Pending retries: " + pendingRetries.length + ". Next batch scheduled.");
    }
  } finally {
    lock.releaseLock();
  }
}

function getLatestDailyBatchProgress(data) {
  const ss = SpreadsheetApp.openById(CONFIG.SPREADSHEET_ID);
  const sheet = ss.getSheetByName("Daily_Batch_Log");

  if (!sheet) {
    throw new Error("Daily_Batch_Log sheet not found.");
  }

  const lastRow = sheet.getLastRow();

  if (lastRow < 2) {
    return ContentService
      .createTextOutput(JSON.stringify({
        success: true,
        records: []
      }))
      .setMimeType(ContentService.MimeType.JSON);
  }

  const values = sheet.getRange(2, 1, lastRow - 1, 11).getValues();

  const latestByStock = {};

  values.forEach(row => {
    const stockCode = String(row[1] || "").trim();

    if (!stockCode) return;

    const record = {
      runDate: normalizeDate(row[0]),
      stockCode: stockCode,
      stockName: String(row[2] || ""),
      weeklyChange: row[3],
      priority: String(row[4] || ""),
      status: String(row[5] || ""),
      analysis: String(row[6] || ""),
      telegramSentAt: String(row[7] || ""),
      updatedAt: String(row[8] || ""),
      error: String(row[9] || ""),
      newsFingerprint: String(row[10] || "")
    };

    const existing = latestByStock[stockCode];

    if (
      !existing ||
      new Date(record.updatedAt || record.runDate) >
      new Date(existing.updatedAt || existing.runDate)
    ) {
      latestByStock[stockCode] = record;
    }
  });

  return ContentService
    .createTextOutput(JSON.stringify({
      success: true,
      records: Object.values(latestByStock)
    }))
    .setMimeType(ContentService.MimeType.JSON);
}

function saveNewsArticle(data) {
  const lock = LockService.getScriptLock();

  try {
    const publishedDate = String(data.publishedDate || "").trim();
    const collectedDate = String(data.collectedDate || "").trim();
    const headline = String(data.headline || "").trim();
    const source = String(data.source || "").trim();
    const articleUrl = String(data.articleUrl || "").trim();

    const stockCodes = String(data.matchedStockCodes || "").trim();
    const stockNames = String(data.matchedStockNames || "").trim();

    const relevanceScore = Number(data.relevanceScore || 0);
    const alertStatus = String(data.alertStatus || "NEW").trim();
    const lastAnalysedDate = String(data.lastAnalysedDate || "").trim();

    if (!headline || !source || !articleUrl) {
      return jsonResponse({
        success: false,
        error: "Missing headline, source or article URL"
      });
    }

    if (!/^https?:\/\//i.test(articleUrl)) {
      return jsonResponse({
        success: false,
        error: "Invalid article URL"
      });
    }

    if (!Number.isFinite(relevanceScore)) {
      return jsonResponse({
        success: false,
        error: "Invalid relevance score"
      });
    }

    lock.waitLock(10000);

    const ss = SpreadsheetApp.openById(CONFIG.SPREADSHEET_ID);
    const sheet = ss.getSheetByName("News_History");

    if (!sheet) {
      throw new Error("News_History sheet not found.");
    }

    const lastRow = sheet.getLastRow();

    if (lastRow >= 2) {
      const existingRows = sheet
        .getRange(2, 5, lastRow - 1, 3)
        .getValues();

      const duplicateIndex = existingRows.findIndex(row =>
        String(row[0] || "").trim() === articleUrl
      );

      if (duplicateIndex !== -1) {
        const targetRow = duplicateIndex + 2;

        const existingCodes = String(
          existingRows[duplicateIndex][1] || ""
        )
          .split(",")
          .map(value => value.trim())
          .filter(Boolean);

        const existingNames = String(
          existingRows[duplicateIndex][2] || ""
        )
          .split(",")
          .map(value => value.trim())
          .filter(Boolean);

        const mergedCodes = [...new Set([
          ...existingCodes,
          ...stockCodes.split(",").map(value => value.trim()).filter(Boolean)
        ])];

        const mergedNames = [...new Set([
          ...existingNames,
          ...stockNames.split(",").map(value => value.trim()).filter(Boolean)
        ])];

        sheet.getRange(targetRow, 6, 1, 2).setValues([[
          safeSheetText(mergedCodes.join(", ")),
          safeSheetText(mergedNames.join(", "))
        ]]);

        return jsonResponse({
          success: true,
          duplicate: true,
          stockMatchesUpdated: true
        });
      }
    }
    const publishedTimestamp = String(data.publishedTimestamp || "").trim();

    sheet.appendRow([
      safeSheetText(publishedDate),
      safeSheetText(collectedDate),
      safeSheetText(headline),
      safeSheetText(source),
      safeSheetText(articleUrl),
      safeSheetText(stockCodes),
      safeSheetText(stockNames),
      relevanceScore,
      safeSheetText(alertStatus),
      safeSheetText(lastAnalysedDate),
      "",
      "",
      "",
      safeSheetText(publishedTimestamp)
    ]);

    return jsonResponse({
      success: true,
      duplicate: false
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

function updateNewsSentiment(data) {
  const articleUrl = String(data.articleUrl || "").trim();
  const sentiment = String(data.sentiment || "").trim();
  const sentimentScore = Number(data.sentimentScore);

  if (!articleUrl || !sentiment || !Number.isFinite(sentimentScore)) {
    throw new Error("Missing or invalid sentiment data.");
  }

  const lock = LockService.getScriptLock();
  lock.waitLock(30000);

  try {
    const ss = SpreadsheetApp.openById(CONFIG.SPREADSHEET_ID);
    const sheet = ss.getSheetByName("News_History");

    if (!sheet) {
      throw new Error("News_History sheet not found.");
    }

    const lastRow = sheet.getLastRow();

    if (lastRow < 2) {
      throw new Error("No news articles found.");
    }

    const urls = sheet.getRange(2, 5, lastRow - 1, 1).getValues();
    const rowIndex = urls.findIndex(
      row => String(row[0]).trim() === articleUrl
    );

    if (rowIndex === -1) {
      throw new Error("Article URL not found.");
    }

    const targetRow = rowIndex + 2;

    sheet.getRange(targetRow, 11, 1, 3).setValues([[
      safeSheetText(sentiment),
      sentimentScore,
      new Date()
    ]]);

    return ContentService
      .createTextOutput(JSON.stringify({
        success: true,
        message: "Sentiment updated."
      }))
      .setMimeType(ContentService.MimeType.JSON);

  } finally {
    lock.releaseLock();
  }
}

function saveDailyBatchProgress(data) {
  const runDate = String(data.runDate || "").trim();
  const stockCode = String(data.stockCode || "").trim();
  const stockName = String(data.stockName || "").trim();
  const priority = String(data.priority || "").trim();
  const status = String(data.status || "").trim();
  const newsFingerprint = data.newsFingerprint !== undefined
    ? String(data.newsFingerprint)
    : "";

  if (!/^\d{4}-\d{2}-\d{2}$/.test(runDate) || !stockCode || !status) {
    return jsonResponse({
      success: false,
      error: "Missing or invalid runDate, stockCode or status."
    });
  }

  const weeklyChange =
    data.weeklyChange === "" || data.weeklyChange === null ||
    data.weeklyChange === undefined
      ? ""
      : Number(data.weeklyChange);

  if (weeklyChange !== "" && !Number.isFinite(weeklyChange)) {
    return jsonResponse({
      success: false,
      error: "Invalid weeklyChange."
    });
  }

  const lock = LockService.getScriptLock();
  lock.waitLock(30000);

  try {
    const ss = SpreadsheetApp.openById(CONFIG.SPREADSHEET_ID);
    const sheet = ss.getSheetByName("Daily_Batch_Log");

    if (!sheet) {
      throw new Error("Daily_Batch_Log sheet not found.");
    }

    const lastRow = sheet.getLastRow();
    let targetRow = -1;

    if (lastRow >= 2) {
      const existingRows = sheet.getRange(2, 1, lastRow - 1, 2).getValues();

      const index = existingRows.findIndex(row =>
        normalizeDate(row[0]) === runDate &&
        String(row[1] || "").trim() === stockCode
      );

      if (index !== -1) {
        targetRow = index + 2;
      }
    }

    const existing = targetRow !== -1
      ? sheet.getRange(targetRow, 1, 1, 11).getValues()[0]
      : [];

    const analysis = data.analysis !== undefined
      ? String(data.analysis)
      : String(existing[6] || "");

    const telegramSentAt = data.telegramSentAt !== undefined
      ? data.telegramSentAt
      : (existing[7] || "");

    const error = data.error !== undefined
      ? String(data.error)
      : "";

    const savedFingerprint = data.newsFingerprint !== undefined
      ? String(data.newsFingerprint)
      : String(existing[10] || "");

    const row = [
      safeSheetText(runDate),
      safeSheetText(stockCode),
      safeSheetText(stockName || existing[2] || ""),
      weeklyChange,
      safeSheetText(priority || existing[4] || ""),
      safeSheetText(status),
      safeSheetText(analysis),
      typeof telegramSentAt === "string" ? safeSheetText(telegramSentAt) : telegramSentAt,
      new Date(),
      safeSheetText(error),
      safeSheetText(savedFingerprint)
    ];

    if (targetRow !== -1) {
      sheet.getRange(targetRow, 1, 1, 11).setValues([row]);
    } else {
      sheet.appendRow(row);
    }

    return jsonResponse({
      success: true,
      updated: targetRow !== -1,
      stockCode: stockCode
    });

  } finally {
    lock.releaseLock();
  }
}

// --- Additive NewsData.io / Tavily endpoints from the reviewed patch ---
