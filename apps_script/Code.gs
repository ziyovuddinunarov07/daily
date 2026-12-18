/**
 * 2-Way Google Sheets Sync Webhook for Daily Chores Telegram Bot.
 *
 * Supports:
 * - Ticking / unticking task checkboxes from Telegram (single & batch)
 * - Adding new chores from Telegram directly into the matching date rows
 *   with real tickable Google Sheets checkboxes
 *
 * Quick 1-Minute Setup:
 * 1. Open your Google Sheet -> Extensions -> Apps Script.
 * 2. Replace all code in Code.gs with this file and press Save (Ctrl+S).
 * 3. Click Deploy -> New deployment -> Select type: Web app:
 *      - Execute as: Me
 *      - Who has access: Anyone
 * 4. Click Deploy, authorize access, and copy the Web App URL
 *    (https://script.google.com/macros/s/.../exec).
 * 5. Paste that Web App URL directly into your Telegram bot chat
 *    (or set GOOGLE_APPS_SCRIPT_URL in .env / Render).
 */

const SECRET_TOKEN = "";
const DEFAULT_SHEET_ID = "1pQ2OwlNzLcW_gwh1IdKOMnhymt7m1xwp4vISUKY5m3A";
const DEFAULT_SHEET_GID = 1001;
const DEFAULT_SHEET_NAME = "Daily Chores";

function doGet() {
  try {
    const target = resolveSpreadsheetAndSheet({});
    return jsonResponse({
      ok: true,
      status: "connected",
      spreadsheet: target.ss.getName(),
      sheet: target.sheet.getName(),
    });
  } catch (err) {
    return jsonResponse({ ok: false, error: String(err) });
  }
}

function doPost(e) {
  try {
    const body = JSON.parse((e && e.postData && e.postData.contents) || "{}");
    if (SECRET_TOKEN && String(body.secret || "") !== SECRET_TOKEN) {
      return jsonResponse({ ok: false, error: "unauthorized" });
    }

    const target = resolveSpreadsheetAndSheet(body);
    const sheet = target.sheet;
    const action = String(body.action || "toggle").trim().toLowerCase();

    if (action === "ping") {
      return jsonResponse({
        ok: true,
        status: "connected",
        spreadsheet: target.ss.getName(),
        sheet: sheet.getName(),
      });
    }

    const cols = detectColumns(sheet);

    if (action === "toggle") {
      return handleToggle(sheet, cols, body);
    }
    if (action === "set_all") {
      return handleSetAll(sheet, cols, body);
    }
    if (action === "add_task" || action === "add_tasks") {
      return handleAddTasks(sheet, cols, body);
    }

    return jsonResponse({ ok: false, error: "unknown_action:" + action });
  } catch (err) {
    return jsonResponse({ ok: false, error: String(err) });
  }
}

function resolveSpreadsheetAndSheet(body) {
  let ss = null;
  const requestedId = String(body.sheet_id || "").trim();
  if (requestedId) {
    ss = SpreadsheetApp.openById(requestedId);
  }
  if (!ss) {
    ss = SpreadsheetApp.getActiveSpreadsheet();
  }
  if (!ss && DEFAULT_SHEET_ID) {
    ss = SpreadsheetApp.openById(DEFAULT_SHEET_ID);
  }
  if (!ss) {
    throw new Error("Could not resolve target Google Spreadsheet.");
  }

  let sheet = null;
  const requestedGid = body.sheet_gid !== undefined && body.sheet_gid !== null
    ? String(body.sheet_gid).trim()
    : "";

  if (requestedGid !== "") {
    const gidNum = Number(requestedGid);
    const allSheets = ss.getSheets();
    for (let i = 0; i < allSheets.length; i++) {
      if (allSheets[i].getSheetId() === gidNum) {
        sheet = allSheets[i];
        break;
      }
    }
  }
  if (!sheet && DEFAULT_SHEET_GID !== null) {
    const allSheets = ss.getSheets();
    for (let i = 0; i < allSheets.length; i++) {
      if (allSheets[i].getSheetId() === Number(DEFAULT_SHEET_GID)) {
        sheet = allSheets[i];
        break;
      }
    }
  }
  if (!sheet) {
    sheet = ss.getSheetByName(DEFAULT_SHEET_NAME) || ss.getSheets()[0];
  }
  return { ss: ss, sheet: sheet };
}

function detectColumns(sheet) {
  const lastCol = Math.max(3, sheet.getLastColumn());
  const headers = sheet.getRange(1, 1, 1, lastCol).getDisplayValues()[0];
  const dayCol = findCol(headers, ["day", "date"], 1);
  const taskCol = findCol(headers, ["task / activity", "task", "activity", "chore", "todo"], 2);
  const explicitDoneCol = findCol(headers, ["done", "status", "completed", "check"], 0);
  const explicitCatCol = findCol(headers, ["category", "tag", "group", "type"], 0);
  const doneCol = explicitDoneCol || (explicitCatCol === 3 ? 4 : 3);
  const catCol = explicitCatCol && explicitCatCol !== doneCol ? explicitCatCol : 0;
  return {
    dayCol: dayCol,
    taskCol: taskCol,
    catCol: catCol,
    doneCol: doneCol,
    totalCols: Math.max(lastCol, doneCol, catCol),
  };
}

function setCheckboxDone(sheet, rowNumber, doneCol, doneValue) {
  const cell = sheet.getRange(rowNumber, doneCol);
  const currentVal = cell.getValue();
  const rule = cell.getDataValidation();
  const isCheckbox =
    typeof currentVal === "boolean" ||
    (rule !== null &&
      rule.getCriteriaType() === SpreadsheetApp.DataValidationCriteria.CHECKBOX);
  if (!isCheckbox) {
    cell.insertCheckboxes();
  }
  cell.setValue(Boolean(doneValue));
}

function handleToggle(sheet, cols, body) {
  const rowNumber = Number(body.row_number || 0);
  const title = normalizeTitle(body.title);
  const done = Boolean(body.done);
  const targetDm = extractTargetDayMonth(body);
  const lastRow = sheet.getLastRow();

  if (rowNumber >= 2 && rowNumber <= lastRow) {
    const cellTitle = normalizeTitle(
      sheet.getRange(rowNumber, cols.taskCol).getDisplayValue()
    );
    if (!title || cellTitle === title) {
      setCheckboxDone(sheet, rowNumber, cols.doneCol, done);
      SpreadsheetApp.flush();
      return jsonResponse({ ok: true, row: rowNumber, done: done });
    }
  }

  if (lastRow >= 2 && title) {
    const displayRows = sheet
      .getRange(2, 1, lastRow - 1, cols.totalCols)
      .getDisplayValues();
    const rawRows = sheet
      .getRange(2, 1, lastRow - 1, cols.totalCols)
      .getValues();

    let currentDm = null;
    let titleOnlyMatchRow = 0;

    for (let i = 0; i < displayRows.length; i++) {
      const parsedDm = parseRowDayMonth(
        displayRows[i][cols.dayCol - 1],
        rawRows[i][cols.dayCol - 1]
      );
      if (parsedDm !== null) {
        currentDm = parsedDm;
      } else if (String(displayRows[i][cols.dayCol - 1] || "").trim() !== "") {
        currentDm = null;
      }

      const rTitle = normalizeTitle(displayRows[i][cols.taskCol - 1]);
      if (rTitle && rTitle === title) {
        if (!targetDm || currentDm === targetDm) {
          const targetRow = i + 2;
          setCheckboxDone(sheet, targetRow, cols.doneCol, done);
          SpreadsheetApp.flush();
          return jsonResponse({ ok: true, row: targetRow, done: done });
        }
        if (!titleOnlyMatchRow) {
          titleOnlyMatchRow = i + 2;
        }
      }
    }

    if (titleOnlyMatchRow >= 2) {
      setCheckboxDone(sheet, titleOnlyMatchRow, cols.doneCol, done);
      SpreadsheetApp.flush();
      return jsonResponse({ ok: true, row: titleOnlyMatchRow, done: done });
    }
  }

  return jsonResponse({ ok: false, error: "row_not_found" });
}

function handleSetAll(sheet, cols, body) {
  const done = Boolean(body.done);
  const targetDm = extractTargetDayMonth(body);
  const items = Array.isArray(body.tasks) ? body.tasks : [];
  const lastRow = sheet.getLastRow();
  const updatedRows = [];

  if (lastRow < 2) {
    return jsonResponse({ ok: true, updated: 0, rows: [] });
  }

  const displayRows = sheet
    .getRange(2, 1, lastRow - 1, cols.totalCols)
    .getDisplayValues();
  const rawRows = sheet
    .getRange(2, 1, lastRow - 1, cols.totalCols)
    .getValues();

  // Map carry-forward day/month across all rows once
  const rowDms = [];
  let seenDm = null;
  for (let i = 0; i < displayRows.length; i++) {
    const parsedDm = parseRowDayMonth(
      displayRows[i][cols.dayCol - 1],
      rawRows[i][cols.dayCol - 1]
    );
    if (parsedDm !== null) {
      seenDm = parsedDm;
    } else if (String(displayRows[i][cols.dayCol - 1] || "").trim() !== "") {
      seenDm = null;
    }
    rowDms.push(seenDm);
  }

  if (items.length > 0) {
    for (let k = 0; k < items.length; k++) {
      const item = items[k] || {};
      const rNum = Number(item.row_number || 0);
      const tNorm = normalizeTitle(item.title);
      let matchedRow = 0;

      if (rNum >= 2 && rNum <= lastRow) {
        const idx = rNum - 2;
        const cellNorm = normalizeTitle(displayRows[idx][cols.taskCol - 1]);
        if (!tNorm || cellNorm === tNorm) {
          matchedRow = rNum;
        }
      }
      if (!matchedRow && tNorm) {
        for (let i = 0; i < displayRows.length; i++) {
          if (
            normalizeTitle(displayRows[i][cols.taskCol - 1]) === tNorm &&
            (!targetDm || rowDms[i] === targetDm)
          ) {
            matchedRow = i + 2;
            break;
          }
        }
      }
      if (matchedRow >= 2) {
        setCheckboxDone(sheet, matchedRow, cols.doneCol, done);
        updatedRows.push(matchedRow);
      }
    }
  } else if (targetDm) {
    for (let i = 0; i < displayRows.length; i++) {
      const hasTitle = normalizeTitle(displayRows[i][cols.taskCol - 1]) !== "";
      if (rowDms[i] === targetDm && hasTitle) {
        const r = i + 2;
        setCheckboxDone(sheet, r, cols.doneCol, done);
        updatedRows.push(r);
      }
    }
  }

  SpreadsheetApp.flush();
  return jsonResponse({ ok: true, updated: updatedRows.length, rows: updatedRows });
}

function handleAddTasks(sheet, cols, body) {
  const targetDm = extractTargetDayMonth(body);
  const dayLabel = formatDayLabel(body, targetDm);
  let incoming = [];

  if (Array.isArray(body.tasks) && body.tasks.length > 0) {
    incoming = body.tasks;
  } else if (body.title) {
    incoming = [
      {
        title: String(body.title || "").trim(),
        category: String(body.category || "").trim(),
        done: Boolean(body.done),
      },
    ];
  }

  const created = [];
  for (let k = 0; k < incoming.length; k++) {
    const item = incoming[k] || {};
    const title = String(item.title || "").trim();
    if (!title) {
      continue;
    }
    const category = String(item.category || "").trim();
    const done = Boolean(item.done);
    const placedRow = placeSingleTask(
      sheet,
      cols,
      targetDm,
      dayLabel,
      title,
      category,
      done
    );
    created.push({ row: placedRow, title: title, category: category, done: done });
  }

  SpreadsheetApp.flush();
  return jsonResponse({
    ok: true,
    rows: created.map(function (c) {
      return c.row;
    }),
    created: created,
    row: created.length > 0 ? created[0].row : 0,
  });
}

function placeSingleTask(sheet, cols, targetDm, dayLabel, title, category, done) {
  const lastRow = sheet.getLastRow();

  if (lastRow >= 2 && targetDm) {
    const displayRows = sheet
      .getRange(2, 1, lastRow - 1, cols.totalCols)
      .getDisplayValues();
    const rawRows = sheet
      .getRange(2, 1, lastRow - 1, cols.totalCols)
      .getValues();

    let seenDm = null;
    let firstEmptySlotRow = 0;
    let lastRowForDate = 0;
    let firstLaterDateRow = 0;
    let existingDayDisplay = "";
    const targetSortKey = dmToSortKey(targetDm);

    for (let i = 0; i < displayRows.length; i++) {
      const rawDayDisplay = String(displayRows[i][cols.dayCol - 1] || "").trim();
      const taskText = String(displayRows[i][cols.taskCol - 1] || "").trim();
      const parsedDm = parseRowDayMonth(rawDayDisplay, rawRows[i][cols.dayCol - 1]);
      if (parsedDm !== null) {
        seenDm = parsedDm;
      } else if (rawDayDisplay !== "") {
        seenDm = null;
      }

      const rowDm = rawDayDisplay ? parsedDm : (taskText ? seenDm : null);
      if (rowDm === targetDm) {
        const rowNum = i + 2;
        lastRowForDate = rowNum;
        if (rawDayDisplay && !existingDayDisplay) {
          existingDayDisplay = rawDayDisplay;
        }
        if (parsedDm === targetDm && !taskText && !firstEmptySlotRow) {
          firstEmptySlotRow = rowNum;
        }
      } else if (
        rowDm !== null &&
        targetSortKey > 0 &&
        dmToSortKey(rowDm) > targetSortKey &&
        !firstLaterDateRow
      ) {
        firstLaterDateRow = i + 2;
      }
    }

    // 1. Fill first pre-allocated blank row for that date
    if (firstEmptySlotRow >= 2) {
      sheet.getRange(firstEmptySlotRow, cols.taskCol).setValue(title);
      if (category && cols.catCol) {
        sheet.getRange(firstEmptySlotRow, cols.catCol).setValue(category);
      }
      setCheckboxDone(sheet, firstEmptySlotRow, cols.doneCol, done);
      return firstEmptySlotRow;
    }

    // 2. All pre-allocated rows for this date are full -> insert a new row right below this date block
    if (lastRowForDate >= 2) {
      sheet.insertRowAfter(lastRowForDate);
      const newRow = lastRowForDate + 1;
      const labelToWrite = existingDayDisplay || dayLabel;
      const dayCell = sheet.getRange(newRow, cols.dayCol);
      dayCell.setNumberFormat("@");
      dayCell.setValue(labelToWrite);
      sheet.getRange(newRow, cols.taskCol).setValue(title);
      if (category && cols.catCol) {
        sheet.getRange(newRow, cols.catCol).setValue(category);
      }
      setCheckboxDone(sheet, newRow, cols.doneCol, done);
      return newRow;
    }

    // 3a. Date does not exist yet, but a later date exists -> insert chronologically before firstLaterDateRow
    if (firstLaterDateRow >= 2) {
      sheet.insertRowBefore(firstLaterDateRow);
      const newRow = firstLaterDateRow;
      const dayCell = sheet.getRange(newRow, cols.dayCol);
      dayCell.setNumberFormat("@");
      dayCell.setValue(dayLabel);
      sheet.getRange(newRow, cols.taskCol).setValue(title);
      if (category && cols.catCol) {
        sheet.getRange(newRow, cols.catCol).setValue(category);
      }
      setCheckboxDone(sheet, newRow, cols.doneCol, done);
      return newRow;
    }
  }

  // 3. Date does not exist yet in the sheet -> append a new row at the bottom
  const appendRow = Math.max(2, lastRow + 1);
  const dayCell = sheet.getRange(appendRow, cols.dayCol);
  dayCell.setNumberFormat("@");
  dayCell.setValue(dayLabel);
  sheet.getRange(appendRow, cols.taskCol).setValue(title);
  if (category && cols.catCol) {
    sheet.getRange(appendRow, cols.catCol).setValue(category);
  }
  setCheckboxDone(sheet, appendRow, cols.doneCol, done);
  return appendRow;
}

function dmToSortKey(dm) {
  if (!dm) {
    return 0;
  }
  const parts = String(dm).split(".");
  if (parts.length < 2) {
    return 0;
  }
  return Number(parts[1]) * 100 + Number(parts[0]);
}

function normalizeTitle(val) {
  return String(val || "")
    .trim()
    .replace(/\s+/g, " ")
    .toLowerCase();
}

function extractTargetDayMonth(body) {
  const iso = String(body.date || "").trim();
  const isoMatch = iso.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
  if (isoMatch) {
    return Number(isoMatch[3]) + "." + Number(isoMatch[2]);
  }
  const dot = String(body.day_dot || "").trim();
  return parseRowDayMonth(dot, dot);
}

function formatDayLabel(body, targetDm) {
  if (body.day_short) {
    return String(body.day_short).trim();
  }
  if (body.day_dot) {
    return String(body.day_dot).trim();
  }
  if (targetDm) {
    const parts = targetDm.split(".");
    const d = Number(parts[0]);
    const m = Number(parts[1]);
    return d + "." + (m < 10 ? "0" + m : String(m));
  }
  return "";
}

function parseRowDayMonth(displayVal, rawVal) {
  if (rawVal instanceof Date && !isNaN(rawVal.getTime())) {
    return rawVal.getDate() + "." + (rawVal.getMonth() + 1);
  }

  let text = String(displayVal || "").trim();
  if (!text && rawVal !== null && rawVal !== undefined) {
    text = String(rawVal).trim();
  }
  if (!text) {
    return null;
  }

  // Strip weekday prefixes/suffixes
  text = text
    .replace(
      /^(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)[,:\s-]+/i,
      ""
    )
    .replace(
      /\s*\((?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)\)\s*$/i,
      ""
    )
    .replace(/^[#*•\-\s]+|[#*:\s—–\-]+$/g, "");

  // ISO YYYY-MM-DD
  let m = text.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
  if (m) {
    return Number(m[3]) + "." + Number(m[2]);
  }

  // DD.MM or DD.MM.YYYY (note: if numeric 16.1 was stored for 16.10 in rawVal, displayVal usually preserves "16.10" or "16.1")
  m = text.match(/^(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?\.?$/);
  if (m) {
    const day = Number(m[1]);
    let month = Number(m[2]);
    // Handle numeric float truncation only if rawVal was a number like 16.1 when user meant October (10) vs January (1)
    if (
      typeof rawVal === "number" &&
      m[2].length === 1 &&
      month === 1 &&
      displayVal &&
      String(displayVal).indexOf(".10") !== -1
    ) {
      month = 10;
    }
    if (day >= 1 && day <= 31 && month >= 1 && month <= 12) {
      return day + "." + month;
    }
  }

  // DD/MM or DD-MM
  m = text.match(/^(\d{1,2})[\/\-](\d{1,2})(?:[\/\-](\d{2,4}))?$/);
  if (m) {
    let first = Number(m[1]);
    let second = Number(m[2]);
    const day = second > 12 && first <= 12 ? second : first;
    const month = second > 12 && first <= 12 ? first : second;
    if (day >= 1 && day <= 31 && month >= 1 && month <= 12) {
      return day + "." + month;
    }
  }

  return null;
}

function findCol(headers, candidates, fallbackOneBased) {
  for (let i = 0; i < headers.length; i++) {
    const h = String(headers[i] || "").trim().toLowerCase();
    for (let j = 0; j < candidates.length; j++) {
      const c = candidates[j];
      if (h === c || h.indexOf(c) !== -1) {
        return i + 1;
      }
    }
  }
  return fallbackOneBased;
}

function jsonResponse(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(
    ContentService.MimeType.JSON
  );
}
