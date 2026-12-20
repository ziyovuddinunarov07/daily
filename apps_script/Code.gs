/**
 * Daily Tasks Bot - Google Sheet write-back (ticks + new tasks).
 *
 * ONE-TIME SETUP (about 2 minutes):
 *  1. Open the Google Sheet -> Extensions -> Apps Script.
 *  2. Delete everything in Code.gs, paste this whole file, press Save.
 *  3. Deploy -> New deployment -> gear icon -> "Web app"
 *       Execute as: Me      Who has access: Anyone
 *     Deploy -> Authorize access (Advanced -> Go to project -> Allow).
 *  4. Copy the "Web app" URL (https://script.google.com/macros/s/.../exec)
 *     into .env:  APPS_SCRIPT_URL=<that url>   and restart the bot.
 *
 * If you change this code later: Deploy -> Manage deployments -> pencil ->
 * Version: "New version" -> Deploy (the URL stays the same).
 *
 * Sheet layout: A = date (21.12), B = task, C = checkbox.
 */

const SECRET = "II1fw6pewPMxmQlCSA9-QOPddqQgS_uF"; // must equal APPS_SCRIPT_SECRET in .env
const SHEET_GID = 1001; // the tab id (#gid=... in the sheet URL)
const COL_DATE = 1;
const COL_TASK = 2;
const COL_DONE = 3;

function doGet() {
  return json_({ ok: true, sheet: getSheet_().getName() });
}

function doPost(e) {
  const lock = LockService.getScriptLock();
  try {
    const body = JSON.parse((e && e.postData && e.postData.contents) || "{}");
    if (SECRET && body.secret !== SECRET) return json_({ ok: false, error: "wrong secret" });
    lock.waitLock(20000);
    const sheet = getSheet_();
    let res;
    if (body.action === "set") res = setDone_(sheet, body);
    else if (body.action === "add") res = addTasks_(sheet, body);
    else if (body.action === "ping") res = { ok: true, sheet: sheet.getName() };
    else res = { ok: false, error: "unknown action" };
    SpreadsheetApp.flush();
    return json_(res);
  } catch (err) {
    return json_({ ok: false, error: String((err && err.message) || err) });
  } finally {
    try { lock.releaseLock(); } catch (_) {}
  }
}

// ---------------------------------------------------------------- actions

function setDone_(sheet, b) {
  const rows = readRows_(sheet);
  const want = norm_(b.title);
  const day = isoDate_(b.date);
  let target = 0;
  const atRow = rows[Number(b.row) - 2];
  if (atRow && norm_(atRow.title) === want) target = atRow.row;
  if (!target) {
    for (let i = rows.length - 1; i >= 0; i--) {
      if (sameDay_(rows[i].day, day) && norm_(rows[i].title) === want) { target = rows[i].row; break; }
    }
  }
  if (!target) return { ok: false, error: "task not found in the sheet" };
  setCheckbox_(sheet, target, Boolean(b.done));
  return { ok: true, row: target };
}

function addTasks_(sheet, b) {
  const day = isoDate_(b.date);
  const titles = (b.titles || []).map(function (t) { return String(t).trim(); }).filter(String);
  const created = [];
  for (let i = 0; i < titles.length; i++) created.push(addOne_(sheet, day, titles[i]));
  return { ok: true, rows: created };
}

function addOne_(sheet, day, title) {
  const rows = readRows_(sheet);

  // 1) The day's block already exists (latest one): fill an empty row, else insert below it.
  let start = -1, end = -1;
  for (let i = rows.length - 1; i >= 0; i--) {
    if (sameDay_(rows[i].day, day)) { if (end < 0) end = i; start = i; }
    else if (end >= 0) break;
  }
  if (end >= 0) {
    for (let i = start; i <= end; i++) {
      if (!rows[i].title) { writeTask_(sheet, rows[i].row, title); return rows[i].row; }
    }
    const after = rows[end].row;
    sheet.insertRowAfter(after);
    const newRow = after + 1;
    const src = sheet.getRange(rows[start].row, COL_DATE);
    const dst = sheet.getRange(newRow, COL_DATE);
    dst.setNumberFormat(src.getNumberFormat());
    dst.setValue(src.getValue());
    writeTask_(sheet, newRow, title);
    return newRow;
  }

  // 2) New day: insert in date order, or after the last used row.
  let before = 0, lastUsed = 1;
  for (let i = 0; i < rows.length; i++) {
    if (rows[i].day || rows[i].title) lastUsed = rows[i].row;
    if (!before && rows[i].day && rows[i].day.getTime() > day.getTime()) before = rows[i].row;
  }
  let newRow;
  if (before) {
    sheet.insertRowBefore(before);
    newRow = before;
    if (newRow === 2) {
      sheet.getRange(3, 1, 1, COL_DONE)
        .copyTo(sheet.getRange(2, 1, 1, COL_DONE), SpreadsheetApp.CopyPasteType.PASTE_FORMAT, false);
    }
  } else {
    newRow = lastUsed + 1;
    if (newRow > sheet.getMaxRows()) sheet.insertRowAfter(sheet.getMaxRows());
  }
  const dateCell = sheet.getRange(newRow, COL_DATE);
  dateCell.setNumberFormat("@");
  dateCell.setValue(day.getDate() + "." + pad2_(day.getMonth() + 1));
  writeTask_(sheet, newRow, title);
  return newRow;
}

// ---------------------------------------------------------------- helpers

function getSheet_() {
  const sheets = SpreadsheetApp.getActiveSpreadsheet().getSheets();
  for (let i = 0; i < sheets.length; i++) {
    if (sheets[i].getSheetId() === SHEET_GID) return sheets[i];
  }
  return sheets[0];
}

function readRows_(sheet) {
  const last = sheet.getLastRow();
  if (last < 2) return [];
  const n = last - 1;
  const range = sheet.getRange(2, 1, n, COL_DONE);
  const raw = range.getValues();
  const disp = range.getDisplayValues();
  const mergedTail = {}; // rows inside a merged date cell (below its top row)
  sheet.getRange(2, COL_DATE, n, 1).getMergedRanges().forEach(function (r) {
    for (let row = r.getRow() + 1; row <= r.getLastRow(); row++) mergedTail[row] = true;
  });
  const today = new Date();
  const rows = [];
  let current = null;
  for (let i = 0; i < n; i++) {
    const rowNum = i + 2;
    const dateText = String(disp[i][COL_DATE - 1]).trim();
    const title = String(disp[i][COL_TASK - 1]).trim();
    let day = null;
    if (dateText) {
      current = parseDay_(raw[i][COL_DATE - 1], dateText, today);
      day = current;
    } else if (mergedTail[rowNum] || title) {
      day = current;
    }
    rows.push({ row: rowNum, day: day, title: title });
  }
  return rows;
}

function parseDay_(raw, text, ref) {
  if (raw instanceof Date && !isNaN(raw.getTime())) {
    return new Date(raw.getFullYear(), raw.getMonth(), raw.getDate());
  }
  let m = text.match(/^(\d{4})-(\d{1,2})-(\d{1,2})/);
  if (m) return validDate_(+m[1], +m[2], +m[3]);
  m = text.match(/^(\d{1,2})[.\/-](\d{1,2})(?:[.\/-](\d{2,4}))?\.?$/);
  if (!m) return null;
  const d = +m[1];
  if (m[3]) {
    let y = +m[3];
    if (y < 100) y += 2000;
    return validDate_(y, +m[2], d);
  }
  // a number cell typed "5.10" shows as "5.1" -> consider October too (nearest wins)
  const months = m[2] === "1" ? [1, 10] : [+m[2]];
  const ry = ref.getFullYear();
  let best = null, bestDist = Infinity;
  months.forEach(function (mo) {
    [ry - 1, ry, ry + 1].forEach(function (y) {
      const c = validDate_(y, mo, d);
      if (c && Math.abs(c - ref) < bestDist) { best = c; bestDist = Math.abs(c - ref); }
    });
  });
  return best;
}

function validDate_(y, mo, d) {
  const c = new Date(y, mo - 1, d);
  return c.getFullYear() === y && c.getMonth() === mo - 1 && c.getDate() === d ? c : null;
}

function isoDate_(iso) {
  const m = String(iso || "").match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) throw new Error("bad date: " + iso);
  return new Date(+m[1], +m[2] - 1, +m[3]);
}

function sameDay_(a, b) {
  return Boolean(a && b) && a.getFullYear() === b.getFullYear() &&
    a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
}

function writeTask_(sheet, row, title) {
  const cell = sheet.getRange(row, COL_TASK);
  if (/^[=+\-@]/.test(title)) cell.setNumberFormat("@");
  cell.setValue(title);
  setCheckbox_(sheet, row, false);
}

function setCheckbox_(sheet, row, value) {
  const cell = sheet.getRange(row, COL_DONE);
  const rule = cell.getDataValidation();
  if (!rule || rule.getCriteriaType() !== SpreadsheetApp.DataValidationCriteria.CHECKBOX) {
    cell.insertCheckboxes();
  }
  cell.setValue(value);
}

function norm_(s) {
  return String(s == null ? "" : s).replace(/\s+/g, " ").trim().toLowerCase();
}

function pad2_(n) {
  return n < 10 ? "0" + n : String(n);
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
