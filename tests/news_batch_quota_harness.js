'use strict';

const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const sourcePath = 'apps_script/NewsBatchUsagePatch.gs';
const source = fs.readFileSync(sourcePath, 'utf8');

function createHarness(startTimeMs) {
  let nowMs = startTimeMs;
  let lockAvailable = true;
  const store = new Map();

  class FixedDate extends Date {
    constructor(...args) {
      super(...(args.length ? args : [nowMs]));
    }
    static now() {
      return nowMs;
    }
  }

  const properties = {
    getProperty(key) {
      return store.has(key) ? store.get(key) : null;
    },
    setProperty(key, value) {
      store.set(key, String(value));
      return properties;
    },
    getProperties() {
      return Object.fromEntries(store.entries());
    }
  };

  const context = {
    Date: FixedDate,
    JSON,
    Number,
    String,
    Array,
    Math,
    LockService: {
      getScriptLock() {
        return {
          tryLock() { return lockAvailable; },
          hasLock() { return lockAvailable; },
          releaseLock() {}
        };
      }
    },
    PropertiesService: {
      getScriptProperties() { return properties; }
    },
    Utilities: {
      formatDate(date, timezone, format) {
        const shifted = new Date(
          date.getTime() + (timezone === 'Asia/Kolkata' ? 330 : 0) * 60000
        );
        if (format === 'yyyyMM') {
          return shifted.toISOString().slice(0, 7).replace('-', '');
        }
        if (format === 'yyyyMMdd') {
          return shifted.toISOString().slice(0, 10).replace(/-/g, '');
        }
        throw new Error('Unexpected date format: ' + format);
      }
    },
    jsonResponse(value) { return value; }
  };

  vm.createContext(context);
  vm.runInContext(source, context, { filename: sourcePath });

  return {
    reserve(data) { return context.reserveProviderCredit(data); },
    properties,
    setNow(value) { nowMs = value; },
    setLockAvailable(value) { lockAvailable = value; }
  };
}

const TAVILY_MAIN = { provider: 'Tavily', purpose: 'mainwatchlist_daily' };
const TAVILY_WATCH = { provider: 'Tavily', purpose: 'watchlist_alert' };
const NEWSDATA = { provider: 'NewsData.io', purpose: 'mainwatchlist_daily' };

function dayOfDecember(day) {
  return Date.UTC(2026, 11, day, 12, 0, 0);
}

function testMonthlyTavilyAllocationsAndHardCap() {
  const h = createHarness(dayOfDecember(1));

  // MainWatchlist: 23 full days (690), then 10 credits = 700.
  for (let day = 1; day <= 23; day += 1) {
    h.setNow(dayOfDecember(day));
    for (let n = 0; n < 30; n += 1) {
      assert.strictEqual(h.reserve(TAVILY_MAIN).allowed, true);
    }
  }
  h.setNow(dayOfDecember(24));
  for (let n = 0; n < 10; n += 1) {
    assert.strictEqual(h.reserve(TAVILY_MAIN).allowed, true);
  }

  // Protect the Watchlist base allocation.
  for (let day = 1; day <= 10; day += 1) {
    h.setNow(dayOfDecember(day));
    for (let n = 0; n < 10; n += 1) {
      assert.strictEqual(h.reserve(TAVILY_WATCH).allowed, true);
    }
  }

  // MainWatchlist uses the shared 150-credit reserve after its base 700.
  for (let day = 25; day <= 29; day += 1) {
    h.setNow(dayOfDecember(day));
    for (let n = 0; n < 30; n += 1) {
      assert.strictEqual(h.reserve(TAVILY_MAIN).allowed, true);
    }
  }

  h.setNow(dayOfDecember(30));
  const denied = h.reserve(TAVILY_MAIN);
  assert.strictEqual(denied.allowed, false);
  assert.strictEqual(denied.used, 950);
  assert.strictEqual(denied.limit, 950);

  const ledger = JSON.parse(h.properties.getProperty('TAVILY_MONTHLY_USAGE_202612'));
  assert.deepStrictEqual(
    {
      mainwatchlist: ledger.mainwatchlist,
      watchlist: ledger.watchlist,
      reserve: ledger.reserve
    },
    { mainwatchlist: 700, watchlist: 100, reserve: 150 }
  );
}

function testWatchlistCanUseTheSharedReserve() {
  const h = createHarness(dayOfDecember(1));

  // MainWatchlist consumes its protected base allocation.
  for (let day = 1; day <= 23; day += 1) {
    h.setNow(dayOfDecember(day));
    for (let n = 0; n < 30; n += 1) {
      assert.strictEqual(h.reserve(TAVILY_MAIN).allowed, true);
    }
  }
  h.setNow(dayOfDecember(24));
  for (let n = 0; n < 10; n += 1) {
    assert.strictEqual(h.reserve(TAVILY_MAIN).allowed, true);
  }

  // Watchlist first uses its 100-credit base allocation, then the shared
  // 150-credit reserve. The 10-per-day burst guard remains active.
  for (let day = 1; day <= 25; day += 1) {
    h.setNow(dayOfDecember(day));
    let last;
    for (let n = 0; n < 10; n += 1) {
      last = h.reserve(TAVILY_WATCH);
      assert.strictEqual(last.allowed, true);
    }
    if (day > 10) {
      assert.strictEqual(last.chargedBucket, 'RESERVE');
    }
  }

  const blocked = h.reserve(TAVILY_MAIN);
  assert.strictEqual(blocked.allowed, false);
  assert.strictEqual(blocked.used, 950);
  const ledger = JSON.parse(h.properties.getProperty('TAVILY_MONTHLY_USAGE_202612'));
  assert.deepStrictEqual(
    {
      mainwatchlist: ledger.mainwatchlist,
      watchlist: ledger.watchlist,
      reserve: ledger.reserve
    },
    { mainwatchlist: 700, watchlist: 100, reserve: 150 }
  );
}

function testTavilyMonthlyLedgerRollsOverAtUtcMonthBoundary() {
  const h = createHarness(Date.UTC(2026, 11, 31, 23, 59, 0));
  const december = h.reserve(TAVILY_MAIN);
  assert.strictEqual(december.allowed, true);
  assert.strictEqual(december.used, 1);

  h.setNow(Date.UTC(2027, 0, 1, 0, 1, 0));
  const january = h.reserve(TAVILY_MAIN);
  assert.strictEqual(january.allowed, true);
  assert.strictEqual(january.used, 1);

  const decemberLedger = JSON.parse(
    h.properties.getProperty('TAVILY_MONTHLY_USAGE_202612')
  );
  const januaryLedger = JSON.parse(
    h.properties.getProperty('TAVILY_MONTHLY_USAGE_202701')
  );
  assert.strictEqual(decemberLedger.mainwatchlist, 1);
  assert.strictEqual(januaryLedger.mainwatchlist, 1);
  // New daily burst keys are not treated as legacy migration keys.
  assert.strictEqual(
    h.properties.getProperty('TAVILY_BURST_CREDITS_MAINWATCHLIST_20270101'),
    '2'
  );
  assert.strictEqual(
    h.properties.getProperty('TAVILY_DAILY_CREDITS_MAINWATCHLIST_20270101'),
    null
  );
}

function testTavilyDailyBurstCaps() {
  const h = createHarness(dayOfDecember(1));
  for (let i = 0; i < 30; i += 1) {
    assert.strictEqual(h.reserve(TAVILY_MAIN).allowed, true);
  }
  const mainDenied = h.reserve(TAVILY_MAIN);
  assert.strictEqual(mainDenied.allowed, false);
  assert.strictEqual(mainDenied.dailyLimit, 30);

  for (let i = 0; i < 10; i += 1) {
    assert.strictEqual(h.reserve(TAVILY_WATCH).allowed, true);
  }
  const watchDenied = h.reserve(TAVILY_WATCH);
  assert.strictEqual(watchDenied.allowed, false);
  assert.strictEqual(watchDenied.dailyLimit, 10);
}

function testLegacyTavilyCountersMigrateWithoutResettingUsage() {
  const h = createHarness(Date.UTC(2026, 11, 30, 12, 0, 0));
  h.properties.setProperty('TAVILY_DAILY_CREDITS_MAINWATCHLIST_20261230', '5');
  h.properties.setProperty('TAVILY_DAILY_CREDITS_WATCHLIST_20261230', '3');

  const result = h.reserve(TAVILY_MAIN);
  assert.strictEqual(result.allowed, true);
  assert.strictEqual(result.used, 9);
  const ledger = JSON.parse(h.properties.getProperty('TAVILY_MONTHLY_USAGE_202612'));
  // The migrated five-credit counter is preserved, then the current
  // reservation adds one additional MainWatchlist credit.
  assert.strictEqual(ledger.mainwatchlist, 6);
  assert.strictEqual(ledger.watchlist, 3);
  assert.strictEqual(ledger.reserve, 0);
}

function testTavilyCorruptLedgerAndLockFailuresFailClosed() {
  const corrupt = createHarness(dayOfDecember(1));
  corrupt.properties.setProperty('TAVILY_MONTHLY_USAGE_202612', '{bad-json');
  let result = corrupt.reserve(TAVILY_MAIN);
  assert.strictEqual(result.success, false);
  assert.strictEqual(result.allowed, false);

  const locked = createHarness(dayOfDecember(1));
  locked.setLockAvailable(false);
  result = locked.reserve(TAVILY_MAIN);
  assert.strictEqual(result.success, false);
  assert.strictEqual(result.allowed, false);
  assert.strictEqual(
    locked.properties.getProperty('TAVILY_MONTHLY_USAGE_202612'),
    null
  );
}

function testNewsDataRollingTwentyFourHourBudgetAndExpiry() {
  const h = createHarness(Date.UTC(2026, 11, 30, 17, 0, 0));
  const first = h.reserve(NEWSDATA);
  // Includes the one real NewsData smoke-test request seeded inside the window.
  assert.strictEqual(first.used, 2);
  assert.strictEqual(first.limit, 200);

  for (let i = 0; i < 198; i += 1) {
    assert.strictEqual(h.reserve(NEWSDATA).allowed, true);
  }
  const denied = h.reserve(NEWSDATA);
  assert.strictEqual(denied.allowed, false);
  assert.strictEqual(denied.used, 200);

  h.setNow(Date.UTC(2026, 11, 31, 17, 1, 0));
  const afterExpiry = h.reserve(NEWSDATA);
  assert.strictEqual(afterExpiry.allowed, true);
  assert.strictEqual(afterExpiry.used, 1);
}

function testNewsDataMalformedLedgerFailsClosed() {
  for (const malformed of ['not-json', '{}', '["bad-timestamp"]']) {
    const h = createHarness(Date.UTC(2026, 11, 30, 17, 0, 0));
    h.properties.setProperty('NEWSDATA_CREDIT_TIMESTAMPS', malformed);
    const result = h.reserve(NEWSDATA);
    assert.strictEqual(result.success, false, malformed);
    assert.strictEqual(result.allowed, false, malformed);
  }
}

function run() {
  testMonthlyTavilyAllocationsAndHardCap();
  testWatchlistCanUseTheSharedReserve();
  testTavilyMonthlyLedgerRollsOverAtUtcMonthBoundary();
  testTavilyDailyBurstCaps();
  testLegacyTavilyCountersMigrateWithoutResettingUsage();
  testTavilyCorruptLedgerAndLockFailuresFailClosed();
  testNewsDataRollingTwentyFourHourBudgetAndExpiry();
  testNewsDataMalformedLedgerFailsClosed();
  process.stdout.write('Apps Script quota harness: 8 scenarios passed\\n');
}

run();
