'use strict';

const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const sourcePath = 'apps_script/staging/Code.gs';
const source = fs.readFileSync(sourcePath, 'utf8');

function makeLock() {
  return {
    tryLock() { return true; },
    waitLock() {},
    hasLock() { return false; },
    releaseLock() {}
  };
}

function loadProject(options = {}) {
  const calls = [];
  const properties = new Map([['ALERT_API_SECRET', 'staging-secret']]);
  const scriptProperties = {
    getProperty(key) { return properties.has(key) ? properties.get(key) : null; },
    setProperty(key, value) { properties.set(key, String(value)); },
    getProperties() { return Object.fromEntries(properties.entries()); },
    deleteProperty(key) { properties.delete(key); }
  };
  const lock = makeLock();
  let uuidCounter = 0;
  const context = {
    LockService: { getScriptLock() { return lock; } },
    PropertiesService: { getScriptProperties() { return scriptProperties; } },
    SpreadsheetApp: {
      openById() {
        if (options.spreadsheet) return options.spreadsheet;
        return { getSheetByName() { return null; } };
      },
      getActiveSpreadsheet() {
        if (options.spreadsheet) return options.spreadsheet;
        return { getSheetByName() { return null; } };
      },
      flush() {}
    },
    ContentService: {
      MimeType: { JSON: 'application/json' },
      createTextOutput(value) {
        return {
          value,
          setMimeType() { return this; },
          getContent() { return this.value; }
        };
      }
    },
    Utilities: {
      formatDate(date, timezone, format) {
        const d = new Date(date.getTime() + (timezone === 'Asia/Kolkata' ? 330 : 0) * 60000);
        if (format === 'yyyyMM') return d.toISOString().slice(0, 7).replace('-', '');
        if (format === 'yyyyMMdd') return d.toISOString().slice(0, 10).replace(/-/g, '');
        if (format === 'yyyy-MM-dd') return d.toISOString().slice(0, 10);
        throw new Error('Unexpected format: ' + format);
      },
      getUuid() {
        uuidCounter += 1;
        return 'test-uuid-' + uuidCounter;
      }
    },
    Logger: { log() {} },
    console
  };

  vm.createContext(context);
  vm.runInContext(source, context, { filename: sourcePath });
  context.jsonResponse = value => value;
  return { context, calls, properties, scriptProperties };
}

function post(context, data) {
  return context.doPost({
    postData: { contents: JSON.stringify(data) }
  });
}

function makeNewsHistorySheet(initialRows = [], maxColumns = 14) {
  const rows = initialRows.map(row => row.slice());
  return {
    rows,
    getMaxColumns() { return maxColumns; },
    getLastRow() { return rows.length; },
    getRange(startRow, startColumn, numRows, numColumns) {
      return {
        getValues() {
          const result = [];
          for (let r = 0; r < numRows; r += 1) {
            const row = rows[startRow - 1 + r] || [];
            const values = [];
            for (let c = 0; c < numColumns; c += 1) {
              values.push(row[startColumn - 1 + c] === undefined
                ? ''
                : row[startColumn - 1 + c]);
            }
            result.push(values);
          }
          return result;
        },
        setValues(values) {
          values.forEach((newValues, r) => {
            const targetIndex = startRow - 1 + r;
            while (rows.length <= targetIndex) rows.push([]);
            while (rows[targetIndex].length < startColumn - 1 + numColumns) rows[targetIndex].push('');
            newValues.forEach((value, c) => {
              rows[targetIndex][startColumn - 1 + c] = value;
            });
          });
        }
      };
    },
    appendRow(row) { rows.push(row.slice()); },
    deleteRow(rowNumber) { rows.splice(rowNumber - 1, 1); }
  };
}

function makeOutboxSpreadsheet(existingHeaders = null) {
  const sheets = new Map();
  if (existingHeaders) {
    sheets.set('Telegram_Outbox', makeNewsHistorySheet([existingHeaders], 17));
  }
  return {
    sheets,
    getSheetByName(name) { return sheets.get(name) || null; },
    insertSheet(name) {
      const sheet = makeNewsHistorySheet([], 17);
      sheets.set(name, sheet);
      return sheet;
    }
  };
}

function initializedOutboxContext() {
  const spreadsheet = makeOutboxSpreadsheet();
  const { context } = loadProject({ spreadsheet });
  const result = post(context, {
    type: 'telegram_outbox_init',
    secret: 'staging-secret',
    confirm: 'CREATE_TELEGRAM_OUTBOX'
  });
  assert.strictEqual(result.success, true);
  return { context, spreadsheet, sheet: spreadsheet.getSheetByName('Telegram_Outbox') };
}

function makeStagingTestRow(articleUrl, headline = 'Staging persistent write acceptance test', source = 'Staging Test') {
  const row = Array(14).fill('');
  row[2] = headline;
  row[3] = source;
  row[4] = articleUrl;
  row[5] = 'NSE:STAGINGTEST1';
  row[6] = 'Staging Test Stock One';
  return row;
}

function testStagingConfigDoesNotPointAtProduction() {
  const { context } = loadProject();
  const configuredId = vm.runInContext('CONFIG.SPREADSHEET_ID', context);
  assert.strictEqual(configuredId, '10VWCAPNXGf-K0RlV13szBKw6k3FTJLS6qBNgm9V4qiY');
  assert(!source.includes('1O6hiefoF3IlStKFJrC7RD827GsOC5asWbEht6Sw_SC8'));
}

function testStagingInspectIsScopedToTheExactRunArticleUrl() {
  const runId = '0123456789abcdef0123456789abcdef';
  const otherRunId = 'fedcba9876543210fedcba9876543210';
  const targetUrl = 'https://example.test/stock-intel-staging-write-test/' + runId + '/article-1';
  const sheet = makeNewsHistorySheet([
    Array(14).fill(''),
    makeStagingTestRow(targetUrl),
    makeStagingTestRow('https://example.test/stock-intel-staging-write-test/' + runId + '/article-2'),
    makeStagingTestRow('https://example.test/stock-intel-staging-write-test/' + otherRunId + '/article-1')
  ], 14);
  const { context } = loadProject({ spreadsheet: { getSheetByName: name => name === 'News_History' ? sheet : null } });

  const result = context.inspectStagingTestArticle({ testRunId: runId });
  assert.strictEqual(result.success, true);
  assert.strictEqual(result.records.length, 1);
  assert.strictEqual(result.records[0].articleUrl, targetUrl);
  assert.strictEqual(result.records[0].isTestRecord, true);
}

function testCleanupDeletesOnlyExactUuidTestRecordsAndPreservesOtherRows() {
  const runId = '0123456789abcdef0123456789abcdef';
  const otherRunId = 'fedcba9876543210fedcba9876543210';
  const targetUrl = 'https://example.test/stock-intel-staging-write-test/' + runId + '/article-1';
  const sheet = makeNewsHistorySheet([
    Array(14).fill(''),
    makeStagingTestRow(targetUrl),
    makeStagingTestRow('https://example.test/stock-intel-staging-write-test/' + runId + '/article-2'),
    makeStagingTestRow('https://example.test/stock-intel-staging-write-test/' + otherRunId + '/article-1')
  ], 14);
  const { context } = loadProject({ spreadsheet: { getSheetByName: name => name === 'News_History' ? sheet : null } });

  const result = context.cleanupStagingTestArticles({ testRunId: runId });
  assert.strictEqual(result.success, true);
  assert.strictEqual(result.deleted, 1);
  assert.deepStrictEqual(sheet.rows.slice(1).map(row => row[4]), [
    'https://example.test/stock-intel-staging-write-test/' + runId + '/article-2',
    'https://example.test/stock-intel-staging-write-test/' + otherRunId + '/article-1'
  ]);
}

function testCleanupDeletesDuplicateRowsForOnlyTheExactTestUrl() {
  const runId = '0123456789abcdef0123456789abcdef';
  const targetUrl = 'https://example.test/stock-intel-staging-write-test/' + runId + '/article-1';
  const sheet = makeNewsHistorySheet([
    Array(14).fill(''),
    makeStagingTestRow(targetUrl),
    makeStagingTestRow(targetUrl),
    makeStagingTestRow(targetUrl, 'Unrelated headline', 'Other Source')
  ], 14);
  const { context } = loadProject({ spreadsheet: { getSheetByName: name => name === 'News_History' ? sheet : null } });

  const result = context.cleanupStagingTestArticles({ testRunId: runId });
  assert.strictEqual(result.success, true);
  assert.strictEqual(result.deleted, 2);
  assert.strictEqual(sheet.rows.length, 2);
  assert.strictEqual(sheet.rows[1][2], 'Unrelated headline');
}

function testCleanupPreservesPreexistingRowWithMatchingUrlButDifferentMarkers() {
  const runId = '0123456789abcdef0123456789abcdef';
  const targetUrl = 'https://example.test/stock-intel-staging-write-test/' + runId + '/article-1';
  const sheet = makeNewsHistorySheet([
    Array(14).fill(''),
    makeStagingTestRow(targetUrl, 'Pre-existing row', 'Existing Source')
  ], 14);
  const { context } = loadProject({ spreadsheet: { getSheetByName: name => name === 'News_History' ? sheet : null } });

  const result = context.cleanupStagingTestArticles({ testRunId: runId });
  assert.strictEqual(result.success, true);
  assert.strictEqual(result.deleted, 0);
  assert.strictEqual(sheet.rows.length, 2);
  assert.strictEqual(sheet.rows[1][2], 'Pre-existing row');
}

function testInvalidStagingTestRunUuidCannotInspectOrDelete() {
  const { context } = loadProject();
  for (const testRunId of ['short', '0123456789ABCDEF0123456789ABCDEF', '01234567-89ab-cdef-0123-456789abcdef']) {
    assert.throws(() => context.inspectStagingTestArticle({ testRunId }), /Invalid staging test run ID/);
    assert.throws(() => context.cleanupStagingTestArticles({ testRunId }), /Invalid staging test run ID/);
  }
}

function testNewRoutesRemainBehindExistingSharedSecretCheck() {
  const { context, calls } = loadProject();
  context.saveNewsArticlesBatch = data => {
    calls.push({ route: 'news_batch', data });
    return context.jsonResponse({ success: true, route: 'news_batch' });
  };
  context.reserveProviderCredit = data => {
    calls.push({ route: 'provider_usage_reserve', data });
    return context.jsonResponse({ success: true, allowed: true });
  };

  const denied = post(context, {
    type: 'news_batch',
    secret: 'incorrect',
    articles: []
  });
  assert.strictEqual(denied.success, false);
  assert.strictEqual(denied.error, 'Unauthorized');
  assert.strictEqual(calls.length, 0);

  const batchPayload = {
    type: 'news_batch',
    secret: 'staging-secret',
    articles: [{ headline: 'Example', source: 'Test', articleUrl: 'https://example.test/a' }]
  };
  const batchResult = post(context, batchPayload);
  assert.strictEqual(batchResult.success, true);
  assert.strictEqual(batchResult.route, 'news_batch');
  assert.strictEqual(calls[0].route, 'news_batch');
  assert.strictEqual(calls[0].data.articles.length, 1);

  const reservePayload = {
    type: 'provider_usage_reserve',
    secret: 'staging-secret',
    provider: 'NewsData.io',
    purpose: 'mainwatchlist_daily',
    credits: 1
  };
  const reserveResult = post(context, reservePayload);
  assert.strictEqual(reserveResult.success, true);
  assert.strictEqual(reserveResult.allowed, true);
  assert.strictEqual(calls[1].route, 'provider_usage_reserve');
}

function testExistingRoutesRemainReachable() {
  const { context, calls } = loadProject();
  const routes = [
    ['daily_batch_get', 'getDailyBatchProgress'],
    ['daily_batch_save', 'saveDailyBatchProgress'],
    ['daily_batch_get_latest', 'getLatestDailyBatchProgress'],
    ['news', 'saveNewsArticle'],
    ['sentiment_update', 'updateNewsSentiment']
  ];

  for (const [type, functionName] of routes) {
    context[functionName] = data => {
      calls.push({ type, data });
      return context.jsonResponse({ success: true, route: type });
    };
    const result = post(context, { type, secret: 'staging-secret', runDate: '2026-12-31' });
    assert.strictEqual(result.success, true, type);
    assert.strictEqual(result.route, type, type);
  }

  assert.strictEqual(calls.length, routes.length);
}

function testLegacyAlertFallbackStillRejectsMalformedRequests() {
  const { context } = loadProject();
  const result = post(context, {
    type: 'legacy_or_unknown',
    secret: 'staging-secret',
    date: 'bad-date',
    stock: '',
    alertLevel: 'BUY',
    priceChange: 'not-a-number'
  });
  assert.strictEqual(result.success, false);
  assert.strictEqual(result.error, 'Invalid alert data');
}

function testBulkArchiveMergesExistingAndIntraBatchDuplicates() {
  const existing = [
    Array(14).fill(''), // Existing News_History header row.
    ['2026-12-30', '2026-12-31', 'Older headline', 'Feed', 'https://example.test/existing',
      '=OLD()', '@OLDNAME', 4, 'COLLECTED', '', 'POSITIVE', 0.75, '2026-12-30T11:00:00Z', '2026-12-30T10:00:00+05:30']
  ];
  const sheet = makeNewsHistorySheet(existing, 14);
  const spreadsheet = {
    getSheetByName(name) { return name === 'News_History' ? sheet : null; }
  };
  const { context } = loadProject({ spreadsheet });

  const result = context.saveNewsArticlesBatch({
    articles: [
      {
        publishedDate: '2026-12-31', collectedDate: '2026-12-31',
        headline: 'Existing URL match', source: 'Feed',
        articleUrl: 'https://example.test/existing',
        matchedStockCodes: 'NSE:BBB', matchedStockNames: 'BBB Limited',
        relevanceScore: 7, alertStatus: 'MATCHED'
      },
      {
        publishedDate: '2026-12-31', collectedDate: '2026-12-31',
        headline: '=HYPERLINK("https://bad.test","click")',
        source: '+IMPORTXML("https://bad.test","//x")',
        articleUrl: 'https://example.test/new',
        matchedStockCodes: '=CMD()', matchedStockNames: '@SUM(1,1)',
        relevanceScore: 8, alertStatus: 'MATCHED'
      },
      {
        publishedDate: '2026-12-31', collectedDate: '2026-12-31',
        headline: 'New URL second match', source: 'Feed',
        articleUrl: 'https://example.test/new',
        matchedStockCodes: 'NSE:BBB', matchedStockNames: 'BBB Limited',
        relevanceScore: 9, alertStatus: 'MATCHED'
      },
      {
        publishedDate: '2026-12-31', collectedDate: '2026-12-31',
        headline: 'Invalid URL', source: 'Feed',
        articleUrl: 'javascript:alert(1)',
        matchedStockCodes: 'NSE:BAD', matchedStockNames: 'Bad Limited'
      }
    ]
  });

  assert.strictEqual(result.success, true);
  assert.strictEqual(result.appended, 1);
  assert.strictEqual(result.merged, 2);
  assert.strictEqual(result.rejected, 1);
  assert.strictEqual(sheet.rows.length, 3);
  assert.strictEqual(sheet.rows[1][4], 'https://example.test/existing');
  assert.strictEqual(sheet.rows[1][5], "'=OLD(), NSE:BBB");
  assert.strictEqual(sheet.rows[1][6], "'@OLDNAME, BBB Limited");
  assert.strictEqual(sheet.rows[1][10], 'POSITIVE', 'duplicate merge must preserve sentiment');
  assert.strictEqual(sheet.rows[1][11], 0.75, 'duplicate merge must preserve sentiment score');
  assert.strictEqual(sheet.rows[1][12], '2026-12-30T11:00:00Z', 'duplicate merge must preserve sentiment timestamp');
  assert.strictEqual(sheet.rows[2][4], 'https://example.test/new');
  assert.strictEqual(sheet.rows[2].length, 14);
  assert.strictEqual(sheet.rows[2][2], "'=HYPERLINK(\"https://bad.test\",\"click\")");
  assert.strictEqual(sheet.rows[2][3], "'+IMPORTXML(\"https://bad.test\",\"//x\")");
  assert.strictEqual(sheet.rows[2][5], "'=CMD(), NSE:BBB");
  assert.strictEqual(sheet.rows[2][6], "'@SUM(1, 1), BBB Limited");
}

function testBulkArchiveRequiresAnArticlesArray() {
  const { context } = loadProject();
  const result = context.saveNewsArticlesBatch({ articles: { headline: 'Not an array' } });
  assert.strictEqual(result.success, false);
  assert.match(result.error, /articles as an array/);
}

function testBulkArchiveRejectsMalformedArrayItemsWithoutAbortingValidItems() {
  const sheet = makeNewsHistorySheet([Array(14).fill('')], 14);
  const spreadsheet = {
    getSheetByName(name) { return name === 'News_History' ? sheet : null; }
  };
  const { context } = loadProject({ spreadsheet });
  const result = context.saveNewsArticlesBatch({
    articles: [
      null,
      [],
      { headline: 'Valid article', source: 'Feed', articleUrl: 'https://example.test/valid' }
    ]
  });
  assert.strictEqual(result.success, true);
  assert.strictEqual(result.appended, 1);
  assert.strictEqual(result.rejected, 2);
  assert.strictEqual(sheet.rows.length, 2);
  assert.strictEqual(sheet.rows[1][4], 'https://example.test/valid');
}

function testBulkArchiveRejectsMoreThanOneHundredArticles() {
  const sheet = makeNewsHistorySheet([], 14);
  const spreadsheet = {
    getSheetByName(name) { return name === 'News_History' ? sheet : null; }
  };
  const { context } = loadProject({ spreadsheet });
  const articles = Array.from({ length: 101 }, (_, index) => ({
    headline: 'Headline ' + index,
    source: 'Feed',
    articleUrl: 'https://example.test/' + index
  }));
  const result = context.saveNewsArticlesBatch({ articles });
  assert.strictEqual(result.success, false);
  assert.match(result.error, /at most 100 articles/);
  assert.strictEqual(sheet.rows.length, 0);
}

function testBulkArchiveFailsClosedWhenSheetSchemaIsTooNarrow() {
  const sheet = makeNewsHistorySheet([], 13);
  const spreadsheet = {
    getSheetByName(name) { return name === 'News_History' ? sheet : null; }
  };
  const { context } = loadProject({ spreadsheet });
  const result = context.saveNewsArticlesBatch({
    articles: [{
      headline: 'Headline',
      source: 'Feed',
      articleUrl: 'https://example.test/only'
    }]
  });
  assert.strictEqual(result.success, false);
  assert.match(result.error, /14-column A:N schema/);
}

function testBulkArchiveDryRunCalculatesWithoutWriting() {
  const existing = [
    Array(14).fill(''),
    ['2026-12-30', '2026-12-31', 'Older headline', 'Feed', 'https://example.test/existing',
      'NSE:AAA', 'AAA Limited', 4, 'COLLECTED', '', '', '', '', '']
  ];
  const sheet = makeNewsHistorySheet(existing, 14);
  const before = JSON.stringify(sheet.rows);
  const spreadsheet = {
    getSheetByName(name) { return name === 'News_History' ? sheet : null; }
  };
  const { context } = loadProject({ spreadsheet });
  const result = context.saveNewsArticlesBatch({
    dryRun: true,
    articles: [
      { headline: 'Existing URL match', source: 'Feed',
        articleUrl: 'https://example.test/existing',
        matchedStockCodes: 'NSE:BBB', matchedStockNames: 'BBB Limited' },
      { headline: 'New URL', source: 'Feed',
        articleUrl: 'https://example.test/new',
        matchedStockCodes: 'NSE:CCC', matchedStockNames: 'CCC Limited' },
      { headline: 'Bad URL', source: 'Feed', articleUrl: 'javascript:bad' }
    ]
  });
  assert.strictEqual(result.success, true);
  assert.strictEqual(result.dryRun, true);
  assert.strictEqual(result.appended, 1);
  assert.strictEqual(result.merged, 1);
  assert.strictEqual(result.rejected, 1);
  assert.strictEqual(JSON.stringify(sheet.rows), before);
}

function testFormulaLikeTextIsStoredAsLiteralTextAcrossRoutes() {
  const newsSheet = makeNewsHistorySheet([Array(14).fill('')], 14);
  const dailyRows = [Array(11).fill('')];
  const dailySheet = {
    rows: dailyRows,
    getLastRow() { return this.rows.length; },
    getRange(startRow, startColumn, numRows, numColumns) {
      return {
        getValues() {
          return Array.from({ length: numRows }, (_, r) =>
            Array.from({ length: numColumns }, (_, c) =>
              dailyRows[startRow - 1 + r]?.[startColumn - 1 + c] ?? ''
            )
          );
        },
        setValues(values) {
          values.forEach((newRow, r) => {
            while (dailyRows.length <= startRow - 1 + r) dailyRows.push([]);
            newRow.forEach((value, c) => {
              dailyRows[startRow - 1 + r][startColumn - 1 + c] = value;
            });
          });
        }
      };
    },
    appendRow(row) { dailyRows.push(row.slice()); }
  };
  const spreadsheet = {
    getSheetByName(name) {
      if (name === 'News_History') return newsSheet;
      if (name === 'Daily_Batch_Log') return dailySheet;
      return null;
    }
  };
  const { context } = loadProject({ spreadsheet });
  assert.strictEqual(context.safeSheetText('=1+1'), "'=1+1");
  assert.strictEqual(context.safeSheetText(' +1+1'), "' +1+1");
  assert.strictEqual(context.safeSheetText('ordinary text'), 'ordinary text');

  const saved = context.saveNewsArticle({
    headline: '=HYPERLINK("https://bad.test","click")',
    source: '@IMPORTXML',
    articleUrl: 'https://example.test/single',
    matchedStockCodes: '=CMD()',
    matchedStockNames: '+SUM(1,1)',
    alertStatus: '-formula'
  });
  assert.strictEqual(saved.success, true);
  assert.strictEqual(newsSheet.rows[1][2], "'=HYPERLINK(\"https://bad.test\",\"click\")");
  assert.strictEqual(newsSheet.rows[1][3], "'@IMPORTXML");
  assert.strictEqual(newsSheet.rows[1][5], "'=CMD()");
  assert.strictEqual(newsSheet.rows[1][6], "'+SUM(1,1)");
  assert.strictEqual(newsSheet.rows[1][8], "'-formula");

  const daily = context.saveDailyBatchProgress({
    runDate: '2026-12-31',
    stockCode: 'NSE:FORMULA',
    stockName: '=IMPORTXML',
    priority: '@priority',
    status: '+queued',
    analysis: '=HYPERLINK("bad")',
    error: '-ERROR()',
    newsFingerprint: '@fingerprint'
  });
  assert.strictEqual(daily.success, true);
  assert.strictEqual(dailyRows[1][2], "'=IMPORTXML");
  assert.strictEqual(dailyRows[1][4], "'@priority");
  assert.strictEqual(dailyRows[1][5], "'+queued");
  assert.strictEqual(dailyRows[1][6], "'=HYPERLINK(\"bad\")");
  assert.strictEqual(dailyRows[1][9], "'-ERROR()");

  const sentimentText = context.updateNewsSentiment({
    articleUrl: 'https://example.test/single',
    sentiment: '=IMPORTXML',
    sentimentScore: 0.4
  });
  const sentiment = JSON.parse(sentimentText.getContent());
  assert.strictEqual(sentiment.success, true);
  assert.strictEqual(newsSheet.rows[1][10], "'=IMPORTXML");
}


function testLatestDailyBatchIgnoresInvalidUpdatedAtDates() {
  const rows = [
    Array(11).fill('Header'),
    ['2026-12-30', 'NSE:AAA', 'AAA Limited', -21, 'PRIORITY', 'ERROR',
      'Old analysis', '', new Date('invalid'), 'old error', 'old-fingerprint'],
    ['2026-12-30', 'NSE:AAA', 'AAA Limited', -21, 'PRIORITY', 'DONE',
      'Latest analysis', '', new Date('2026-12-30T12:00:00Z'), '', 'latest-fingerprint']
  ];
  const dailySheet = {
    getLastRow() { return rows.length; },
    getRange(startRow, startColumn, numRows, numColumns) {
      return {
        getValues() {
          return rows.slice(startRow - 1, startRow - 1 + numRows)
            .map(row => row.slice(startColumn - 1, startColumn - 1 + numColumns));
        }
      };
    }
  };
  const spreadsheet = {
    getSheetByName(name) { return name === 'Daily_Batch_Log' ? dailySheet : null; }
  };
  const { context } = loadProject({ spreadsheet });
  const result = context.getLatestDailyBatchProgress({});
  const parsed = JSON.parse(result.getContent());
  assert.strictEqual(parsed.success, true);
  assert.strictEqual(parsed.records.length, 1);
  assert.strictEqual(parsed.records[0].status, 'DONE');
  assert.strictEqual(parsed.records[0].analysis, 'Latest analysis');
}


function testTelegramOutboxInitializationRequiresExplicitConfirmation() {
  const spreadsheet = makeOutboxSpreadsheet();
  const { context } = loadProject({ spreadsheet });
  const denied = post(context, {
    type: 'telegram_outbox_init',
    secret: 'staging-secret'
  });
  assert.strictEqual(denied.success, false);
  assert.strictEqual(spreadsheet.getSheetByName('Telegram_Outbox'), null);

  const created = post(context, {
    type: 'telegram_outbox_init',
    secret: 'staging-secret',
    confirm: 'CREATE_TELEGRAM_OUTBOX'
  });
  assert.strictEqual(created.success, true);
  assert.strictEqual(created.created, true);
  assert.deepStrictEqual(
    spreadsheet.getSheetByName('Telegram_Outbox').rows[0],
    [
      'alert_key', 'source', 'stock_code', 'event_date', 'message_text',
      'status', 'attempt_count', 'delivered_levels_json', 'pending_levels_json',
      'claim_token', 'claim_expires_at', 'telegram_message_id', 'created_at',
      'updated_at', 'next_attempt_at', 'last_error', 'event_value'
    ]
  );

  const repeated = post(context, {
    type: 'telegram_outbox_init',
    secret: 'staging-secret',
    confirm: 'CREATE_TELEGRAM_OUTBOX'
  });
  assert.strictEqual(repeated.success, true);
  assert.strictEqual(repeated.created, false);
}

function testTelegramOutboxSerializesClaimsAndDeduplicatesThresholdEscalations() {
  const { context, sheet } = initializedOutboxContext();
  const payload = {
    type: 'telegram_outbox_prepare',
    secret: 'staging-secret',
    alertKey: 'watchlist|2027-01-02|NSE:ABC',
    source: 'WATCHLIST',
    stockCode: 'NSE:ABC',
    eventDate: '2027-01-02',
    eventValue: -2.5,
    message: 'Alert NSE:ABC crossed -2%',
    levels: ['-2%']
  };
  const first = post(context, payload);
  assert.strictEqual(first.status, 'CLAIMED');
  assert.strictEqual(first.attemptCount, 0, 'claiming without starting must not consume a delivery attempt');
  assert.deepStrictEqual(Array.from(first.pendingLevels), ['-2%']);

  const concurrent = post(context, payload);
  assert.strictEqual(concurrent.status, 'IN_PROGRESS');
  assert.strictEqual(sheet.rows.length, 2);

  const started = post(context, {
    type: 'telegram_outbox_start',
    secret: 'staging-secret',
    alertKey: payload.alertKey,
    claimToken: first.claimToken
  });
  assert.strictEqual(started.success, true);
  assert.strictEqual(started.status, 'REQUEST_STARTED');

  const completed = post(context, {
    type: 'telegram_outbox_complete',
    secret: 'staging-secret',
    alertKey: payload.alertKey,
    claimToken: first.claimToken,
    messageId: '1001'
  });
  assert.strictEqual(completed.success, true);
  assert.strictEqual(completed.status, 'SENT');
  assert.deepStrictEqual(Array.from(completed.deliveredLevels), ['-2%']);

  const duplicate = post(context, payload);
  assert.strictEqual(duplicate.status, 'SENT');
  assert.strictEqual(duplicate.messageId, '1001');

  const escalation = post(context, {
    ...payload,
    eventValue: -5.2,
    message: 'Alert NSE:ABC crossed -5%',
    levels: ['-2%', '-5%']
  });
  assert.strictEqual(escalation.status, 'CLAIMED');
  assert.deepStrictEqual(Array.from(escalation.deliveredLevels), ['-2%']);
  assert.deepStrictEqual(Array.from(escalation.pendingLevels), ['-5%']);

  const escalationStarted = post(context, {
    type: 'telegram_outbox_start',
    secret: 'staging-secret',
    alertKey: payload.alertKey,
    claimToken: escalation.claimToken
  });
  assert.strictEqual(escalationStarted.success, true);
  const escalationCompleted = post(context, {
    type: 'telegram_outbox_complete',
    secret: 'staging-secret',
    alertKey: payload.alertKey,
    claimToken: escalation.claimToken,
    messageId: '1002'
  });
  assert.deepStrictEqual(Array.from(escalationCompleted.deliveredLevels), ['-2%', '-5%']);
  assert.strictEqual(sheet.rows.length, 2, 'one durable row per stock/day key');
}

function testTelegramOutboxRejectsDuplicateAlertKeys() {
  const { context, sheet } = initializedOutboxContext();
  const payload = {
    type: 'telegram_outbox_prepare',
    secret: 'staging-secret',
    alertKey: 'watchlist|2027-01-02|NSE:DUP',
    source: 'WATCHLIST',
    stockCode: 'NSE:DUP',
    eventDate: '2027-01-02',
    eventValue: -2.4,
    message: 'Duplicate-key safety test',
    levels: ['-2%']
  };
  const first = post(context, payload);
  assert.strictEqual(first.status, 'CLAIMED');
  sheet.appendRow(sheet.rows[1].slice());

  const duplicate = post(context, payload);
  assert.strictEqual(duplicate.success, false);
  assert.match(duplicate.error, /Duplicate Telegram_Outbox alert key/);
  assert.strictEqual(sheet.rows.length, 3);
}

function testTelegramOutboxValidatesDeterministicKeyDateAndThresholdValue() {
  const base = {
    type: 'telegram_outbox_prepare',
    secret: 'staging-secret',
    alertKey: 'watchlist|2027-01-02|NSE:VALID',
    source: 'WATCHLIST',
    stockCode: 'NSE:VALID',
    eventDate: '2027-01-02',
    eventValue: -2.5,
    message: 'Metadata validation test',
    levels: ['-2%']
  };

  let context = initializedOutboxContext().context;
  let result = post(context, { ...base, alertKey: 'watchlist|2027-01-02|NSE:OTHER' });
  assert.strictEqual(result.success, false);
  assert.match(result.error, /Invalid Telegram outbox alert metadata/);

  context = initializedOutboxContext().context;
  result = post(context, { ...base, eventDate: '2027-99-99', alertKey: 'watchlist|2027-99-99|NSE:VALID' });
  assert.strictEqual(result.success, false);
  assert.match(result.error, /Invalid Telegram outbox alert metadata/);

  context = initializedOutboxContext().context;
  result = post(context, { ...base, eventValue: -4.0, levels: ['-5%'] });
  assert.strictEqual(result.success, false);
  assert.match(result.error, /Invalid Telegram outbox alert metadata/);
}

function testTelegramOutboxReclaimsExpiredClaimButNeverRetriesAmbiguousRequest() {
  const { context, sheet } = initializedOutboxContext();
  const payload = {
    type: 'telegram_outbox_prepare',
    secret: 'staging-secret',
    alertKey: 'mainwatchlist|2027-01-02|NSE:XYZ',
    source: 'MAINWATCHLIST',
    stockCode: 'NSE:XYZ',
    eventDate: '2027-01-02',
    eventValue: -24.5,
    message: 'MainWatchlist weekly -20% alert',
    levels: []
  };
  const first = post(context, payload);
  assert.strictEqual(first.status, 'CLAIMED');
  sheet.rows[1][10] = new Date(Date.now() - 1000).toISOString();

  const reclaimed = post(context, payload);
  assert.strictEqual(reclaimed.status, 'CLAIMED');
  assert.notStrictEqual(reclaimed.claimToken, first.claimToken);
  assert.strictEqual(reclaimed.attemptCount, 0, 'expired pre-send claim must not consume a delivery attempt');

  const started = post(context, {
    type: 'telegram_outbox_start',
    secret: 'staging-secret',
    alertKey: payload.alertKey,
    claimToken: reclaimed.claimToken
  });
  assert.strictEqual(started.success, true);
  assert.strictEqual(started.attemptCount, 1);
  sheet.rows[1][10] = new Date(Date.now() - 1000).toISOString();

  const uncertain = post(context, payload);
  assert.strictEqual(uncertain.status, 'UNKNOWN');
  const repeated = post(context, payload);
  assert.strictEqual(repeated.status, 'UNKNOWN');
  assert.strictEqual(sheet.rows[1][5], 'UNKNOWN');
}

function testTelegramOutboxRetryableFailureHonoursDelayAndAttemptLimit() {
  const { context, sheet } = initializedOutboxContext();
  const payload = {
    type: 'telegram_outbox_prepare',
    secret: 'staging-secret',
    alertKey: 'mainwatchlist|2027-01-02|NSE:RETRY',
    source: 'MAINWATCHLIST',
    stockCode: 'NSE:RETRY',
    eventDate: '2027-01-02',
    eventValue: -23.1,
    message: 'Retryable alert',
    levels: []
  };

  let claim = post(context, payload);
  assert.strictEqual(claim.status, 'CLAIMED');
  post(context, {
    type: 'telegram_outbox_start',
    secret: 'staging-secret',
    alertKey: payload.alertKey,
    claimToken: claim.claimToken
  });
  const failed = post(context, {
    type: 'telegram_outbox_fail',
    secret: 'staging-secret',
    alertKey: payload.alertKey,
    claimToken: claim.claimToken,
    failureClass: 'RETRYABLE',
    retryAfterSeconds: 60,
    error: 'Telegram rate limited'
  });
  assert.strictEqual(failed.status, 'RETRYABLE_FAILED');
  assert.strictEqual(post(context, payload).status, 'RETRY_WAIT');

  sheet.rows[1][14] = new Date(Date.now() - 1000).toISOString();
  claim = post(context, payload);
  assert.strictEqual(claim.status, 'CLAIMED');
  assert.strictEqual(claim.attemptCount, 1);
  const secondStart = post(context, {
    type: 'telegram_outbox_start',
    secret: 'staging-secret',
    alertKey: payload.alertKey,
    claimToken: claim.claimToken
  });
  assert.strictEqual(secondStart.attemptCount, 2);
  const secondFailure = post(context, {
    type: 'telegram_outbox_fail',
    secret: 'staging-secret',
    alertKey: payload.alertKey,
    claimToken: claim.claimToken,
    failureClass: 'RETRYABLE',
    retryAfterSeconds: 1,
    error: 'Second retryable failure'
  });
  assert.strictEqual(secondFailure.status, 'RETRYABLE_FAILED');
  sheet.rows[1][14] = new Date(Date.now() - 1000).toISOString();
  claim = post(context, payload);
  assert.strictEqual(claim.status, 'CLAIMED');
  const thirdStart = post(context, {
    type: 'telegram_outbox_start',
    secret: 'staging-secret',
    alertKey: payload.alertKey,
    claimToken: claim.claimToken
  });
  assert.strictEqual(thirdStart.attemptCount, 3);
  const thirdFailure = post(context, {
    type: 'telegram_outbox_fail',
    secret: 'staging-secret',
    alertKey: payload.alertKey,
    claimToken: claim.claimToken,
    failureClass: 'RETRYABLE',
    retryAfterSeconds: 1,
    error: 'Third retryable failure'
  });
  assert.strictEqual(thirdFailure.status, 'TERMINAL_FAILED');
  assert.strictEqual(post(context, payload).status, 'TERMINAL_FAILED');
}





function testStagingOutboxCleanupDeletesOnlyExactTestUuidRow() {
  const { context, sheet } = initializedOutboxContext();
  const testRunId = 'a'.repeat(32);
  const stockCode = 'NSE:STAGINGTEST-' + testRunId.toUpperCase();
  const alertKey = 'watchlist|2027-01-02|' + stockCode;
  const claim = post(context, {
    type: 'telegram_outbox_prepare',
    secret: 'staging-secret',
    alertKey,
    source: 'WATCHLIST',
    stockCode,
    eventDate: '2027-01-02',
    eventValue: -2.4,
    message: 'STAGING_OUTBOX_TEST:' + testRunId,
    levels: ['-2%']
  });
  assert.strictEqual(claim.success, true, JSON.stringify(claim));
  assert.strictEqual(claim.status, 'CLAIMED');
  const started = post(context, {
    type: 'telegram_outbox_start',
    secret: 'staging-secret',
    alertKey,
    claimToken: claim.claimToken
  });
  assert.strictEqual(started.success, true, JSON.stringify(started));
  const completed = post(context, {
    type: 'telegram_outbox_complete',
    secret: 'staging-secret',
    alertKey,
    claimToken: claim.claimToken,
    messageId: 'staging-test-' + testRunId
  });
  assert.strictEqual(completed.success, true, JSON.stringify(completed));
  assert.strictEqual(completed.status, 'SENT');
  assert.strictEqual(sheet.rows.length, 2);
  assert.strictEqual(sheet.rows[1][0], alertKey);
  assert.strictEqual(sheet.rows[1][2], stockCode);
  assert.strictEqual(sheet.rows[1][4], 'STAGING_OUTBOX_TEST:' + testRunId);
  assert.strictEqual(sheet.rows[1][5], 'SENT');
  assert.strictEqual(sheet.rows[1][11], 'staging-test-' + testRunId);

  const deleted = post(context, {
    type: 'staging_test_outbox_cleanup',
    secret: 'staging-secret',
    testRunId,
    eventDate: '2027-01-02'
  });
  assert.strictEqual(deleted.success, true);
  assert.strictEqual(deleted.deleted, 1);
  assert.strictEqual(sheet.rows.length, 1);
  const repeated = post(context, {
    type: 'staging_test_outbox_cleanup',
    secret: 'staging-secret',
    testRunId,
    eventDate: '2027-01-02'
  });
  assert.strictEqual(repeated.success, true);
  assert.strictEqual(repeated.deleted, 0);
}

function testTelegramOutboxUnknownRequiresExplicitManualReconciliation() {
  const { context, sheet } = initializedOutboxContext();
  const payload = {
    type: 'telegram_outbox_prepare',
    secret: 'staging-secret',
    alertKey: 'mainwatchlist|2027-01-02|NSE:MANUAL',
    source: 'MAINWATCHLIST',
    stockCode: 'NSE:MANUAL',
    eventDate: '2027-01-02',
    eventValue: -24.5,
    message: 'Ambiguous MainWatchlist alert',
    levels: []
  };
  const claim = post(context, payload);
  const started = post(context, {
    type: 'telegram_outbox_start',
    secret: 'staging-secret',
    alertKey: payload.alertKey,
    claimToken: claim.claimToken
  });
  assert.strictEqual(started.success, true);
  sheet.rows[1][10] = new Date(Date.now() - 1000).toISOString();
  assert.strictEqual(post(context, payload).status, 'UNKNOWN');

  const denied = post(context, {
    type: 'telegram_outbox_reconcile',
    secret: 'staging-secret',
    alertKey: payload.alertKey,
    confirm: 'MARK_SENT'
  });
  assert.strictEqual(denied.success, false);

  const markedSent = post(context, {
    type: 'telegram_outbox_reconcile',
    secret: 'staging-secret',
    alertKey: payload.alertKey,
    confirm: 'MARK_SENT',
    messageId: '123'
  });
  assert.strictEqual(markedSent.success, true);
  assert.strictEqual(markedSent.status, 'SENT');
  assert.strictEqual(markedSent.messageId, '123');
  assert.strictEqual(post(context, payload).status, 'SENT');

  const notSentPayload = {
    ...payload,
    alertKey: 'mainwatchlist|2027-01-02|NSE:MANUAL2',
    stockCode: 'NSE:MANUAL2'
  };
  const secondClaim = post(context, notSentPayload);
  post(context, {
    type: 'telegram_outbox_start',
    secret: 'staging-secret',
    alertKey: notSentPayload.alertKey,
    claimToken: secondClaim.claimToken
  });
  sheet.rows[2][10] = new Date(Date.now() - 1000).toISOString();
  assert.strictEqual(post(context, notSentPayload).status, 'UNKNOWN');
  const markedNotSent = post(context, {
    type: 'telegram_outbox_reconcile',
    secret: 'staging-secret',
    alertKey: notSentPayload.alertKey,
    confirm: 'MARK_NOT_SENT'
  });
  assert.strictEqual(markedNotSent.success, true);
  assert.strictEqual(markedNotSent.status, 'PENDING');
  assert.strictEqual(post(context, notSentPayload).status, 'CLAIMED');
}

function testTelegramOutboxListsMainWatchlistCrossingMetadataForRetries() {
  const { context } = initializedOutboxContext();
  const payload = {
    type: 'telegram_outbox_prepare',
    secret: 'staging-secret',
    alertKey: 'mainwatchlist|2027-01-02|NSE:LIST',
    source: 'MAINWATCHLIST',
    stockCode: 'NSE:LIST',
    eventDate: '2027-01-02',
    eventValue: -28.75,
    message: 'Original weekly crossing',
    levels: []
  };
  const prepared = post(context, payload);
  assert.strictEqual(prepared.status, 'CLAIMED');

  const listed = post(context, {
    type: 'telegram_outbox_list_mainwatchlist',
    secret: 'staging-secret',
    fromDate: '2026-12-26',
    toDate: '2027-01-02'
  });
  assert.strictEqual(listed.success, true);
  assert.strictEqual(listed.records.length, 1);
  assert.strictEqual(listed.records[0].eventDate, '2027-01-02');
  assert.strictEqual(listed.records[0].eventValue, -28.75);
  assert.strictEqual(listed.records[0].alertKey, payload.alertKey);
}

function testTelegramOutboxDoesNotBlindlyCreateLegacyPendingMainWatchlistAlert() {
  const { context, sheet } = initializedOutboxContext();
  const payload = {
    type: 'telegram_outbox_prepare',
    secret: 'staging-secret',
    alertKey: 'mainwatchlist|2026-12-30|NSE:LEGACY',
    source: 'MAINWATCHLIST',
    stockCode: 'NSE:LEGACY',
    eventDate: '2026-12-30',
    eventValue: -26.0,
    message: 'Legacy pending MainWatchlist alert',
    levels: [],
    allowCreate: false
  };
  const legacy = post(context, payload);
  assert.strictEqual(legacy.status, 'LEGACY_UNRECONCILED');
  assert.strictEqual(sheet.rows.length, 1, 'legacy pending item must not be inserted or sent');

  const fresh = post(context, { ...payload, allowCreate: true });
  assert.strictEqual(fresh.status, 'CLAIMED');
  assert.strictEqual(sheet.rows.length, 2);
}

function testTelegramOutboxRoutesRequireSecretAndFailClosedOnBadSchema() {
  const spreadsheet = makeOutboxSpreadsheet(['wrong-header']);
  const { context } = loadProject({ spreadsheet });
  const denied = post(context, {
    type: 'telegram_outbox_get',
    secret: 'incorrect',
    alertKey: 'watchlist|2027-01-02|NSE:ABC'
  });
  assert.strictEqual(denied.success, false);
  assert.strictEqual(denied.error, 'Unauthorized');

  const malformed = post(context, {
    type: 'telegram_outbox_get',
    secret: 'staging-secret',
    alertKey: 'watchlist|2027-01-02|NSE:ABC'
  });
  assert.strictEqual(malformed.success, false);
  assert.match(malformed.error, /header mismatch/);
}

function run() {
  testStagingConfigDoesNotPointAtProduction();
  testStagingInspectIsScopedToTheExactRunArticleUrl();
  testCleanupDeletesOnlyExactUuidTestRecordsAndPreservesOtherRows();
  testCleanupDeletesDuplicateRowsForOnlyTheExactTestUrl();
  testCleanupPreservesPreexistingRowWithMatchingUrlButDifferentMarkers();
  testInvalidStagingTestRunUuidCannotInspectOrDelete();
  testNewRoutesRemainBehindExistingSharedSecretCheck();
  testTelegramOutboxInitializationRequiresExplicitConfirmation();
  testTelegramOutboxSerializesClaimsAndDeduplicatesThresholdEscalations();
testTelegramOutboxRejectsDuplicateAlertKeys();
testTelegramOutboxValidatesDeterministicKeyDateAndThresholdValue();
  testTelegramOutboxReclaimsExpiredClaimButNeverRetriesAmbiguousRequest();
  testTelegramOutboxRetryableFailureHonoursDelayAndAttemptLimit();
  testTelegramOutboxDoesNotBlindlyCreateLegacyPendingMainWatchlistAlert();
  testTelegramOutboxListsMainWatchlistCrossingMetadataForRetries();
  testTelegramOutboxUnknownRequiresExplicitManualReconciliation();
  testStagingOutboxCleanupDeletesOnlyExactTestUuidRow();
  testTelegramOutboxRoutesRequireSecretAndFailClosedOnBadSchema();
  testExistingRoutesRemainReachable();
  testLegacyAlertFallbackStillRejectsMalformedRequests();
  testBulkArchiveMergesExistingAndIntraBatchDuplicates();
  testBulkArchiveRejectsMalformedArrayItemsWithoutAbortingValidItems();
  testBulkArchiveRequiresAnArticlesArray();
  testBulkArchiveRejectsMoreThanOneHundredArticles();
  testBulkArchiveFailsClosedWhenSheetSchemaIsTooNarrow();
  testBulkArchiveDryRunCalculatesWithoutWriting();
  testFormulaLikeTextIsStoredAsLiteralTextAcrossRoutes();
  testLatestDailyBatchIgnoresInvalidUpdatedAtDates();
  process.stdout.write('Apps Script integrated staging harness: 17 scenarios passed\n');
}

run();
