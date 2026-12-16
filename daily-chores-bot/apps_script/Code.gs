/**
 * Optional 2-Way Google Sheets Sync Webhook for Daily Chores Telegram Bot.
 *
 * Setup:
 * 1. Open your Google Sheet -> Extensions -> Apps Script.
 * 2. Paste this code and replace SECRET_TOKEN with your own secret string.
 * 3. Deploy -> New deployment -> Web app:
 *      - Execute as: Me
 *      - Who has access: Anyone
 * 4. Copy the Web App URL into GOOGLE_APPS_SCRIPT_URL in .env
 *    and put the same secret in GOOGLE_APPS_SCRIPT_SECRET.
 */

const SECRET_TOKEN = "change-me-to-a-secret-token";
const SHEET_NAME = "Daily Chores";

function doPost(e) {
  try {
    const body = JSON.parse(e.postData.contents || "{}");
    if (SECRET_TOKEN && body.secret !== SECRET_TOKEN) {
      return jsonResponse({ ok: false, error: "unauthorized" });
    }

    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const sheet = ss.getSheetByName(SHEET_NAME) || ss.getSheets()[0];
    const rowNumber = Number(body.row_number);
    const title = String(body.title || "").trim();
    const done = Boolean(body.done);

    const lastRow = sheet.getLastRow();
    const headers = sheet.getRange(1, 1, 1, sheet.getLastColumn()).getValues()[0];
    const taskCol = findCol(headers, ["task / activity", "task", "activity"], 2);
    const doneCol = findCol(headers, ["done", "status", "completed"], 4);

    if (rowNumber >= 2 && rowNumber <= lastRow) {
      const cellTitle = String(sheet.getRange(rowNumber, taskCol).getValue() || "").trim();
      if (!title || cellTitle === title) {
        sheet.getRange(rowNumber, doneCol).setValue(done);
        return jsonResponse({ ok: true, row: rowNumber, done: done });
      }
    }

    // Fallback: search matching title + day_dot
    const dayCol = findCol(headers, ["day", "date"], 1);
    const dayDot = String(body.day_dot || "").trim();
    const values = sheet.getRange(2, 1, Math.max(0, lastRow - 1), sheet.getLastColumn()).getValues();
    for (let i = 0; i < values.length; i++) {
      const rDay = String(values[i][dayCol - 1] || "").trim();
      const rTitle = String(values[i][taskCol - 1] || "").trim();
      if (rTitle === title && (!dayDot || rDay === dayDot)) {
        const targetRow = i + 2;
        sheet.getRange(targetRow, doneCol).setValue(done);
        return jsonResponse({ ok: true, row: targetRow, done: done });
      }
    }

    return jsonResponse({ ok: false, error: "row_not_found" });
  } catch (err) {
    return jsonResponse({ ok: false, error: String(err) });
  }
}

function findCol(headers, candidates, fallbackOneBased) {
  for (let i = 0; i < headers.length; i++) {
    const h = String(headers[i] || "").trim().toLowerCase();
    for (const c of candidates) {
      if (h === c || h.indexOf(c) !== -1) {
        return i + 1;
      }
    }
  }
  return fallbackOneBased;
}

function jsonResponse(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}
