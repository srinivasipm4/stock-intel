'use strict';
const assert = require('assert');
const fs = require('fs');
const staging = fs.readFileSync('apps_script/staging/Code.gs', 'utf8');
const patch = fs.readFileSync('apps_script/production/VolumeAndStandaloneReadFix.patch.gs', 'utf8');
const quotaPatch = fs.readFileSync('apps_script/NewsBatchUsagePatch.gs', 'utf8');

function extract(source, name) {
  const start = source.indexOf('function ' + name + '(');
  assert(start >= 0, 'Missing function: ' + name);
  const brace = source.indexOf('{', start);
  let depth = 0;
  let quote = null;
  let escaped = false;
  let lineComment = false;
  let blockComment = false;
  for (let i = brace; i < source.length; i += 1) {
    const ch = source[i], next = source[i + 1];
    if (lineComment) { if (ch === '\n') lineComment = false; continue; }
    if (blockComment) { if (ch === '*' && next === '/') { blockComment = false; i += 1; } continue; }
    if (quote) {
      if (escaped) { escaped = false; continue; }
      if (ch === '\\') { escaped = true; continue; }
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '/' && next === '/') { lineComment = true; i += 1; continue; }
    if (ch === '/' && next === '*') { blockComment = true; i += 1; continue; }
    if (ch === "'" || ch === '"' || ch === '`') { quote = ch; continue; }
    if (ch === '{') depth += 1;
    if (ch === '}') {
      depth -= 1;
      if (depth === 0) return source.slice(start, i + 1);
    }
  }
  throw new Error('Unclosed function: ' + name);
}

for (const name of ['normalizeDate', 'collectVolumeHistory', 'getLatestDailyBatchProgress']) {
  assert.strictEqual(extract(patch, name), extract(staging, name),
    name + ' must remain identical to the reviewed staging implementation');
}
for (const name of ['reserveProviderCredit', 'saveNewsArticlesBatch']) {
  assert.strictEqual(extract(quotaPatch, name), extract(staging, name),
    name + ' must remain identical to the reviewed staging implementation');
}
assert(!quotaPatch.includes('staging_test_inspect'));
assert(!quotaPatch.includes('staging_test_cleanup'));
assert(patch.includes('SPREADSHEET_TIMEZONE: "Asia/Kolkata"'));
assert(patch.includes('RETRY_BATCH_SIZE: 5'));
assert(patch.includes('MAX_VOLUME_RETRY_ATTEMPTS: 3'));
assert(!patch.includes('10VWCAPNXGf-K0RlV13szBKw6k3FTJLS6qBNgm9V4qiY'),
  'Production patch must not contain the staging spreadsheet ID');
assert(!/SPREADSHEET_ID:\s*["'][^"']+["']/.test(patch),
  'Production patch must retain the private spreadsheet ID supplied by the user rather than hardcoding one');
process.stdout.write('Production patch parity harness: 5 functions and 5 safety checks passed\n');
