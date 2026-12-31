'use strict';
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
const sourcePath = 'apps_script/staging/Code.gs';
const source = fs.readFileSync(sourcePath, 'utf8');

function createProject(options) {
  const properties = new Map();
  const triggerHandlers = [];
  const formulaCalls = {};
  const logs = [];
  let currentTicker = '';
  let lockHeld = false;

  const scriptProperties = {
    getProperty(key) { return properties.has(key) ? properties.get(key) : null; },
    setProperty(key, value) { properties.set(key, String(value)); },
    deleteProperty(key) { properties.delete(key); },
    getProperties() { return Object.fromEntries(properties.entries()); }
  };

  const rows = options.historyRows || [['Date', 'Stock', 'Volume']];
  const history = {
    rows,
    getLastRow() { return rows.length; },
    getRange(startRow, startColumn, numRows, numColumns) {
      return {
        getValues() {
          return Array.from({ length: numRows }, (_, r) =>
            Array.from({ length: numColumns }, (_, c) =>
              rows[startRow - 1 + r] && rows[startRow - 1 + r][startColumn - 1 + c] !== undefined
                ? rows[startRow - 1 + r][startColumn - 1 + c] : ''
            )
          );
        },
        setValues(values) {
          values.forEach((newRow, r) => {
            const index = startRow - 1 + r;
            while (rows.length <= index) rows.push([]);
            while (rows[index].length < startColumn - 1 + numColumns) rows[index].push('');
            newRow.forEach((value, c) => { rows[index][startColumn - 1 + c] = value; });
          });
        },
        setNumberFormat() {}
      };
    }
  };

  const watchlist = {
    getLastRow() { return options.tickers.length + 1; },
    getRange() {
      return { getDisplayValues() { return options.tickers.map(t => [t]); } };
    }
  };

  const temp = {
    clear() { currentTicker = ''; },
    getRange() {
      return {
        setFormula(formula) {
          const match = formula.match(/GOOGLEFINANCE\("([^"]+)"/);
          if (!match) throw new Error('Bad GOOGLEFINANCE formula');
          currentTicker = match[1];
          formulaCalls[currentTicker] = (formulaCalls[currentTicker] || 0) + 1;
        }
      };
    },
    getDataRange() {
      return {
        getValues() {
          const n = formulaCalls[currentTicker] || 1;
          const status = options.response ? options.response(currentTicker, n) : 'success';
          if (status === 'failure') return [['Date', 'Volume'], ['#N/A', '#N/A']];
          return [['Date', 'Volume'], [new Date('2026-12-29T18:30:00.000Z'), 100]];
        }
      };
    }
  };

  const sheets = {
    MainWatchlist: watchlist,
    Volume_History: history,
    _VolumeFetch: temp
  };
  if (options.dailyRows) {
    sheets.Daily_Batch_Log = {
      getLastRow() { return options.dailyRows.length; },
      getRange() {
        return { getValues() { return options.dailyRows.slice(1).map(row => row.slice()); } };
      }
    };
  }

  const spreadsheet = {
    getSheetByName(name) { return sheets[name] || null; },
    insertSheet(name) { sheets[name] = temp; return temp; }
  };

  const context = {
    Date, JSON, Number, String, Array, Math, Set, Map,
    LockService: {
      getScriptLock() {
        return {
          tryLock() { lockHeld = true; return true; },
          waitLock() { lockHeld = true; },
          hasLock() { return lockHeld; },
          releaseLock() { lockHeld = false; }
        };
      }
    },
    PropertiesService: { getScriptProperties() { return scriptProperties; } },
    SpreadsheetApp: {
      openById(id) {
        assert.strictEqual(id, '10VWCAPNXGf-K0RlV13szBKw6k3FTJLS6qBNgm9V4qiY');
        return spreadsheet;
      },
      getActiveSpreadsheet() {
        throw new Error('Standalone Apps Script must use openById.');
      },
      flush() {}
    },
    ScriptApp: {
      getProjectTriggers() {
        return triggerHandlers.map(handler => ({ getHandlerFunction() { return handler; } }));
      },
      deleteTrigger(trigger) {
        const i = triggerHandlers.indexOf(trigger.getHandlerFunction());
        if (i >= 0) triggerHandlers.splice(i, 1);
      },
      newTrigger(handler) {
        return {
          timeBased() { return this; },
          after() { return this; },
          create() { triggerHandlers.push(handler); return this; }
        };
      }
    },
    Utilities: {
      sleep() {},
      formatDate(date, timezone, format) {
        assert.strictEqual(timezone, 'Asia/Kolkata');
        assert.strictEqual(format, 'yyyy-MM-dd');
        return new Date(date.getTime() + 330 * 60000).toISOString().slice(0, 10);
      }
    },
    Logger: { log(message) { logs.push(String(message)); } },
    ContentService: {
      MimeType: { JSON: 'application/json' },
      createTextOutput(value) {
        return { getContent() { return value; }, setMimeType() { return this; } };
      }
    }
  };

  vm.createContext(context);
  vm.runInContext(source, context, { filename: sourcePath });
  return { context, properties, rows, formulaCalls, triggerHandlers, logs };
}

function testFailedTickerIsRetriedAfterInitialScan() {
  const p = createProject({
    tickers: ['NSE:AAA', 'NSE:BBB'],
    response(ticker, n) { return ticker === 'NSE:BBB' && n === 1 ? 'failure' : 'success'; }
  });
  p.context.collectVolumeHistory();
  assert.strictEqual(p.rows.length, 2);
  assert.strictEqual(p.rows[1][0], '2026-12-30',
    'IST midnight must retain the spreadsheet calendar date, not the prior UTC date');
  assert.strictEqual(p.properties.get('VOLUME_CURSOR'), '2');
  assert.deepStrictEqual(JSON.parse(p.properties.get('VOLUME_RETRY_TICKERS')),
    [{ ticker: 'NSE:BBB', attempts: 1 }]);
  assert.strictEqual(p.triggerHandlers.length, 1);

  p.context.collectVolumeHistory();
  assert.strictEqual(p.formulaCalls['NSE:AAA'], 1);
  assert.strictEqual(p.formulaCalls['NSE:BBB'], 2);
  assert.strictEqual(p.rows.length, 3);
  assert.strictEqual(p.properties.has('VOLUME_RETRY_TICKERS'), false);
  assert.strictEqual(p.properties.has('VOLUME_CURSOR'), false);
  assert.strictEqual(p.triggerHandlers.length, 0);
}

function testPermanentTickerFailureHasBoundedRetries() {
  const p = createProject({
    tickers: ['NSE:AAA', 'NSE:BBB'],
    response(ticker) { return ticker === 'NSE:BBB' ? 'failure' : 'success'; }
  });
  p.context.collectVolumeHistory();
  p.context.collectVolumeHistory();
  p.context.collectVolumeHistory();
  assert.strictEqual(p.formulaCalls['NSE:BBB'], 3);
  assert.strictEqual(p.properties.has('VOLUME_RETRY_TICKERS'), false);
  assert.strictEqual(p.properties.has('VOLUME_CURSOR'), false);
  assert.strictEqual(p.triggerHandlers.length, 0);
  assert(p.logs.some(x => x.includes('next full rotation')));
}

function testEndOfListCursorWithoutRetryQueueRestartsFullScan() {
  const project = createProject({ tickers: ['NSE:AAA'] });
  project.properties.set('VOLUME_CURSOR', '1');
  project.context.collectVolumeHistory();
  assert.strictEqual(project.formulaCalls['NSE:AAA'], 1);
  assert.strictEqual(project.rows.length, 2);
  assert.strictEqual(project.properties.has('VOLUME_CURSOR'), false);
  assert.strictEqual(project.properties.has('VOLUME_RETRY_TICKERS'), false);
}


function testLegacyFailedTickerListMigratesToRetryQueue() {
  const p = createProject({ tickers: ['NSE:AAA', 'NSE:BBB'] });
  p.properties.set('VOLUME_CURSOR', '2');
  p.properties.set('VOLUME_FAILED_TICKERS', JSON.stringify(['NSE:BBB']));
  p.context.collectVolumeHistory();
  assert.strictEqual(p.formulaCalls['NSE:AAA'], undefined);
  assert.strictEqual(p.formulaCalls['NSE:BBB'], 1);
  assert.strictEqual(p.properties.has('VOLUME_FAILED_TICKERS'), false);
  assert.strictEqual(p.properties.has('VOLUME_RETRY_TICKERS'), false);
  assert.strictEqual(p.properties.has('VOLUME_CURSOR'), false);
}

function testMalformedRetryQueueFailsClosed() {
  const p = createProject({ tickers: ['NSE:AAA'] });
  p.properties.set('VOLUME_RETRY_TICKERS', 'not-json');
  assert.throws(() => p.context.collectVolumeHistory(), /retry queue is unreadable/);
  assert.strictEqual(p.properties.get('VOLUME_RETRY_TICKERS'), 'not-json');
  assert.strictEqual(p.formulaCalls['NSE:AAA'], undefined);
}

function testStandaloneLatestBatchReadUsesConfiguredSpreadsheet() {
  const p = createProject({
    tickers: [],
    dailyRows: [
      Array(11).fill('Header'),
      [new Date('2026-12-29T18:30:00.000Z'), 'NSE:AAA', 'AAA Limited', -21, 'PRIORITY', 'DONE',
        'Analysis', '', '2026-12-31T12:00:00Z', '', 'fingerprint']
    ]
  });
  const raw = p.context.getLatestDailyBatchProgress({});
  const result = JSON.parse(raw.getContent());
  assert.strictEqual(result.success, true);
  assert.strictEqual(result.records.length, 1);
  assert.strictEqual(result.records[0].stockCode, 'NSE:AAA');
  assert.strictEqual(result.records[0].runDate, '2026-12-30',
    'latest progress must return the spreadsheet-local calendar date');
}

function testDailyBatchGetMatchesISTDateValues() {
  const project = createProject({
    tickers: [],
    dailyRows: [
      Array(11).fill('Header'),
      [new Date('2026-12-29T18:30:00.000Z'), 'NSE:AAA', 'AAA Limited', -21, 'PRIORITY', 'DONE',
        'Analysis', '', '2026-12-31T12:00:00Z', '', 'fingerprint']
    ]
  });
  const raw = project.context.getDailyBatchProgress({ runDate: '2026-12-30' });
  const result = JSON.parse(raw.getContent());
  assert.strictEqual(result.success, true);
  assert.strictEqual(result.records.length, 1);
  assert.strictEqual(result.records[0].runDate, '2026-12-30');
}


function testIsoDateStringNormalizesToIndiaCalendarDate() {
  const p = createProject({ tickers: [] });
  assert.strictEqual(
    p.context.normalizeDate('2026-12-29T18:30:00.000Z'),
    '2026-12-30',
    'UTC timestamp at 18:30 must become the next India calendar date'
  );
  assert.strictEqual(
    p.context.alertLogDateKey('2026-12-29T18:30:00.000Z'),
    '2026-12-30',
    'Alert_Log duplicate keys must use the same India date normalization'
  );
  assert.strictEqual(
    p.context.normalizeDate('2026-12-30'),
    '2026-12-30',
    'date-only strings must not be shifted'
  );
}

function testFormulaLikeMainWatchlistTickerIsSkipped() {
  const project = createProject({ tickers: ['=IMPORTXML("bad")', 'NSE:SAFE', 'NSE:M&M'] });
  project.context.collectVolumeHistory();
  assert.strictEqual(project.formulaCalls['=IMPORTXML("bad")'], undefined);
  assert.strictEqual(project.formulaCalls['NSE:SAFE'], 1);
  assert.strictEqual(project.formulaCalls['NSE:M&M'], 1, 'valid NSE symbols may contain ampersands');
  assert(project.logs.some(message => message.includes('Skipping invalid MainWatchlist ticker')));
}

function run() {
  testFailedTickerIsRetriedAfterInitialScan();
  testPermanentTickerFailureHasBoundedRetries();
  testEndOfListCursorWithoutRetryQueueRestartsFullScan();
  testMalformedRetryQueueFailsClosed();
  testLegacyFailedTickerListMigratesToRetryQueue();
  testStandaloneLatestBatchReadUsesConfiguredSpreadsheet();
  testDailyBatchGetMatchesISTDateValues();
  testFormulaLikeMainWatchlistTickerIsSkipped();
  testIsoDateStringNormalizesToIndiaCalendarDate();
  process.stdout.write('Apps Script volume recovery harness: 9 scenarios passed\n');
}
run();
