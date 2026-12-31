'use strict';

const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

let sourcePath = 'apps_script/production/Code.gs';
let source = fs.readFileSync(sourcePath, 'utf8');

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
    deleteProperty(key) {
      store.delete(key);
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
        if (format === 'dd') {
          return shifted.toISOString().slice(8, 10);
        }
        if (format === 'HHmm') {
          return shifted.toISOString().slice(11, 16).replace(':', '');
        }
        throw new Error('Unexpected date format: ' + format);
      }
    },
    jsonResponse(value) { return value; }
  };

  vm.createContext(context);
  vm.runInContext(source, context, { filename: sourcePath });
  // Use a plain result object, matching the quota harness assertions.
  context.jsonResponse = value => value;

  return {
    reserve(data) { return context.reserveProviderCredit(data); },
    properties,
    setNow(value) { nowMs = value; },
    advance(milliseconds) { nowMs += milliseconds; },
    setLockAvailable(value) { lockAvailable = value; }
  };
}

const TAVILY_MAIN = { provider: 'Tavily', purpose: 'mainwatchlist_daily', credits: 2 };
const TAVILY_WATCH = { provider: 'Tavily', purpose: 'watchlist_alert', credits: 2 };
const NEWSDATA = { provider: 'NewsData.io', purpose: 'mainwatchlist_daily', credits: 1 };

function dayOfDecember(day) {
  return Date.UTC(2026, 11, day, 12, 0, 0);
}

function testMonthlyTavilyAllocationsAndHardCap() {
  const h = createHarness(dayOfDecember(1));

  // MainWatchlist base: 15 Advanced searches/day x 10 days = 300 credits.
  // Watchlist base: 25 Advanced searches/day x 10 days = 500 credits.
  for (let day = 1; day <= 10; day += 1) {
    h.setNow(dayOfDecember(day));
    for (let n = 0; n < 15; n += 1) {
      assert.strictEqual(h.reserve(TAVILY_MAIN).allowed, true);
    }
    for (let n = 0; n < 25; n += 1) {
      assert.strictEqual(h.reserve(TAVILY_WATCH).allowed, true);
    }
  }

  // MainWatchlist can use the 75-search shared reserve after its 300-credit
  // base allocation; daily burst remains 15 searches / 30 credits.
  for (let day = 11; day <= 15; day += 1) {
    h.setNow(dayOfDecember(day));
    for (let n = 0; n < 15; n += 1) {
      assert.strictEqual(h.reserve(TAVILY_MAIN).allowed, true);
    }
  }

  h.setNow(dayOfDecember(16));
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
    { mainwatchlist: 300, watchlist: 500, reserve: 150 }
  );
}

function testWatchlistCanUseTheSharedReserve() {
  const h = createHarness(dayOfDecember(1));

  // MainWatchlist consumes its protected 300-credit base allocation.
  for (let day = 1; day <= 10; day += 1) {
    h.setNow(dayOfDecember(day));
    for (let n = 0; n < 15; n += 1) {
      assert.strictEqual(h.reserve(TAVILY_MAIN).allowed, true);
    }
  }

  // Watchlist consumes its 500-credit base allocation: 25 searches/day
  // over ten days. It then borrows all 75 searches from the shared reserve.
  for (let day = 11; day <= 20; day += 1) {
    h.setNow(dayOfDecember(day));
    for (let n = 0; n < 25; n += 1) {
      assert.strictEqual(h.reserve(TAVILY_WATCH).allowed, true);
    }
  }
  for (let day = 21; day <= 23; day += 1) {
    h.setNow(dayOfDecember(day));
    for (let n = 0; n < 25; n += 1) {
      const result = h.reserve(TAVILY_WATCH);
      assert.strictEqual(result.allowed, true);
      if (n === 0) {
        assert.strictEqual(result.chargedBucket, 'RESERVE');
      }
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
    { mainwatchlist: 300, watchlist: 500, reserve: 150 }
  );
}

function testTavilyMonthlyLedgerRollsOverAtIstMonthBoundary() {
  // 23:59 IST on Dec 31, then 00:01 IST on Jan 1.
  const h = createHarness(Date.UTC(2026, 11, 31, 18, 29, 0));
  const december = h.reserve(TAVILY_MAIN);
  assert.strictEqual(december.allowed, true);
  assert.strictEqual(december.used, 2);

  h.setNow(Date.UTC(2026, 11, 31, 18, 31, 0));
  const resetGrace = h.reserve(TAVILY_MAIN);
  assert.strictEqual(resetGrace.allowed, false);
  assert.strictEqual(resetGrace.resetGrace, true);
  assert.strictEqual(resetGrace.resetAfter, '06:00 IST');
  assert.strictEqual(h.properties.getProperty('TAVILY_MONTHLY_USAGE_202701'), null);
  assert.strictEqual(h.properties.getProperty('TAVILY_BURST_CREDITS_MAINWATCHLIST_20270101'), null);

  // Allow reservations only after the 06:00 IST grace window.
  h.setNow(Date.UTC(2027, 0, 1, 0, 31, 0));
  const january = h.reserve(TAVILY_MAIN);
  assert.strictEqual(january.allowed, true);
  assert.strictEqual(january.used, 2);

  const decemberLedger = JSON.parse(
    h.properties.getProperty('TAVILY_MONTHLY_USAGE_202612')
  );
  const januaryLedger = JSON.parse(
    h.properties.getProperty('TAVILY_MONTHLY_USAGE_202701')
  );
  assert.strictEqual(decemberLedger.mainwatchlist, 2);
  assert.strictEqual(januaryLedger.mainwatchlist, 2);
  // New daily burst keys are not treated as legacy migration keys.
  assert.strictEqual(
    h.properties.getProperty('TAVILY_BURST_CREDITS_MAINWATCHLIST_20270101'),
    '2',
    'new IST day must start a fresh daily burst counter at the month boundary'
  );
  assert.strictEqual(
    h.properties.getProperty('TAVILY_DAILY_CREDITS_MAINWATCHLIST_20270101'),
    null
  );
}

function testTavilyDailyBurstCaps() {
  const h = createHarness(dayOfDecember(1));
  // 30 MainWatchlist credits = 15 Advanced Search requests per day.
  for (let i = 0; i < 15; i += 1) {
    assert.strictEqual(h.reserve(TAVILY_MAIN).allowed, true);
  }
  const mainDenied = h.reserve(TAVILY_MAIN);
  assert.strictEqual(mainDenied.allowed, false);
  assert.strictEqual(mainDenied.dailyLimit, 30);
  assert.strictEqual(mainDenied.dailyUsed, 30);

  // 50 Watchlist credits = 25 Advanced Search requests per day.
  for (let i = 0; i < 25; i += 1) {
    assert.strictEqual(h.reserve(TAVILY_WATCH).allowed, true);
  }
  const watchDenied = h.reserve(TAVILY_WATCH);
  assert.strictEqual(watchDenied.allowed, false);
  assert.strictEqual(watchDenied.dailyLimit, 50);
  assert.strictEqual(watchDenied.dailyUsed, 50);
}

function testLegacyTavilyCountersMigrateWithoutResettingUsage() {
  const h = createHarness(Date.UTC(2026, 11, 30, 12, 0, 0));
  h.properties.setProperty('TAVILY_DAILY_CREDITS_MAINWATCHLIST_20261230', '5');
  h.properties.setProperty('TAVILY_DAILY_CREDITS_WATCHLIST_20261230', '3');

  const result = h.reserve(TAVILY_MAIN);
  assert.strictEqual(result.allowed, true);
  assert.strictEqual(result.used, 10);
  const ledger = JSON.parse(h.properties.getProperty('TAVILY_MONTHLY_USAGE_202612'));
  // The migrated five-credit counter is preserved, then the current
  // reservation adds one additional MainWatchlist credit.
  assert.strictEqual(ledger.mainwatchlist, 7);
  assert.strictEqual(ledger.watchlist, 3);
  assert.strictEqual(ledger.reserve, 0);
}

function testLegacyDailyBurstCountersCarryForwardWithoutReset() {
  const main = createHarness(dayOfDecember(1));
  main.properties.setProperty(
    'TAVILY_DAILY_CREDITS_MAINWATCHLIST_20261201',
    '29'
  );
  const mainDenied = main.reserve(TAVILY_MAIN);
  assert.strictEqual(mainDenied.allowed, false);
  assert.strictEqual(mainDenied.dailyUsed, 29);
  assert.strictEqual(mainDenied.dailyLimit, 30);
  assert.strictEqual(
    main.properties.getProperty('TAVILY_BURST_CREDITS_MAINWATCHLIST_20261201'),
    null
  );

  const watch = createHarness(dayOfDecember(1));
  watch.properties.setProperty(
    'TAVILY_DAILY_CREDITS_WATCHLIST_20261201',
    '49'
  );
  const watchDenied = watch.reserve(TAVILY_WATCH);
  assert.strictEqual(watchDenied.allowed, false);
  assert.strictEqual(watchDenied.dailyUsed, 49);
  assert.strictEqual(watchDenied.dailyLimit, 50);
  assert.strictEqual(
    watch.properties.getProperty('TAVILY_BURST_CREDITS_WATCHLIST_20261201'),
    null
  );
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

function testAdvancedSearchReservesTwoCreditsAcrossBaseAndReserve() {
  const h = createHarness(dayOfDecember(1));
  h.properties.setProperty('TAVILY_MONTHLY_USAGE_202612', JSON.stringify({
    mainwatchlist: 299,
    watchlist: 0,
    reserve: 0
  }));

  const result = h.reserve(TAVILY_MAIN);
  assert.strictEqual(result.allowed, true);
  assert.strictEqual(result.requestedCredits, 2);
  assert.strictEqual(result.used, 301);
  assert.strictEqual(result.chargedBucket, 'BASE+RESERVE');
  assert.strictEqual(result.chargedBaseCredits, 1);
  assert.strictEqual(result.chargedReserveCredits, 1);
  const ledger = JSON.parse(h.properties.getProperty('TAVILY_MONTHLY_USAGE_202612'));
  assert.deepStrictEqual(
    { mainwatchlist: ledger.mainwatchlist, reserve: ledger.reserve },
    { mainwatchlist: 300, reserve: 1 }
  );
  assert.strictEqual(
    h.properties.getProperty('TAVILY_BURST_CREDITS_MAINWATCHLIST_20261201'),
    '2'
  );
}

function testAdvancedSearchIsDeniedWithoutPartialReservation() {
  const h = createHarness(dayOfDecember(1));
  h.properties.setProperty('TAVILY_MONTHLY_USAGE_202612', JSON.stringify({
    mainwatchlist: 300,
    watchlist: 0,
    reserve: 149
  }));

  const result = h.reserve(TAVILY_MAIN);
  assert.strictEqual(result.allowed, false);
  assert.strictEqual(result.used, 449);
  assert.strictEqual(
    h.properties.getProperty('TAVILY_MONTHLY_USAGE_202612'),
    JSON.stringify({ mainwatchlist: 300, watchlist: 0, reserve: 149 })
  );
  assert.strictEqual(
    h.properties.getProperty('TAVILY_BURST_CREDITS_MAINWATCHLIST_20261201'),
    null
  );
}

function testAdvancedSearchDoesNotExceedDailyCreditCap() {
  const h = createHarness(dayOfDecember(1));
  h.properties.setProperty(
    'TAVILY_MONTHLY_USAGE_202612',
    JSON.stringify({ mainwatchlist: 0, watchlist: 0, reserve: 0 })
  );
  h.properties.setProperty(
    'TAVILY_BURST_CREDITS_MAINWATCHLIST_20261201',
    '29'
  );
  const result = h.reserve(TAVILY_MAIN);
  assert.strictEqual(result.allowed, false);
  assert.strictEqual(result.dailyUsed, 29);
  assert.strictEqual(result.dailyLimit, 30);
  assert.deepStrictEqual(
    JSON.parse(h.properties.getProperty('TAVILY_MONTHLY_USAGE_202612')),
    { mainwatchlist: 0, watchlist: 0, reserve: 0 },
    'daily-cap denial may initialize an empty monthly ledger but must not reserve credits'
  );
  assert.strictEqual(
    h.properties.getProperty('TAVILY_MONTHLY_LEDGER_INITIALIZED_202612'),
    'true'
  );
  assert.strictEqual(
    h.properties.getProperty('TAVILY_BURST_CREDITS_MAINWATCHLIST_20261201'),
    '29',
    'daily-cap denial must not increase the burst counter'
  );
}

function testNewsDataRollingTwentyFourHourBudgetAndExpiry() {
  const h = createHarness(Date.UTC(2026, 11, 30, 17, 0, 0));
  const first = h.reserve(NEWSDATA);
  // Includes the one real NewsData smoke-test request seeded inside the window.
  assert.strictEqual(first.used, 2);
  assert.strictEqual(first.limit, 200);

  for (let i = 0; i < 198; i += 1) {
    h.advance(32000); // 32-second pacing stays below the 30/15-minute provider cap.
    assert.strictEqual(h.reserve(NEWSDATA).allowed, true);
  }
  const denied = h.reserve(NEWSDATA);
  assert.strictEqual(denied.allowed, false);
  assert.strictEqual(denied.used, 200);

  h.setNow(Date.UTC(2026, 11, 31, 18, 47, 0));
  const afterExpiry = h.reserve(NEWSDATA);
  assert.strictEqual(afterExpiry.allowed, true);
  assert.strictEqual(afterExpiry.used, 1);
}


function testNewsDataRollingFifteenMinuteRateLimitAndExpiry() {
  const now = Date.UTC(2026, 11, 30, 17, 0, 0);
  const h = createHarness(now);
  const timestamps = Array.from({ length: 30 }, (_, index) => now - 30000 + index * 500);
  h.properties.setProperty('NEWSDATA_CREDIT_TIMESTAMPS', JSON.stringify(timestamps));
  h.properties.setProperty('NEWSDATA_CREDIT_LEDGER_INITIALIZED', 'true');

  const blocked = h.reserve(NEWSDATA);
  assert.strictEqual(blocked.success, true);
  assert.strictEqual(blocked.allowed, false);
  assert.strictEqual(blocked.rateUsed, 30);
  assert.strictEqual(blocked.rateLimit, 30);
  assert.strictEqual(blocked.rateWindowMinutes, 15);
  assert.strictEqual(blocked.rateRemaining, 0);

  h.advance(15 * 60 * 1000 + 1);
  const allowed = h.reserve(NEWSDATA);
  assert.strictEqual(allowed.allowed, true);
  assert.strictEqual(allowed.used, 31, 'the 24-hour budget retains the older requests');
  assert.strictEqual(allowed.rateUsed, 1, 'the rolling 15-minute window expires independently');
}

function testNewsDataRateLimitDryRunDoesNotPersist() {
  const now = Date.UTC(2026, 11, 30, 17, 0, 0);
  const h = createHarness(now);
  const timestamps = Array.from({ length: 29 }, (_, index) => now - 30000 + index * 500);
  h.properties.setProperty('NEWSDATA_CREDIT_TIMESTAMPS', JSON.stringify(timestamps));
  h.properties.setProperty('NEWSDATA_CREDIT_LEDGER_INITIALIZED', 'true');
  const before = JSON.stringify(h.properties.getProperties());

  const result = h.reserve({ ...NEWSDATA, dryRun: true });
  assert.strictEqual(result.allowed, true);
  assert.strictEqual(result.dryRun, true);
  assert.strictEqual(result.rateUsed, 30);
  assert.strictEqual(JSON.stringify(h.properties.getProperties()), before);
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

function testObsoleteTavilyDailyCountersArePrunedAfterMonthlyMigration() {
  const h = createHarness(dayOfDecember(1));
  h.properties.setProperty('TAVILY_DAILY_CREDITS_MAINWATCHLIST_20261130', '12');
  h.properties.setProperty('TAVILY_DAILY_CREDITS_WATCHLIST_20261130', '20');
  h.properties.setProperty('TAVILY_DAILY_CREDITS_MAINWATCHLIST_20261201', '4');
  const result = h.reserve(TAVILY_MAIN);
  assert.strictEqual(result.success, true);
  assert.strictEqual(result.allowed, true);
  assert.strictEqual(h.properties.getProperty('TAVILY_DAILY_CREDITS_MAINWATCHLIST_20261130'), null);
  assert.strictEqual(h.properties.getProperty('TAVILY_DAILY_CREDITS_WATCHLIST_20261130'), null);
  assert.strictEqual(h.properties.getProperty('TAVILY_DAILY_CREDITS_MAINWATCHLIST_20261201'), '4');
  const monthly = JSON.parse(h.properties.getProperty('TAVILY_MONTHLY_USAGE_202612'));
  assert.strictEqual(monthly.mainwatchlist, 6);
  assert.strictEqual(monthly.watchlist, 0);
  assert.strictEqual(h.properties.getProperty('TAVILY_MONTHLY_LEDGER_INITIALIZED_202612'), 'true');

  const dryRun = createHarness(dayOfDecember(1));
  dryRun.properties.setProperty('TAVILY_DAILY_CREDITS_MAINWATCHLIST_20261130', '12');
  const beforeDryRun = JSON.stringify(dryRun.properties.getProperties());
  const dryResult = dryRun.reserve({ ...TAVILY_MAIN, dryRun: true });
  assert.strictEqual(dryResult.success, true);
  assert.strictEqual(dryResult.dryRun, true);
  assert.strictEqual(
    JSON.stringify(dryRun.properties.getProperties()),
    beforeDryRun,
    'dry-run must not prune legacy daily counters or write migrated ledgers'
  );
}

function testMissingMonthlyLedgerWithCurrentMonthBurstCountersFailsClosed() {
  const h = createHarness(dayOfDecember(1));
  h.properties.setProperty('TAVILY_BURST_CREDITS_MAINWATCHLIST_20261201', '10');
  const before = JSON.stringify(h.properties.getProperties());
  const result = h.reserve(TAVILY_MAIN);
  assert.strictEqual(result.success, false);
  assert.strictEqual(result.allowed, false);
  assert.match(result.error, /monthly ledger is missing while current-month burst counters exist/);
  assert.strictEqual(JSON.stringify(h.properties.getProperties()), before);
}

function testTavilyMissingInitializedMonthlyLedgerFailsClosed() {
  const h = createHarness(dayOfDecember(1));
  h.properties.setProperty('TAVILY_MONTHLY_LEDGER_INITIALIZED_202612', 'true');
  const before = JSON.stringify(h.properties.getProperties());
  const result = h.reserve(TAVILY_MAIN);
  assert.strictEqual(result.success, false);
  assert.strictEqual(result.allowed, false);
  assert.match(result.error, /Tavily monthly ledger is marked initialized but is missing/);
  assert.strictEqual(JSON.stringify(h.properties.getProperties()), before);
}

function testTavilyMissingInitializedDailyCounterFailsClosed() {
  const h = createHarness(dayOfDecember(1));
  h.properties.setProperty('TAVILY_MONTHLY_USAGE_202612', JSON.stringify({
    mainwatchlist: 0, watchlist: 0, reserve: 0
  }));
  h.properties.setProperty('TAVILY_BURST_CREDITS_MAINWATCHLIST_20261201_INITIALIZED', 'true');
  const before = JSON.stringify(h.properties.getProperties());
  const result = h.reserve(TAVILY_MAIN);
  assert.strictEqual(result.success, false);
  assert.strictEqual(result.allowed, false);
  assert.match(result.error, /Tavily daily burst counter is marked initialized but is missing/);
  assert.strictEqual(JSON.stringify(h.properties.getProperties()), before);
}


function testNewsDataSmokeMigrationCannotExceedHardCap() {
  const now = Date.UTC(2026, 11, 31, 12, 0, 0);
  const h = createHarness(now);
  const timestamps = Array.from({ length: 200 }, (_, index) => now - 60000 - index * 1000);
  h.properties.setProperty('NEWSDATA_CREDIT_TIMESTAMPS', JSON.stringify(timestamps));
  const result = h.reserve(NEWSDATA);
  assert.strictEqual(result.success, false);
  assert.strictEqual(result.allowed, false);
  assert.match(result.error, /exceeds its hard limit after migration/);
}

function testNewsDataMissingInitializedLedgerFailsClosed() {
  const h = createHarness(Date.UTC(2026, 11, 31, 12, 0, 0));
  h.properties.setProperty('NEWSDATA_CREDIT_LEDGER_INITIALIZED', 'true');
  const before = JSON.stringify(h.properties.getProperties());
  const result = h.reserve(NEWSDATA);
  assert.strictEqual(result.success, false);
  assert.strictEqual(result.allowed, false);
  assert.match(result.error, /marked initialized but is missing/);
  assert.strictEqual(JSON.stringify(h.properties.getProperties()), before);
}

function testDryRunReservationsNeverPersistLedgerChanges() {
  const h = createHarness(dayOfDecember(1));
  h.properties.setProperty('TAVILY_MONTHLY_USAGE_202612', JSON.stringify({
    mainwatchlist: 299, watchlist: 0, reserve: 0
  }));
  h.properties.setProperty('TAVILY_BURST_CREDITS_MAINWATCHLIST_20261201', '4');
  const beforeTavily = JSON.stringify(h.properties.getProperties());
  const tavily = h.reserve({ ...TAVILY_MAIN, dryRun: true });
  assert.strictEqual(tavily.success, true);
  assert.strictEqual(tavily.allowed, true);
  assert.strictEqual(tavily.dryRun, true);
  assert.strictEqual(tavily.used, 301);
  assert.strictEqual(JSON.stringify(h.properties.getProperties()), beforeTavily);

  const news = createHarness(Date.UTC(2026, 11, 31, 12, 0, 0));
  const beforeNews = JSON.stringify(news.properties.getProperties());
  const newsResult = news.reserve({ ...NEWSDATA, dryRun: true });
  assert.strictEqual(newsResult.success, true);
  assert.strictEqual(newsResult.allowed, true);
  assert.strictEqual(newsResult.dryRun, true);
  assert.strictEqual(newsResult.used, 2); // Includes the still-live seeded smoke-test credit.
  assert.strictEqual(JSON.stringify(news.properties.getProperties()), beforeNews);

  const denied = createHarness(dayOfDecember(1));
  denied.properties.setProperty('TAVILY_MONTHLY_USAGE_202612', JSON.stringify({
    mainwatchlist: 300, watchlist: 500, reserve: 150
  }));
  const beforeDenied = JSON.stringify(denied.properties.getProperties());
  const deniedResult = denied.reserve({ ...TAVILY_MAIN, dryRun: true });
  assert.strictEqual(deniedResult.allowed, false);
  assert.strictEqual(deniedResult.dryRun, true);
  assert.strictEqual(JSON.stringify(denied.properties.getProperties()), beforeDenied);

  const dailyDenied = createHarness(dayOfDecember(1));
  dailyDenied.properties.setProperty('TAVILY_MONTHLY_USAGE_202612', JSON.stringify({
    mainwatchlist: 0, watchlist: 0, reserve: 0
  }));
  dailyDenied.properties.setProperty('TAVILY_BURST_CREDITS_MAINWATCHLIST_20261201', '30');
  const beforeDailyDenied = JSON.stringify(dailyDenied.properties.getProperties());
  const dailyDeniedResult = dailyDenied.reserve({ ...TAVILY_MAIN, dryRun: true });
  assert.strictEqual(dailyDeniedResult.success, true);
  assert.strictEqual(dailyDeniedResult.allowed, false);
  assert.strictEqual(dailyDeniedResult.dryRun, true);
  assert.strictEqual(JSON.stringify(dailyDenied.properties.getProperties()), beforeDailyDenied);
}

function runSuite() {
  testMonthlyTavilyAllocationsAndHardCap();
  testWatchlistCanUseTheSharedReserve();
  testTavilyMonthlyLedgerRollsOverAtIstMonthBoundary();
  testTavilyDailyBurstCaps();
  testObsoleteTavilyDailyCountersArePrunedAfterMonthlyMigration();
  testLegacyTavilyCountersMigrateWithoutResettingUsage();
  testLegacyDailyBurstCountersCarryForwardWithoutReset();
  testTavilyCorruptLedgerAndLockFailuresFailClosed();
  testAdvancedSearchReservesTwoCreditsAcrossBaseAndReserve();
  testAdvancedSearchIsDeniedWithoutPartialReservation();
  testAdvancedSearchDoesNotExceedDailyCreditCap();
  testNewsDataRollingTwentyFourHourBudgetAndExpiry();
  testNewsDataRollingFifteenMinuteRateLimitAndExpiry();
  testNewsDataSmokeMigrationCannotExceedHardCap();
  testNewsDataRateLimitDryRunDoesNotPersist();
  testNewsDataMalformedLedgerFailsClosed();
  testNewsDataMissingInitializedLedgerFailsClosed();
  testMissingMonthlyLedgerWithCurrentMonthBurstCountersFailsClosed();
  testTavilyMissingInitializedMonthlyLedgerFailsClosed();
  testTavilyMissingInitializedDailyCounterFailsClosed();
  testDryRunReservationsNeverPersistLedgerChanges();
}

for (const path of ['apps_script/production/Code.gs', 'apps_script/staging/Code.gs']) {
  sourcePath = path;
  source = fs.readFileSync(sourcePath, 'utf8');
  runSuite();
}
process.stdout.write('Apps Script quota harness: 21 scenarios passed for production and staging\n');