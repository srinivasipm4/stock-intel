"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const source = fs.readFileSync("apps_script/production/Code.gs", "utf8");
const fixedNow = Date.parse("2026-12-31T18:40:00Z"); // 2027-01-01 00:10 IST
class FixedDate extends Date {
  constructor(...args) { super(...(args.length ? args : [fixedNow])); }
  static now() { return fixedNow; }
}
const properties = new Map([
  ["TAVILY_MONTHLY_USAGE_202612", JSON.stringify({mainwatchlist:300,watchlist:500,reserve:150})],
  ["TAVILY_DAILY_CREDITS_MAINWATCHLIST_20261231", "30"]
]);
const lock = {tryLock:()=>true,waitLock:()=>true,hasLock:()=>true,releaseLock:()=>{}};
const logs=[];
const context = {
  Date: FixedDate,
  Logger: {log:(...x)=>logs.push(x.join(" "))},
  LockService:{getScriptLock:()=>lock},
  PropertiesService:{getScriptProperties:()=>({
    getProperty:k=>properties.has(k)?properties.get(k):null,
    setProperty:(k,v)=>properties.set(k,String(v)),
    deleteProperty:k=>properties.delete(k),
    getProperties:()=>Object.fromEntries(properties)
  })},
  Utilities:{
    formatDate:(d,tz,pattern)=>{
      const shifted=new Date(d.getTime()+330*60000);
      const y=shifted.getUTCFullYear(), m=String(shifted.getUTCMonth()+1).padStart(2,"0"), day=String(shifted.getUTCDate()).padStart(2,"0");
      return pattern==="yyyyMM"?String(y)+m:pattern==="yyyyMMdd"?String(y)+m+day:String(y)+"-"+m+"-"+day;
    },
    sleep:()=>{},
    getUuid:()=> "weekly-claim-test-token"
  },
  ContentService:{createTextOutput:s=>({getContent:()=>s,setMimeType:()=>({getContent:()=>s})}),MimeType:{JSON:"application/json"}},
  ScriptApp:{getProjectTriggers:()=>[],deleteTrigger:()=>{},newTrigger:()=>({timeBased:()=>({after:()=>({create:()=>{}})})})},
  SpreadsheetApp:{flush:()=>{},openById:()=>mockSpreadsheet}
};

// Date normalisation across the UTC/IST midnight boundary.
vm.createContext(context);
vm.runInContext(source,context,{filename:"Code.gs"});
const normalized=context.normalizeDate(new FixedDate("2026-12-31T18:30:00Z"));
assert.equal(normalized,"2027-01-01","Date object must retain India calendar date");

// Monthly quota must start a fresh India-calendar-month ledger and ignore December counters.
const quotaRaw=context.reserveProviderCredit({provider:"TAVILY",purpose:"MAINWATCHLIST_DAILY",credits:2,dryRun:true});
const quota=JSON.parse(quotaRaw.getContent());
assert.equal(quota.success,true,JSON.stringify(quota));
assert.equal(quota.allowed,true,JSON.stringify(quota));
assert.equal(quota.used,2,"January ledger must not inherit December monthly usage");
assert.equal(quota.mainwatchlistUsed,2);
assert.equal(properties.has("TAVILY_MONTHLY_USAGE_202701"),false,"dry-run must not persist ledger");
assert.equal(properties.has("TAVILY_DAILY_CREDITS_MAINWATCHLIST_20270101"),false,"dry-run must not persist daily usage");

// Weekly -20% crossing state is atomic, repeat-safe, recoverable and re-armable.
const claim1=JSON.parse(context.claimWeeklyDecline({stock:"NSE:WEEKLY",weeklyChange:-21}).getContent());
assert.equal(claim1.claimed,true,"first weekly -20% crossing should be claimed");
const claim2=JSON.parse(context.claimWeeklyDecline({stock:"NSE:WEEKLY",weeklyChange:-23}).getContent());
assert.equal(claim2.claimed,false,"ongoing decline must not create a duplicate claim");
assert.equal(claim2.reason,"claim_in_progress");
const complete1=JSON.parse(context.completeWeeklyDecline({
  stock:"NSE:WEEKLY",token:claim1.token,delivered:true
}).getContent());
assert.equal(complete1.success,true);
const claim3=JSON.parse(context.claimWeeklyDecline({stock:"NSE:WEEKLY",weeklyChange:-25}).getContent());
assert.equal(claim3.claimed,false,"sent crossing must not repeat while still below -20%");
const recovery=JSON.parse(context.claimWeeklyDecline({stock:"NSE:WEEKLY",weeklyChange:-12}).getContent());
assert.equal(recovery.claimed,false);
assert.equal(recovery.reason,"recovered");
const claim4=JSON.parse(context.claimWeeklyDecline({stock:"NSE:WEEKLY",weeklyChange:-22}).getContent());
assert.equal(claim4.claimed,true,"recovery followed by a fresh decline should re-arm alert");
const released=JSON.parse(context.completeWeeklyDecline({
  stock:"NSE:WEEKLY",token:claim4.token,delivered:false
}).getContent());
assert.equal(released.success,true);
const claim5=JSON.parse(context.claimWeeklyDecline({stock:"NSE:WEEKLY",weeklyChange:-24}).getContent());
assert.equal(claim5.claimed,true,"failed Telegram delivery should release the claim for retry");
const wrongToken=JSON.parse(context.completeWeeklyDecline({
  stock:"NSE:WEEKLY",token:"wrong-token",delivered:true
}).getContent());
assert.equal(wrongToken.success,false,"a stale or foreign claim token must not complete state");

// Volume failure is retained and a later successful cycle clears it and stores history.
let mode="fail";
let historyRows=[];
let currentFormula="";
const watchlist={
  getLastRow:()=>2,
  getRange:()=>({getDisplayValues:()=>[["NSE:TESTVOL"]]})
};
const history={
  getLastRow:()=>historyRows.length+1,
  getRange:(row,col,numRows,numCols)=>({
    getValues:()=>historyRows.map(r=>r.slice(0,numCols)),
    setValues:rows=>{historyRows.push(...rows)},
    setNumberFormat:()=>{}
  })
};
const temp={
  clear:()=>{currentFormula=""},
  getRange:()=>({setFormula:f=>{currentFormula=f}}),
  getDataRange:()=>({getValues:()=>mode==="fail"?[["Date","Volume"]]:[["Date","Volume"],[new FixedDate("2026-12-31T18:30:00Z"),12345]]})
};
const mockSpreadsheet={getSheetByName:name=>name==="MainWatchlist"?watchlist:name==="Volume_History"?history:name==="_VolumeFetch"?temp:null,insertSheet:()=>temp};
context.SpreadsheetApp.openById=()=>mockSpreadsheet;
context.collectVolumeHistory();
assert.deepEqual(JSON.parse(properties.get("VOLUME_RETRY_TICKERS")),[{ticker:"NSE:TESTVOL",attempts:1}],"failed ticker should be retained in the bounded retry queue");
assert.equal(properties.get("VOLUME_CURSOR"),"1","failed first pass should enter retry-only mode");
mode="success";
context.collectVolumeHistory();
assert.equal(properties.has("VOLUME_RETRY_TICKERS"),false,"recovered ticker should be removed from retry queue");
assert.equal(properties.has("VOLUME_CURSOR"),false,"completed retry should clear the cursor");
assert.equal(historyRows.length,1,"successful retry should append volume history");
assert.equal(historyRows[0][0],"2027-01-01");
assert.equal(historyRows[0][1],"NSE:TESTVOL");
assert.equal(historyRows[0][2],12345);

console.log("PASS: Apps Script date normalisation, weekly -20% claim/recovery/re-crossing, volume failure/recovery, and India-month quota rollover");
