'use strict';
const assert = require('assert');
const fs = require('fs');
const staging = fs.readFileSync('apps_script/staging/Code.gs', 'utf8');
const quotaPatch = fs.readFileSync('apps_script/NewsBatchUsagePatch.gs', 'utf8');
const productionPatch = fs.readFileSync('apps_script/production/VolumeAndStandaloneReadFix.patch.gs', 'utf8');

function between(source, name, nextName) {
  const start = source.indexOf('function ' + name + '(');
  assert(start >= 0, 'Missing function: ' + name);
  if (!nextName) return source.slice(start).trim();
  const end = source.indexOf('\nfunction ' + nextName + '(', start + 1);
  assert(end > start, 'Missing following function: ' + nextName);
  return source.slice(start, end).trim();
}

const comparisons = [
  [quotaPatch, 'safeSheetText', 'reserveProviderCredit', staging, 'safeSheetText', 'collectVolumeHistory'],
  [quotaPatch, 'reserveProviderCredit', 'saveNewsArticlesBatch', staging, 'reserveProviderCredit', 'saveNewsArticlesBatch'],
  [quotaPatch, 'saveNewsArticlesBatch', null, staging, 'saveNewsArticlesBatch', 'stagingTestArticlePrefix'],
  [productionPatch, 'safeSheetText', 'normalizeDate', staging, 'safeSheetText', 'collectVolumeHistory'],
  [productionPatch, 'normalizeDate', 'collectVolumeHistory', staging, 'normalizeDate', 'analyseVolumeSpikes'],
  [productionPatch, 'collectVolumeHistory', 'getLatestDailyBatchProgress', staging, 'collectVolumeHistory', 'normalizeDate'],
  [productionPatch, 'getLatestDailyBatchProgress', 'saveNewsArticle', staging, 'getLatestDailyBatchProgress', 'saveNewsArticle'],
  [productionPatch, 'saveNewsArticle', 'updateNewsSentiment', staging, 'saveNewsArticle', 'alertLogDateKey'],
  [productionPatch, 'updateNewsSentiment', 'saveDailyBatchProgress', staging, 'updateNewsSentiment', 'getDailyBatchProgress'],
  [productionPatch, 'saveDailyBatchProgress', null, staging, 'saveDailyBatchProgress', 'reserveProviderCredit']
];
for (const [left, leftName, leftNext, right, rightName, rightNext] of comparisons) {
  assert.strictEqual(between(left, leftName, leftNext), between(right, rightName, rightNext),
    leftName + ' must remain identical to its reviewed staging implementation');
}
assert(!quotaPatch.includes('staging_test_inspect'));
assert(!quotaPatch.includes('staging_test_cleanup'));
assert(!productionPatch.includes('SPREADSHEET_ID:'));
assert(!productionPatch.includes('10VWCAPNXGf-K0RlV13szBKw6k3FTJLS6qBNgm9V4qiY'));
assert(!/SPREADSHEET_ID:\\s*["'][^"']+["']/.test(productionPatch));
assert(productionPatch.includes('safeSheetText(stock)'));
assert(productionPatch.includes('SPREADSHEET_TIMEZONE: "Asia/Kolkata"'));
assert(productionPatch.includes('RETRY_BATCH_SIZE: 5'));
assert(productionPatch.includes('MAX_VOLUME_RETRY_ATTEMPTS: 3'));
process.stdout.write('Production patch parity harness: 10 function comparisons and 9 safety checks passed\n');
