/*
 * Production Code.gs corrective patch (not deployed).
 *
 * This patch applies only the reviewed date, volume-retry and standalone
 * spreadsheet-access corrections to the supplied production Code.gs.
 * It deliberately contains no spreadsheet ID and does not replace the
 * production CONFIG, authentication, doPost routes, or the first two
 * existing CONFIG lines.
 *
 * Before applying, add these properties to the existing CONFIG object:
 *
 *   SPREADSHEET_TIMEZONE: "Asia/Kolkata",
 *   RETRY_BATCH_SIZE: 5,
 *   MAX_VOLUME_RETRY_ATTEMPTS: 3,
 *
 * SPREADSHEET_TIMEZONE must match the production spreadsheet's timezone.
 * Asia/Kolkata is the expected timezone for this Indian-market workbook.
 *
 * Replace normalizeDate(), collectVolumeHistory(), and
 * getLatestDailyBatchProgress(data) with the functions below.
 * Keep the existing production SPREADSHEET_ID, tabs, routes and alert
 * thresholds unchanged. Do not deploy until separate approval is given.
 */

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
      .filter(t => t !== "");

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
