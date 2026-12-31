'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const production = fs.readFileSync('apps_script/production/Code.gs', 'utf8');
const staging = fs.readFileSync('apps_script/staging/Code.gs', 'utf8');

function extractFunction(source, name) {
  const start = source.indexOf('function ' + name + '(');
  assert(start >= 0, 'Missing function: ' + name);
  const open = source.indexOf('{', start);
  assert(open >= 0, 'Missing function body: ' + name);
  let depth = 0, state = 'code', quote = '', escaped = false;
  for (let i = open; i < source.length; i += 1) {
    const ch = source[i], next = source[i + 1];
    if (state === 'line') { if (ch === '\n') state = 'code'; continue; }
    if (state === 'block') { if (ch === '*' && next === '/') { state = 'code'; i += 1; } continue; }
    if (state === 'string') {
      if (escaped) { escaped = false; continue; }
      if (ch === '\\') { escaped = true; continue; }
      if (ch === quote) state = 'code';
      continue;
    }
    if (ch === '/' && next === '/') { state = 'line'; i += 1; continue; }
    if (ch === '/' && next === '*') { state = 'block'; i += 1; continue; }
    if (ch === "'" || ch === '"' || ch === '`') { state = 'string'; quote = ch; continue; }
    if (ch === '{') depth += 1;
    if (ch === '}' && --depth === 0) return source.slice(start, i + 1).trim();
  }
  throw new Error('Unbalanced function body: ' + name);
}

const sharedFunctions = [
  'safeSheetText', 'collectVolumeHistory', 'normalizeDate', 'alertLogDateKey',
  'getLatestDailyBatchProgress', 'saveNewsArticle', 'updateNewsSentiment',
  'saveDailyBatchProgress', 'reserveProviderCredit', 'saveNewsArticlesBatch',
  'weeklyDeclineStateKey', 'claimWeeklyDecline', 'completeWeeklyDecline'
];
for (const name of sharedFunctions) {
  assert.equal(extractFunction(production, name), extractFunction(staging, name),
    name + ' must match between production and staging');
}
const productionId = production.match(/SPREADSHEET_ID:\s*"([^"]+)"/)?.[1];
const stagingId = staging.match(/SPREADSHEET_ID:\s*"([^"]+)"/)?.[1];
assert.equal(productionId, '1O6hiefoF3IlStKFJrC7RD827GsOC5asWbEht6Sw_SC8');
assert.equal(stagingId, '10VWCAPNXGf-K0RlV13szBKw6k3FTJLS6qBNgm9V4qiY');
assert.notEqual(productionId, stagingId);
for (const source of [production, staging]) {
  assert(source.includes('TAVILY_MONTHLY_LEDGER_INITIALIZED_'));
  assert(source.includes('NEWSDATA_CREDIT_LEDGER_INITIALIZED'));
  assert(source.includes('const RATE_LIMIT = 30;'));
  assert(source.includes('const RATE_WINDOW_MS = 15 * 60 * 1000;'));
  assert(source.includes('VOLUME_RETRY_TICKERS'));
  assert(source.includes('MAX_VOLUME_RETRY_ATTEMPTS: 3'));
  assert(source.includes('safeSheetText(articleUrl)'));
}
assert(production.includes('safeSheetText(stock)'));
assert(staging.includes('safeSheetText(stock)'));
assert(!production.includes('function stagingTestArticlePrefix('));
assert(!production.includes('function inspectStagingTestArticle('));
assert(!production.includes('function cleanupStagingTestArticles('));
assert(staging.includes('function stagingTestArticlePrefix('));
assert(staging.includes('function inspectStagingTestArticle('));
assert(staging.includes('function cleanupStagingTestArticles('));
process.stdout.write('Production/staging Apps Script parity: 13 shared functions and isolation/quota checks passed\n');
