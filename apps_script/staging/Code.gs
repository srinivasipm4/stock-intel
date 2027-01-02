
const CONFIG = {
  SPREADSHEET_ID: "10VWCAPNXGf-K0RlV13szBKw6k3FTJLS6qBNgm9V4qiY",
  WATCHLIST_TAB: "Watchlist",
  HISTORY_TAB: "Volume_History",
  TEMP_TAB: "_VolumeFetch",
  SPREADSHEET_TIMEZONE: "Asia/Kolkata",
  BATCH_SIZE: 25,
  RETRY_BATCH_SIZE: 5,
  MAX_VOLUME_RETRY_ATTEMPTS: 3,
  LOOKBACK_DAYS: 45,
  WAIT_MS: 0
};

const TELEGRAM_OUTBOX_TAB = "Telegram_Outbox";
const TELEGRAM_OUTBOX_HEADERS = [
  "alert_key", "source", "stock_code", "event_date", "message_text",
  "status", "attempt_count", "delivered_levels_json", "pending_levels_json",
  "claim_token", "claim_expires_at", "telegram_message_id", "created_at",
  "updated_at", "next_attempt_at", "last_error", "event_value"
];
const TELEGRAM_OUTBOX_MAX_ATTEMPTS = 3;
const TELEGRAM_OUTBOX_CLAIM_LEASE_MS = 2 * 60 * 1000;
const TELEGRAM_OUTBOX_REQUEST_LEASE_MS = 10 * 60 * 1000;

function safeSheetText(value) {
  const text = String(value === null || value === undefined ? "" : value);
  // Store untrusted feed/AI text literally; never let it become a cell formula.
  return /^\s*[=+\-@]/.test(text) ? "'" + text : text;
}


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
      properties.deleteProperty("VOLUME_FAILED_TICKERS");
      deleteVolumeContinuationTriggers();
      return;
    }

    const tickers = watchlist.getRange(2, 2, lastRow - 1, 1)
      .getDisplayValues().flat()
      .map(t => String(t || "").trim())
      .filter(t => {
        if (!t) return false;
        if (!/^(?:NSE:|BSE:)?[A-Za-z0-9][A-Za-z0-9&._-]*$/i.test(t)) {
          Logger.log("Skipping invalid MainWatchlist ticker: " + t);
          return false;
        }
        return true;
      });

    if (tickers.length === 0) {
      Logger.log("No valid tickers found in MainWatchlist.");
      properties.deleteProperty("VOLUME_CURSOR");
      properties.deleteProperty("VOLUME_RETRY_TICKERS");
      properties.deleteProperty("VOLUME_FAILED_TICKERS");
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

    // Migrate failures saved by the previous VOLUME_FAILED_TICKERS implementation.
    const legacyFailuresRaw = properties.getProperty("VOLUME_FAILED_TICKERS");
    if (legacyFailuresRaw !== null) {
      let legacyFailures;
      try {
        legacyFailures = JSON.parse(legacyFailuresRaw);
      } catch (error) {
        throw new Error("Saved legacy volume failure list is unreadable; refusing to discard failed tickers.");
      }
      if (!Array.isArray(legacyFailures)) {
        throw new Error("Saved legacy volume failure list has an invalid shape.");
      }
      const activeTickers = new Set(tickers);
      const queuedTickers = new Set(retryEntries.map(entry => entry.ticker));
      legacyFailures.forEach(value => {
        const ticker = String(value || "").trim();
        if (ticker && activeTickers.has(ticker) && !queuedTickers.has(ticker)) {
          retryEntries.push({ ticker: ticker, attempts: 1 });
          queuedTickers.add(ticker);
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
            return normalizeDate(row[0]) !== "" && rawVolume !== ""
              && rawVolume !== null && rawVolume !== undefined &&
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
    properties.deleteProperty("VOLUME_FAILED_TICKERS");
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


function normalizeDate(value) {
  if (value === null || value === undefined || value === "") {
    return "";
  }

  const timezone = CONFIG.SPREADSHEET_TIMEZONE || "Asia/Kolkata";
  if (value instanceof Date) {
    if (!Number.isFinite(value.getTime())) return "";
    return Utilities.formatDate(value, timezone, "yyyy-MM-dd");
  }

  let dateText;
  if (typeof value === "string") {
    dateText = value.trim();
    if (/^\d{4}-\d{2}-\d{2}$/.test(dateText)) {
      return dateText;
    }
    // ISO timestamps with an explicit zone must be normalised to the sheet's
    // India calendar date; extracting the UTC prefix can shift midnight rows.
    if (/[zZ]|[+-]\d{2}:?\d{2}$/.test(dateText)) {
      const parsed = new Date(dateText);
      if (Number.isFinite(parsed.getTime())) {
        return Utilities.formatDate(parsed, timezone, "yyyy-MM-dd");
      }
    }
  } else {
    dateText = typeof value === "object" ? JSON.stringify(value) : String(value).trim();
  }

  const match = dateText.match(/(\d{4}-\d{2}-\d{2})/);
  return match ? match[1] : "";
}


function analyseVolumeSpikes() {
  const ss = SpreadsheetApp.openById(CONFIG.SPREADSHEET_ID);
  const history = ss.getSheetByName(CONFIG.HISTORY_TAB);

  const lastRow = history.getLastRow();
  if (lastRow < 2) {
    Logger.log("No volume history available.");
    return;
  }

  const rows = history.getRange(2, 1, lastRow - 1, 3).getValues();
  const byStock = {};

  rows.forEach(row => {
    const date = normalizeDate(row[0]);
    const stock = String(row[1] || "").trim();
    const volume = Number(row[2]);

    if (!date || !stock || !Number.isFinite(volume)) return;

    if (!byStock[stock]) byStock[stock] = [];
    byStock[stock].push({ date, volume });
  });

  Object.keys(byStock).forEach(stock => {
    const records = byStock[stock];

    records.sort((a, b) => a.date.localeCompare(b.date));

    const latest = records[records.length - 1];
    const previous = records[records.length - 2];
    const prior20 = records.slice(-21, -1);

    if (!previous || prior20.length < 20) {
      Logger.log(stock + ": insufficient history.");
      return;
    }

    const average20 =
      prior20.reduce((sum, item) => sum + item.volume, 0) / 20;

    const dayChange = previous.volume > 0
      ? ((latest.volume - previous.volume) / previous.volume) * 100
      : 0;

    const averageMultiple = average20 > 0
      ? latest.volume / average20
      : 0;

    Logger.log(
      stock +
      " | Latest date: " + latest.date +
      " | Day volume change: " + dayChange.toFixed(1) + "%" +
      " | Vs 20-day average: " + averageMultiple.toFixed(2) + "x"
    );
  });
}




function doPost(e) {
  const lock = LockService.getScriptLock();

  try {
    const secret = PropertiesService
      .getScriptProperties()
      .getProperty("ALERT_API_SECRET");

    if (!e || !e.postData || typeof e.postData.contents !== "string") {
      return jsonResponse({ success: false, error: "Invalid request body." });
    }

    const data = JSON.parse(e.postData.contents);
    if (!data || typeof data !== "object" || Array.isArray(data)) {
      return jsonResponse({ success: false, error: "Request body must be a JSON object." });
    }

    if (!secret || data.secret !== secret) {
      return jsonResponse({
        success: false,
        error: "Unauthorized"
      });
    }

    if (data.type === "telegram_outbox_init") {
      return initializeTelegramOutbox(data);
    }

    if (data.type === "telegram_outbox_prepare") {
      return prepareTelegramOutbox(data);
    }

    if (data.type === "telegram_outbox_start") {
      return startTelegramOutboxRequest(data);
    }

    if (data.type === "telegram_outbox_complete") {
      return completeTelegramOutbox(data);
    }

    if (data.type === "telegram_outbox_fail") {
      return failTelegramOutbox(data);
    }

    if (data.type === "telegram_outbox_get") {
      return getTelegramOutboxStatus(data);
    }

    if (data.type === "telegram_outbox_list_mainwatchlist") {
      return listMainWatchlistOutboxRecords(data);
    }

    if (data.type === "telegram_outbox_reconcile") {
      return reconcileTelegramOutbox(data);
    }

    if (data.type === "staging_test_outbox_cleanup") {
      return cleanupStagingTelegramOutboxTest(data);
    }

    if (data.type === "daily_batch_get") {
      return getDailyBatchProgress(data);
    }

    if (data.type === "daily_batch_save") {
      return saveDailyBatchProgress(data);
    }

    if (data.type === "daily_batch_get_latest") {
      return getLatestDailyBatchProgress(data);
    }

    if (data.type === "news") {
      return saveNewsArticle(data);
    }

    if (data.type === "news_batch") {
      return saveNewsArticlesBatch(data);
    }

    if (data.type === "provider_usage_reserve") {
      return reserveProviderCredit(data);
    }
    if (data.type === "staging_test_inspect") {
      return inspectStagingTestArticle(data);
    }
    if (data.type === "staging_test_cleanup") {
      return cleanupStagingTestArticles(data);
    }
    if (data.type === "sentiment_update") {
      return updateNewsSentiment(data);
    }
    const date = String(data.date || "").trim();
    const stock = String(data.stock || "").trim();
    const alertLevel = String(data.alertLevel || "").trim();
    const priceChange = Number(data.priceChange);

    if (
      !/^\d{4}-\d{2}-\d{2}$/.test(date) ||
      !stock ||
      !["-2%", "-5%", "-10%"].includes(alertLevel) ||
      !Number.isFinite(priceChange)
    ) {
      return jsonResponse({
        success: false,
        error: "Invalid alert data"
      });
    }

    lock.waitLock(10000);

    const ss = SpreadsheetApp.openById(CONFIG.SPREADSHEET_ID);
    const sheet = ss.getSheetByName("Alert_Log");

    if (!sheet) {
      throw new Error("Alert_Log sheet not found.");
    }

    const lastRow = sheet.getLastRow();

    if (lastRow >= 2) {
      const existingRows = sheet
        .getRange(2, 1, lastRow - 1, 3)
        .getValues();

      const duplicate = existingRows.some(row => {
        const existingDate = alertLogDateKey(row[0]);
        const existingStock = String(row[1] || "").trim();
        const existingLevel = String(row[2] || "").trim();

        return (
          existingDate === date &&
          existingStock === stock &&
          existingLevel === alertLevel
        );
      });

      if (duplicate) {
        return jsonResponse({
          success: true,
          duplicate: true
        });
      }
    }

    sheet.appendRow([
      date,
      safeSheetText(stock),
      alertLevel,
      priceChange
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
      updatedAt: row[8] instanceof Date
        ? (Number.isFinite(row[8].getTime()) ? row[8].toISOString() : "")
        : String(row[8] || ""),
      error: String(row[9] || ""),
      newsFingerprint: String(row[10] || "")
    };

    const existing = latestByStock[stockCode];
    const recordUpdatedAt = Date.parse(record.updatedAt || "");
    const recordRunDate = Date.parse(record.runDate || "");
    const recordSortTime = Number.isFinite(recordUpdatedAt)
      ? recordUpdatedAt
      : recordRunDate;
    const existingUpdatedAt = existing ? Date.parse(existing.updatedAt || "") : NaN;
    const existingRunDate = existing ? Date.parse(existing.runDate || "") : NaN;
    const existingSortTime = Number.isFinite(existingUpdatedAt)
      ? existingUpdatedAt
      : existingRunDate;

    if (
      !existing ||
      (Number.isFinite(recordSortTime) &&
        (!Number.isFinite(existingSortTime) || recordSortTime > existingSortTime))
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


function alertLogDateKey(value) {
  return normalizeDate(value);
}


function jsonResponse(data) {
  return ContentService
    .createTextOutput(JSON.stringify(data))
    .setMimeType(ContentService.MimeType.JSON);
}

function scheduleVolumeContinuation() {
  deleteVolumeContinuationTriggers();

  ScriptApp.newTrigger("continueVolumeHistory")
    .timeBased()
    .after(60 * 1000)
    .create();
}

function continueVolumeHistory() {
  collectVolumeHistory();
}

function deleteVolumeContinuationTriggers() {
  const triggers = ScriptApp.getProjectTriggers();

  triggers.forEach(trigger => {
    if (trigger.getHandlerFunction() === "continueVolumeHistory") {
      ScriptApp.deleteTrigger(trigger);
    }
  });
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


function getDailyBatchProgress(data) {
  const runDate = String(data.runDate || "").trim();

  if (!/^\d{4}-\d{2}-\d{2}$/.test(runDate)) {
    return jsonResponse({
      success: false,
      error: "Invalid runDate. Use YYYY-MM-DD."
    });
  }

  const ss = SpreadsheetApp.openById(CONFIG.SPREADSHEET_ID);
  const sheet = ss.getSheetByName("Daily_Batch_Log");

  if (!sheet) {
    throw new Error("Daily_Batch_Log sheet not found.");
  }

  const lastRow = sheet.getLastRow();

  if (lastRow < 2) {
    return jsonResponse({
      success: true,
      records: []
    });
  }

  const rows = sheet.getRange(2, 1, lastRow - 1, 11).getValues();

  const records = rows
    .filter(row => normalizeDate(row[0]) === runDate)
    .map(row => ({
      runDate: normalizeDate(row[0]),
      stockCode: String(row[1] || "").trim(),
      stockName: String(row[2] || "").trim(),
      weeklyChange: row[3],
      priority: String(row[4] || "").trim(),
      status: String(row[5] || "").trim(),
      analysis: String(row[6] || ""),
      telegramSentAt: row[7] || "",
      updatedAt: row[8] || "",
      error: String(row[9] || ""),
      newsFingerprint: String(row[10] || "")
    }));

  return jsonResponse({
    success: true,
    records: records
  });
}


function saveDailyBatchProgress(data) {
  const runDate = String(data.runDate || "").trim();
  const stockCode = String(data.stockCode || "").trim().toUpperCase();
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

  const weeklyChange = data.weeklyChange === undefined
    ? undefined
    : data.weeklyChange === "" || data.weeklyChange === null
      ? ""
      : Number(data.weeklyChange);

  if (weeklyChange !== undefined && weeklyChange !== "" && !Number.isFinite(weeklyChange)) {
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
      : String(existing[9] || "");

    const savedFingerprint = data.newsFingerprint !== undefined
      ? String(data.newsFingerprint)
      : String(existing[10] || "");

    const row = [
      safeSheetText(runDate),
      safeSheetText(stockCode),
      safeSheetText(stockName || existing[2] || ""),
      weeklyChange === undefined ? (typeof existing[3] === "string" ? safeSheetText(existing[3]) : (existing[3] || "")) : weeklyChange,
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


function initializeTelegramOutbox(data) {
  if (data.confirm !== "CREATE_TELEGRAM_OUTBOX") {
    return jsonResponse({
      success: false,
      error: "Explicit Telegram_Outbox initialization confirmation is required."
    });
  }

  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const ss = SpreadsheetApp.openById(CONFIG.SPREADSHEET_ID);
    let sheet = ss.getSheetByName(TELEGRAM_OUTBOX_TAB);
    let created = false;
    if (!sheet) {
      sheet = ss.insertSheet(TELEGRAM_OUTBOX_TAB);
      sheet.getRange(1, 1, 1, TELEGRAM_OUTBOX_HEADERS.length)
        .setValues([TELEGRAM_OUTBOX_HEADERS]);
      created = true;
    }

    const headers = sheet.getRange(1, 1, 1, TELEGRAM_OUTBOX_HEADERS.length)
      .getValues()[0];
    if (headers.join("\u001f") !== TELEGRAM_OUTBOX_HEADERS.join("\u001f")) {
      throw new Error("Telegram_Outbox has an unexpected header row; refusing to alter it.");
    }

    return jsonResponse({
      success: true,
      created: created,
      tab: TELEGRAM_OUTBOX_TAB,
      columns: TELEGRAM_OUTBOX_HEADERS.length
    });
  } finally {
    lock.releaseLock();
  }
}


function getTelegramOutboxSheet_() {
  const ss = SpreadsheetApp.openById(CONFIG.SPREADSHEET_ID);
  const sheet = ss.getSheetByName(TELEGRAM_OUTBOX_TAB);
  if (!sheet) {
    throw new Error("Telegram_Outbox is not initialized. Run telegram_outbox_init in the intended environment first.");
  }
  const headers = sheet.getRange(1, 1, 1, TELEGRAM_OUTBOX_HEADERS.length)
    .getValues()[0];
  if (headers.join("\u001f") !== TELEGRAM_OUTBOX_HEADERS.join("\u001f")) {
    throw new Error("Telegram_Outbox header mismatch; refusing to read or write outbox rows.");
  }
  return sheet;
}


function findTelegramOutboxRow_(sheet, alertKey) {
  const lastRow = sheet.getLastRow();
  if (lastRow < 2) return -1;
  const keys = sheet.getRange(2, 1, lastRow - 1, 1).getValues();
  const matches = [];
  keys.forEach((row, index) => {
    if (String(row[0] || "").trim() === alertKey) {
      matches.push(index + 2);
    }
  });
  if (matches.length > 1) {
    throw new Error("Duplicate Telegram_Outbox alert key detected; refusing to read or mutate ambiguous rows.");
  }
  return matches.length === 1 ? matches[0] : -1;
}


function parseTelegramOutboxLevels_(value) {
  if (Array.isArray(value)) return value.map(item => String(item || "").trim()).filter(Boolean);
  try {
    const parsed = JSON.parse(String(value || "[]"));
    return Array.isArray(parsed)
      ? parsed.map(item => String(item || "").trim()).filter(Boolean)
      : [];
  } catch (error) {
    throw new Error("Telegram_Outbox contains malformed level JSON.");
  }
}


function uniqueTelegramOutboxLevels_(levels) {
  const allowed = ["-2%", "-5%", "-10%"];
  const result = [];
  (levels || []).forEach(level => {
    const value = String(level || "").trim();
    if (!allowed.includes(value)) {
      throw new Error("Telegram_Outbox received an unsupported Watchlist threshold.");
    }
    if (!result.includes(value)) result.push(value);
  });
  return result;
}


function writeTelegramOutboxRow_(sheet, rowNumber, row) {
  sheet.getRange(rowNumber, 1, 1, TELEGRAM_OUTBOX_HEADERS.length).setValues([row]);
}


function telegramOutboxDateMs_(value) {
  if (!value) return 0;
  const parsed = value instanceof Date ? value.getTime() : new Date(value).getTime();
  return Number.isFinite(parsed) ? parsed : 0;
}


function prepareTelegramOutbox(data) {
  const alertKey = String(data.alertKey || "").trim();
  const source = String(data.source || "").trim().toUpperCase();
  const stockCode = String(data.stockCode || "").trim().toUpperCase();
  const eventDate = String(data.eventDate || "").trim();
  const message = String(data.message || "");
  const eventValue = data.eventValue === undefined || data.eventValue === null || data.eventValue === ""
    ? ""
    : Number(data.eventValue);
  let requestedLevels = [];

  if (Array.isArray(data.levels)) {
    requestedLevels = uniqueTelegramOutboxLevels_(data.levels);
  } else if (data.levels !== undefined && data.levels !== null) {
    return jsonResponse({ success: false, error: "levels must be an array." });
  }

  const expectedPrefix = source === "WATCHLIST"
    ? "watchlist|"
    : source === "MAINWATCHLIST"
      ? "mainwatchlist|"
      : "";

  const parsedEventDate = new Date(eventDate + "T00:00:00.000Z");
  const validEventDate = /^\d{4}-\d{2}-\d{2}$/.test(eventDate) &&
    Number.isFinite(parsedEventDate.getTime()) &&
    parsedEventDate.toISOString().slice(0, 10) === eventDate;
  const expectedAlertKey = expectedPrefix
    ? expectedPrefix + eventDate + "|" + stockCode.toUpperCase()
    : "";
  const invalidWatchlistThreshold = source === "WATCHLIST" && (
    eventValue === "" ||
    requestedLevels.some(level => eventValue > Number(level.replace("%", "")))
  );

  const invalidReasons = [];
  if (!alertKey || alertKey.length > 200) invalidReasons.push("alert_key");
  if (!expectedPrefix || alertKey !== expectedAlertKey) invalidReasons.push("alert_key_binding");
  if (!stockCode || stockCode.length > 80) invalidReasons.push("stock_code");
  if (!validEventDate) invalidReasons.push("event_date");
  if (!message.trim() || message.length > 4096) invalidReasons.push("message");
  if (eventValue !== "" && !Number.isFinite(eventValue)) invalidReasons.push("event_value_not_finite");
  if (source === "MAINWATCHLIST" && (eventValue === "" || eventValue > -20.0)) invalidReasons.push("mainwatchlist_threshold");
  if (invalidWatchlistThreshold) invalidReasons.push("watchlist_threshold");
  if (source === "WATCHLIST" && requestedLevels.length === 0) invalidReasons.push("watchlist_levels_missing");
  if (source === "MAINWATCHLIST" && requestedLevels.length !== 0) invalidReasons.push("mainwatchlist_levels_must_be_empty");
  if (invalidReasons.length) {
    return jsonResponse({
      success: false,
      error: "Invalid Telegram outbox alert metadata.",
      details: invalidReasons
    });
  }

  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const sheet = getTelegramOutboxSheet_();
    const now = new Date();
    const nowMs = now.getTime();
    const nowIso = now.toISOString();
    let rowNumber = findTelegramOutboxRow_(sheet, alertKey);
    let row;

    if (rowNumber === -1 && data.allowCreate === false) {
      return jsonResponse({
        success: true,
        status: "LEGACY_UNRECONCILED",
        lastError: "This pending alert predates the outbox and has no delivery record; manual reconciliation is required."
      });
    }

    if (rowNumber === -1) {
      row = [
        safeSheetText(alertKey),
        source,
        safeSheetText(stockCode),
        eventDate,
        safeSheetText(message),
        "PENDING",
        0,
        "[]",
        JSON.stringify(requestedLevels),
        "",
        "",
        "",
        nowIso,
        nowIso,
        "",
        "",
        eventValue
      ];
      sheet.appendRow(row);
      rowNumber = sheet.getLastRow();
    } else {
      row = sheet.getRange(rowNumber, 1, 1, TELEGRAM_OUTBOX_HEADERS.length)
        .getValues()[0];
      if (
        String(row[1] || "") !== source ||
        String(row[2] || "").trim() !== stockCode ||
        String(row[3] || "").trim() !== eventDate
      ) {
        throw new Error("Telegram_Outbox alert key is already bound to different alert metadata.");
      }
      if ((row[16] === "" || row[16] === null || row[16] === undefined) && eventValue !== "") {
        row[16] = eventValue;
      }
    }

    let status = String(row[5] || "PENDING");
    let attemptCount = Number(row[6] || 0);
    if (!Number.isSafeInteger(attemptCount) || attemptCount < 0) {
      throw new Error("Telegram_Outbox has an invalid attempt count.");
    }
    const knownStatuses = [
      "PENDING", "CLAIMED", "REQUEST_STARTED", "SENT",
      "RETRYABLE_FAILED", "UNKNOWN", "TERMINAL_FAILED"
    ];
    if (!knownStatuses.includes(status)) {
      throw new Error("Telegram_Outbox has an unknown delivery status.");
    }
    const deliveredLevels = parseTelegramOutboxLevels_(row[7]);
    let pendingLevels = parseTelegramOutboxLevels_(row[8]);
    const claimToken = String(row[9] || "");
    const leaseExpiresAt = telegramOutboxDateMs_(row[10]);
    const nextAttemptAt = telegramOutboxDateMs_(row[14]);
    const newLevels = requestedLevels.filter(level => !deliveredLevels.includes(level));

    if (status === "SENT" && newLevels.length === 0) {
      return jsonResponse({
        success: true,
        status: "SENT",
        messageId: String(row[11] || ""),
        deliveredLevels: deliveredLevels,
        eventValue: row[16],
        sentAt: String(row[13] || "")
      });
    }

    if (status === "UNKNOWN" || status === "TERMINAL_FAILED") {
      return jsonResponse({
        success: true,
        status: status,
        messageId: String(row[11] || ""),
        deliveredLevels: deliveredLevels,
        lastError: String(row[15] || ""),
        eventValue: row[16]
      });
    }

    if (status === "REQUEST_STARTED") {
      if (leaseExpiresAt > nowMs) {
        return jsonResponse({ success: true, status: "IN_PROGRESS" });
      }
      row[5] = "UNKNOWN";
      row[9] = "";
      row[10] = "";
      row[13] = nowIso;
      row[15] = "Send request was interrupted after it started; delivery outcome is ambiguous and must not be retried automatically.";
      writeTelegramOutboxRow_(sheet, rowNumber, row);
      return jsonResponse({
        success: true,
        status: "UNKNOWN",
        deliveredLevels: deliveredLevels,
        lastError: row[15]
      });
    }

    if (status === "CLAIMED") {
      if (leaseExpiresAt > nowMs) {
        return jsonResponse({ success: true, status: "IN_PROGRESS" });
      }
      status = "PENDING";
      row[5] = status;
      row[9] = "";
      row[10] = "";
    }

    if (status === "RETRYABLE_FAILED") {
      if (attemptCount >= TELEGRAM_OUTBOX_MAX_ATTEMPTS) {
        row[5] = "TERMINAL_FAILED";
        row[13] = nowIso;
        row[15] = "Maximum Telegram delivery attempts reached.";
        writeTelegramOutboxRow_(sheet, rowNumber, row);
        return jsonResponse({
          success: true,
          status: "TERMINAL_FAILED",
          deliveredLevels: deliveredLevels,
          lastError: row[15]
        });
      }
      if (nextAttemptAt > nowMs) {
        return jsonResponse({
          success: true,
          status: "RETRY_WAIT",
          nextAttemptAt: String(row[14] || "")
        });
      }
      status = "PENDING";
      row[5] = status;
    }

    if (status === "SENT" && newLevels.length > 0) {
      pendingLevels = [];
      status = "PENDING";
      attemptCount = 0;
      row[5] = status;
      row[6] = 0;
    }

    pendingLevels = pendingLevels.concat(
      newLevels.filter(level => !pendingLevels.includes(level))
    );

    const newClaimToken = Utilities.getUuid();
    row[4] = safeSheetText(message);
    row[5] = "CLAIMED";
    row[6] = attemptCount;
    row[7] = JSON.stringify(deliveredLevels);
    row[8] = JSON.stringify(pendingLevels);
    row[9] = newClaimToken;
    row[10] = new Date(nowMs + TELEGRAM_OUTBOX_CLAIM_LEASE_MS).toISOString();
    row[13] = nowIso;
    row[14] = "";
    row[15] = "";
    writeTelegramOutboxRow_(sheet, rowNumber, row);

    return jsonResponse({
      success: true,
      status: "CLAIMED",
      claimToken: newClaimToken,
      attemptCount: attemptCount,
      deliveredLevels: deliveredLevels,
      pendingLevels: pendingLevels,
      eventValue: row[16]
    });
  } finally {
    lock.releaseLock();
  }
}


function startTelegramOutboxRequest(data) {
  const alertKey = String(data.alertKey || "").trim();
  const claimToken = String(data.claimToken || "").trim();
  if (!alertKey || !claimToken) {
    return jsonResponse({ success: false, error: "alertKey and claimToken are required." });
  }

  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const sheet = getTelegramOutboxSheet_();
    const rowNumber = findTelegramOutboxRow_(sheet, alertKey);
    if (rowNumber === -1) {
      return jsonResponse({ success: false, error: "Telegram outbox item not found." });
    }
    const row = sheet.getRange(rowNumber, 1, 1, TELEGRAM_OUTBOX_HEADERS.length)
      .getValues()[0];
    if (String(row[5] || "") !== "CLAIMED" || String(row[9] || "") !== claimToken) {
      return jsonResponse({ success: false, error: "Telegram outbox claim is no longer valid." });
    }

    const now = new Date();
    if (telegramOutboxDateMs_(row[10]) <= now.getTime()) {
      row[5] = "PENDING";
      row[9] = "";
      row[10] = "";
      row[13] = now.toISOString();
      writeTelegramOutboxRow_(sheet, rowNumber, row);
      return jsonResponse({ success: false, status: "EXPIRED", error: "Telegram outbox claim expired before send." });
    }

    const attemptCount = Number(row[6] || 0);
    if (!Number.isSafeInteger(attemptCount) || attemptCount >= TELEGRAM_OUTBOX_MAX_ATTEMPTS) {
      row[5] = "TERMINAL_FAILED";
      row[9] = "";
      row[10] = "";
      row[13] = now.toISOString();
      row[15] = "Maximum Telegram delivery attempts reached.";
      writeTelegramOutboxRow_(sheet, rowNumber, row);
      return jsonResponse({ success: false, status: "TERMINAL_FAILED", error: row[15] });
    }

    row[5] = "REQUEST_STARTED";
    row[6] = attemptCount + 1;
    row[10] = new Date(now.getTime() + TELEGRAM_OUTBOX_REQUEST_LEASE_MS).toISOString();
    row[13] = now.toISOString();
    writeTelegramOutboxRow_(sheet, rowNumber, row);
    return jsonResponse({
      success: true,
      status: "REQUEST_STARTED",
      attemptCount: attemptCount + 1
    });
  } finally {
    lock.releaseLock();
  }
}


function completeTelegramOutbox(data) {
  const alertKey = String(data.alertKey || "").trim();
  const claimToken = String(data.claimToken || "").trim();
  const messageId = String(data.messageId || "").trim();
  if (!alertKey || !claimToken || !messageId) {
    return jsonResponse({ success: false, error: "alertKey, claimToken and messageId are required." });
  }

  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const sheet = getTelegramOutboxSheet_();
    const rowNumber = findTelegramOutboxRow_(sheet, alertKey);
    if (rowNumber === -1) {
      return jsonResponse({ success: false, error: "Telegram outbox item not found." });
    }
    const row = sheet.getRange(rowNumber, 1, 1, TELEGRAM_OUTBOX_HEADERS.length)
      .getValues()[0];
    if (String(row[5] || "") === "SENT" && String(row[11] || "") === messageId) {
      return jsonResponse({ success: true, status: "SENT", alreadySent: true });
    }
    if (String(row[5] || "") !== "REQUEST_STARTED" || String(row[9] || "") !== claimToken) {
      return jsonResponse({ success: false, error: "Telegram outbox request is not owned by this claim." });
    }

    const deliveredLevels = parseTelegramOutboxLevels_(row[7]);
    const pendingLevels = parseTelegramOutboxLevels_(row[8]);
    const allDeliveredLevels = deliveredLevels.concat(
      pendingLevels.filter(level => !deliveredLevels.includes(level))
    );
    const nowIso = new Date().toISOString();
    row[5] = "SENT";
    row[7] = JSON.stringify(allDeliveredLevels);
    row[8] = "[]";
    row[9] = "";
    row[10] = "";
    row[11] = messageId;
    row[13] = nowIso;
    row[14] = "";
    row[15] = "";
    writeTelegramOutboxRow_(sheet, rowNumber, row);

    return jsonResponse({
      success: true,
      status: "SENT",
      messageId: messageId,
      deliveredLevels: allDeliveredLevels,
      sentAt: nowIso,
      eventValue: row[16]
    });
  } finally {
    lock.releaseLock();
  }
}


function failTelegramOutbox(data) {
  const alertKey = String(data.alertKey || "").trim();
  const claimToken = String(data.claimToken || "").trim();
  const failureClass = String(data.failureClass || "").trim().toUpperCase();
  const errorText = String(data.error || "Telegram delivery failed.").slice(0, 500);
  if (
    !alertKey || !claimToken ||
    !["RETRYABLE", "TERMINAL", "UNKNOWN"].includes(failureClass)
  ) {
    return jsonResponse({ success: false, error: "Invalid Telegram outbox failure request." });
  }

  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const sheet = getTelegramOutboxSheet_();
    const rowNumber = findTelegramOutboxRow_(sheet, alertKey);
    if (rowNumber === -1) {
      return jsonResponse({ success: false, error: "Telegram outbox item not found." });
    }
    const row = sheet.getRange(rowNumber, 1, 1, TELEGRAM_OUTBOX_HEADERS.length)
      .getValues()[0];
    if (String(row[5] || "") !== "REQUEST_STARTED" || String(row[9] || "") !== claimToken) {
      return jsonResponse({ success: false, error: "Telegram outbox request is not owned by this claim." });
    }

    const now = new Date();
    const attemptCount = Number(row[6] || 0);
    if (failureClass === "UNKNOWN") {
      row[5] = "UNKNOWN";
    } else if (failureClass === "TERMINAL" || attemptCount >= TELEGRAM_OUTBOX_MAX_ATTEMPTS) {
      row[5] = "TERMINAL_FAILED";
    } else {
      const requestedRetryAfter = Number(data.retryAfterSeconds);
      const retryAfterSeconds = Number.isFinite(requestedRetryAfter)
        ? Math.max(1, Math.min(3600, requestedRetryAfter))
        : 60;
      row[5] = "RETRYABLE_FAILED";
      row[14] = new Date(now.getTime() + retryAfterSeconds * 1000).toISOString();
    }

    row[9] = "";
    row[10] = "";
    row[13] = now.toISOString();
    row[15] = safeSheetText(errorText);
    writeTelegramOutboxRow_(sheet, rowNumber, row);

    return jsonResponse({
      success: true,
      status: String(row[5] || ""),
      nextAttemptAt: String(row[14] || "")
    });
  } finally {
    lock.releaseLock();
  }
}


function getTelegramOutboxStatus(data) {
  const alertKey = String(data.alertKey || "").trim();
  if (!alertKey) {
    return jsonResponse({ success: false, error: "alertKey is required." });
  }

  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const sheet = getTelegramOutboxSheet_();
    const rowNumber = findTelegramOutboxRow_(sheet, alertKey);
    if (rowNumber === -1) {
      return jsonResponse({ success: true, status: "NOT_FOUND" });
    }
    const row = sheet.getRange(rowNumber, 1, 1, TELEGRAM_OUTBOX_HEADERS.length)
      .getValues()[0];
    return jsonResponse({
      success: true,
      status: String(row[5] || ""),
      attemptCount: Number(row[6] || 0),
      deliveredLevels: parseTelegramOutboxLevels_(row[7]),
      pendingLevels: parseTelegramOutboxLevels_(row[8]),
      messageId: String(row[11] || ""),
      updatedAt: String(row[13] || ""),
      nextAttemptAt: String(row[14] || ""),
      lastError: String(row[15] || ""),
      eventValue: row[16]
    });
  } finally {
    lock.releaseLock();
  }
}


function listMainWatchlistOutboxRecords(data) {
  const fromDate = String(data.fromDate || "").trim();
  const toDate = String(data.toDate || "").trim();
  if (!/^\d{4}-\d{2}-\d{2}$/.test(fromDate) || !/^\d{4}-\d{2}-\d{2}$/.test(toDate) || fromDate > toDate) {
    return jsonResponse({ success: false, error: "Invalid MainWatchlist outbox date range." });
  }

  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const sheet = getTelegramOutboxSheet_();
    const lastRow = sheet.getLastRow();
    if (lastRow < 2) {
      return jsonResponse({ success: true, records: [] });
    }
    const rows = sheet.getRange(
      2, 1, lastRow - 1, TELEGRAM_OUTBOX_HEADERS.length
    ).getValues();
    const records = rows
      .filter(row =>
        String(row[1] || "") === "MAINWATCHLIST" &&
        String(row[3] || "") >= fromDate &&
        String(row[3] || "") <= toDate
      )
      .map(row => ({
        alertKey: String(row[0] || ""),
        source: String(row[1] || ""),
        stockCode: String(row[2] || ""),
        eventDate: String(row[3] || ""),
        status: String(row[5] || ""),
        attemptCount: Number(row[6] || 0),
        deliveredLevels: parseTelegramOutboxLevels_(row[7]),
        pendingLevels: parseTelegramOutboxLevels_(row[8]),
        messageId: String(row[11] || ""),
        updatedAt: String(row[13] || ""),
        nextAttemptAt: String(row[14] || ""),
        lastError: String(row[15] || ""),
        eventValue: row[16]
      }))
      .sort((a, b) => b.eventDate.localeCompare(a.eventDate));
    return jsonResponse({ success: true, records: records });
  } finally {
    lock.releaseLock();
  }
}


function reconcileTelegramOutbox(data) {
  const alertKey = String(data.alertKey || "").trim();
  const confirm = String(data.confirm || "").trim().toUpperCase();
  const messageId = String(data.messageId || "").trim();
  if (!alertKey || !["MARK_SENT", "MARK_NOT_SENT"].includes(confirm)) {
    return jsonResponse({
      success: false,
      error: "alertKey and explicit MARK_SENT or MARK_NOT_SENT confirmation are required."
    });
  }
  if (confirm === "MARK_SENT" && !/^\d+$/.test(messageId)) {
    return jsonResponse({
      success: false,
      error: "A numeric Telegram messageId is required when confirming an alert as sent."
    });
  }

  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const sheet = getTelegramOutboxSheet_();
    const rowNumber = findTelegramOutboxRow_(sheet, alertKey);
    if (rowNumber === -1) {
      return jsonResponse({ success: false, error: "Telegram outbox item not found." });
    }
    const row = sheet.getRange(rowNumber, 1, 1, TELEGRAM_OUTBOX_HEADERS.length)
      .getValues()[0];
    if (String(row[5] || "") !== "UNKNOWN") {
      return jsonResponse({
        success: false,
        error: "Only UNKNOWN Telegram outbox items can be manually reconciled."
      });
    }

    const nowIso = new Date().toISOString();
    if (confirm === "MARK_SENT") {
      const deliveredLevels = parseTelegramOutboxLevels_(row[7]);
      const pendingLevels = parseTelegramOutboxLevels_(row[8]);
      const allDeliveredLevels = deliveredLevels.concat(
        pendingLevels.filter(level => !deliveredLevels.includes(level))
      );
      row[5] = "SENT";
      row[7] = JSON.stringify(allDeliveredLevels);
      row[8] = "[]";
      row[11] = messageId;
      row[14] = "";
    } else {
      row[5] = "PENDING";
      row[6] = 0;
      row[11] = "";
      row[14] = "";
    }

    row[9] = "";
    row[10] = "";
    row[13] = nowIso;
    row[15] = confirm === "MARK_SENT"
      ? "Manually reconciled as SENT by an authorized operator."
      : "Operator confirmed not delivered; eligible for a fresh send attempt.";
    writeTelegramOutboxRow_(sheet, rowNumber, row);

    return jsonResponse({
      success: true,
      status: String(row[5] || ""),
      messageId: String(row[11] || ""),
      deliveredLevels: parseTelegramOutboxLevels_(row[7]),
      eventValue: row[16]
    });
  } finally {
    lock.releaseLock();
  }
}


function cleanupStagingTelegramOutboxTest(data) {
  const testRunId = String(data.testRunId || "").trim();
  const eventDate = String(data.eventDate || "").trim();
  if (!/^[a-f0-9]{32}$/.test(testRunId) || !/^\d{4}-\d{2}-\d{2}$/.test(eventDate)) {
    return jsonResponse({ success: false, error: "Invalid staging outbox test identifier." });
  }

  const expectedStockCode = "NSE:STAGINGTEST-" + testRunId.toUpperCase();
  const expectedAlertKey = "watchlist|" + eventDate + "|" + expectedStockCode;
  const expectedMessageId = "staging-test-" + testRunId;
  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const sheet = getTelegramOutboxSheet_();
    const rowNumber = findTelegramOutboxRow_(sheet, expectedAlertKey);
    if (rowNumber === -1) {
      return jsonResponse({ success: true, deleted: 0 });
    }
    const row = sheet.getRange(rowNumber, 1, 1, TELEGRAM_OUTBOX_HEADERS.length)
      .getValues()[0];
    const allowedStatuses = [
      "PENDING", "CLAIMED", "REQUEST_STARTED", "SENT",
      "RETRYABLE_FAILED", "UNKNOWN", "TERMINAL_FAILED"
    ];
    if (
      String(row[1] || "") !== "WATCHLIST" ||
      String(row[2] || "") !== expectedStockCode ||
      String(row[3] || "") !== eventDate ||
      String(row[4] || "") !== "STAGING_OUTBOX_TEST:" + testRunId ||
      !allowedStatuses.includes(String(row[5] || "")) ||
      (String(row[11] || "") !== "" && String(row[11] || "") !== expectedMessageId)
    ) {
      return jsonResponse({
        success: false,
        error: "Refusing to delete an outbox row that does not exactly match this staging test UUID."
      });
    }
    sheet.deleteRow(rowNumber);
    return jsonResponse({ success: true, deleted: 1 });
  } finally {
    lock.releaseLock();
  }
}


// Reviewed NewsData.io and Tavily routes for production integration.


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
      const nowDate = new Date();
      const monthKey = Utilities.formatDate(nowDate, "Asia/Kolkata", "yyyyMM");
      const utcMonthKey = Utilities.formatDate(nowDate, "UTC", "yyyyMM");
      const istDay = Utilities.formatDate(nowDate, "Asia/Kolkata", "dd");
      const istTime = Number(Utilities.formatDate(nowDate, "Asia/Kolkata", "HHmm"));
      // Tavily documents a calendar-month reset but does not publish its timezone.
      // Hold reservations until 06:00 IST on day one: this is 30 minutes after
      // a UTC month rollover and avoids resetting the local ledger early.
      if (istDay === "01" && (utcMonthKey !== monthKey || istTime < 600)) {
        return jsonResponse({
          success: true,
          allowed: false,
          dryRun: dryRun,
          provider: "Tavily",
          purpose: purpose,
          requestedCredits: requestedCredits,
          used: null,
          limit: 950,
          remaining: null,
          mainwatchlistLimit: 300,
          watchlistLimit: 500,
          reserveLimit: 150,
          resetGrace: true,
          resetAfter: "06:00 IST",
          error: "Tavily monthly reset grace window; reservations resume at 06:00 IST on the first day."
        });
      }
      const usageKey = "TAVILY_MONTHLY_USAGE_" + monthKey;
      const monthlyInitializedKey = "TAVILY_MONTHLY_LEDGER_INITIALIZED_" + monthKey;
      const hardMonthlyLimit = 950;
      const reserveLimit = 150;
      const dailyDateKey = Utilities.formatDate(
        nowDate,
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
          mainwatchlistUsed: ledger.mainwatchlist,
          mainwatchlistLimit: 300,
          watchlistUsed: ledger.watchlist,
          watchlistLimit: 500,
          reserveUsed: ledger.reserve,
          reserveLimit: reserveLimit,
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
          dailyRemaining: Math.max(0, dailyLimit - dailyUsed),
          mainwatchlistUsed: ledger.mainwatchlist,
          mainwatchlistLimit: 300,
          watchlistUsed: ledger.watchlist,
          watchlistLimit: 500,
          reserveUsed: ledger.reserve,
          reserveLimit: reserveLimit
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
          dailyRemaining: dailyLimit - dailyUsed,
          mainwatchlistUsed: ledger.mainwatchlist,
          mainwatchlistLimit: 300,
          watchlistUsed: ledger.watchlist,
          watchlistLimit: 500,
          reserveUsed: ledger.reserve,
          reserveLimit: reserveLimit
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
          mainwatchlistUsed: ledger.mainwatchlist,
          mainwatchlistLimit: 300,
          watchlistUsed: ledger.watchlist,
          watchlistLimit: 500,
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
    if (timestamps.length > NEWS_DATA_LIMIT) {
      throw new Error("NewsData credit ledger exceeds its hard limit after migration; fail closed.");
    }

    const used = timestamps.length;
    const RATE_LIMIT = 30;
    const RATE_WINDOW_MS = 15 * 60 * 1000;
    const rateUsed = timestamps.filter(value => value > now - RATE_WINDOW_MS).length;

    if (rateUsed >= RATE_LIMIT) {
      if (!dryRun) {
        properties.setProperty(propertyKey, JSON.stringify(timestamps));
        if (needsInitialization) properties.setProperty(initializedKey, "true");
      }
      return jsonResponse({
        success: true,
        allowed: false,
        dryRun: dryRun,
        provider: "NewsData.io",
        purpose: String(data.purpose || ""),
        used: used,
        limit: NEWS_DATA_LIMIT,
        remaining: Math.max(0, NEWS_DATA_LIMIT - used),
        rateUsed: rateUsed,
        rateLimit: RATE_LIMIT,
        rateWindowMinutes: 15,
        rateRemaining: 0,
        windowHours: 24,
        error: "NewsData.io rolling 15-minute free-tier rate limit reached."
      });
    }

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
        rateUsed: rateUsed,
        rateLimit: RATE_LIMIT,
        rateWindowMinutes: 15,
        rateRemaining: Math.max(0, RATE_LIMIT - rateUsed),
        windowHours: 24
      });
    }

    timestamps.push(now);
    const nextRateUsed = rateUsed + 1;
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
      rateUsed: nextRateUsed,
      rateLimit: RATE_LIMIT,
      rateWindowMinutes: 15,
      rateRemaining: RATE_LIMIT - nextRateUsed,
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
      safeSheetText(String(row[1] || "")),
      safeSheetText(String(row[2] || ""))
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

      const stockCodes = safeSheetText(String(article.matchedStockCodes || "").trim());
      const stockNames = safeSheetText(String(article.matchedStockNames || "").trim());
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
            safeSheetText(mergedCodes.join(", ")),
            safeSheetText(mergedNames.join(", "))
          ];
          changedExistingOffsets.add(existing.offset);
        } else {
          newRows[existing.offset][5] = safeSheetText(mergedCodes.join(", "));
          newRows[existing.offset][6] = safeSheetText(mergedNames.join(", "));
        }

        merged += 1;
        return;
      }

      const row = [
        safeSheetText(article.publishedDate || ""),
        safeSheetText(article.collectedDate || ""),
        safeSheetText(headline),
        safeSheetText(source),
        safeSheetText(articleUrl),
        safeSheetText(stockCodes),
        safeSheetText(stockNames),
        relevanceScore,
        safeSheetText(article.alertStatus || "COLLECTED"),
        safeSheetText(article.lastAnalysedDate || ""),
        "",
        "",
        "",
        safeSheetText(article.publishedTimestamp || "")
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


function stagingTestArticleUrl(testRunId) {
  const id = String(testRunId || "");
  if (!/^[a-f0-9]{32}$/.test(id)) {
    throw new Error("Invalid staging test run ID.");
  }
  return "https://example.test/stock-intel-staging-write-test/" + id + "/article-1";
}

function inspectStagingTestArticle(data) {
  const articleUrl = stagingTestArticleUrl(data.testRunId);
  const ss = SpreadsheetApp.openById(CONFIG.SPREADSHEET_ID);
  const sheet = ss.getSheetByName("News_History");
  if (!sheet) throw new Error("News_History sheet not found.");
  const lastRow = sheet.getLastRow();
  if (lastRow < 2) return jsonResponse({success:true,records:[]});
  const values = sheet.getRange(2,1,lastRow-1,14).getValues();
  const records = [];
  values.forEach((row,index) => {
    const headline = String(row[2] || "").trim();
    const source = String(row[3] || "").trim();
    const url = String(row[4] || "").trim();
    if (url === articleUrl) {
      records.push({
        row: index + 2,
        headline: headline,
        source: source,
        articleUrl: url,
        matchedStockCodes: String(row[5] || ""),
        matchedStockNames: String(row[6] || ""),
        isTestRecord: headline === "Staging persistent write acceptance test" && source === "Staging Test"
      });
    }
  });
  return jsonResponse({success:true,records:records});
}

function cleanupStagingTestArticles(data) {
  const articleUrl = stagingTestArticleUrl(data.testRunId);
  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const ss = SpreadsheetApp.openById(CONFIG.SPREADSHEET_ID);
    const sheet = ss.getSheetByName("News_History");
    if (!sheet) throw new Error("News_History sheet not found.");
    const lastRow = sheet.getLastRow();
    if (lastRow < 2) return jsonResponse({success:true,deleted:0});
    const records = sheet.getRange(2,3,lastRow-1,3).getValues();
    const rows = [];
    records.forEach((row,index) => {
      const headline = String(row[0] || "").trim();
      const source = String(row[1] || "").trim();
      const url = String(row[2] || "").trim();
      if (
        url === articleUrl &&
        headline === "Staging persistent write acceptance test" &&
        source === "Staging Test"
      ) rows.push(index+2);
    });
    rows.sort((a,b)=>b-a).forEach(row => sheet.deleteRow(row));
    return jsonResponse({success:true,deleted:rows.length});
  } finally {
    if (lock.hasLock()) lock.releaseLock();
  }
}
