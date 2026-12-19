/**
 * 2-Way Google Sheets Sync Webhook for Daily Chores Telegram Bot.
 *
 * Supports:
 * - Toggling Column C (Done) checkboxes as real booleans (TRUE / FALSE)
 * - Batch-updating "Complete All" / "Reset All" for a given date
 * - Adding new chores into Columns A/B/C for a given DD.MM date
 *   (filling pre-allocated empty rows first, then inserting rows chronologically)
 *
 * Quick Setup:
 * 1. Open your Google Sheet -> Extensions -> Apps Script.
 * 2. Replace all code in Code.gs with this file and press Save (Ctrl+S).
 * 3. Click Deploy -> New deployment -> Select type: Web app:
 *      - Execute as: Me
 *      - Who has access: Anyone
 * 4. Click Deploy, authorize access, and copy the Web App URL
 *    (https://script.google.com/macros/s/.../exec).
 * 5. Connect via /connect <url> in Telegram AND set GOOGLE_APPS_SCRIPT_URL=<url>
 *    in Render -> Environment so it persists across Render restarts.
 */

const SECRET_TOKEN = "";
const DEFAULT_SHEET_ID = "1pQ2OwlNzLcW_gwh1IdKOMnhymt7m1xwp4vISUKY5m3A";
const DEFAULT_SHEET_GID = 1001;
const DEFAULT_SHEET_NAME = "Daily Chores";

function doGet() {
  try {
    const target = resolveSpreadsheetAndSheet({}, false);
    return jsonResponse({
      ok: true,
      status: "connected",
      spreadsheet: target.ss.getName(),
      sheet: target.sheet.getName(),
      sheet_gid: target.sheet.getSheetId(),
    });
  } catch (err) {
    return jsonResponse({ ok: false, error: String(err) });
  }
}

function doPost(e) {
  let lock = null;
  try {
    const body = JSON.parse((e && e.postData && e.postData.contents) || "{}");
    if (SECRET_TOKEN && String(body.secret || "") !== SECRET_TOKEN) {
      return jsonResponse({ ok: false, error: "unauthorized" });
    }

    const action = String(body.action || "toggle").trim().toLowerCase();
    const target = resolveSpreadsheetAndSheet(body, true);
    const sheet = target.sheet;

    if (action === "ping") {
      return jsonResponse({
        ok: true,
        status: "connected",
        spreadsheet: target.ss.getName(),
        sheet: sheet.getName(),
        sheet_gid: sheet.getSheetId(),
      });
    }

    lock = LockService.getScriptLock();
    lock.waitLock(15000);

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
  } finally {
    if (lock) {
      try {
        lock.releaseLock();
      } catch (_) {}
    }
  }
}

function resolveSpreadsheetAndSheet(body, fromBotRequest) {
  let ss = SpreadsheetApp.getActiveSpreadsheet();
  const requestedId = String((body && body.sheet_id) || "").trim();
  if (requestedId && (!ss || ss.getId() !== requestedId)) {
    ss = SpreadsheetApp.openById(requestedId);
  }
  if (!ss && DEFAULT_SHEET_ID) {
    ss = SpreadsheetApp.openById(DEFAULT_SHEET_ID);
  }
  if (!ss) {
    throw new Error("Could not resolve target Google Spreadsheet.");
  }

  let sheet = null;
  const hasGidKey = body && body.sheet_gid !== undefined && body.sheet_gid !== null;
  const requestedGid = hasGidKey ? String(body.sheet_gid).trim() : "";
  const allSheets = ss.getSheets();

  if (requestedGid !== "") {
    const gidNum = Number(requestedGid);
    for (let i = 0; i < allSheets.length; i++) {
      if (allSheets[i].getSheetId() === gidNum) {
        sheet = allSheets[i];
        break;
      }
    }
  }

  if (!sheet && DEFAULT_SHEET_GID !== null) {
    for (let i = 0; i < allSheets.length; i++) {
      if (allSheets[i].getSheetId() === Number(DEFAULT_SHEET_GID)) {
        sheet = allSheets[i];
        break;
      }
    }
  }

  if (!sheet) {
    sheet = ss.getSheetByName(DEFAULT_SHEET_NAME) || findChoresTabByHeader(allSheets);
  }
  if (!sheet && fromBotRequest) {
    sheet = allSheets[0] || null;
  }
  if (!sheet) {
    sheet = allSheets[0] || null;
  }
  if (!sheet) {
    throw new Error("Spreadsheet contains no worksheet tabs.");
  }
  return { ss: ss, sheet: sheet };
}

function findChoresTabByHeader(allSheets) {
  for (let i = 0; i < allSheets.length; i++) {
    const candidate = allSheets[i];
    if (candidate.getLastRow() < 1) {
      continue;
    }
    const maxCols = Math.min(8, Math.max(1, candidate.getLastColumn()));
    const headers = candidate.getRange(1, 1, 1, maxCols).getDisplayValues()[0];
    const hasDay = findCol(headers, ["day", "date"], 0, []) > 0;
    const hasTask = findCol(
      headers,
      ["task / activity", "task", "activity", "chore", "todo"],
      0,
      []
    ) > 0;
    if (hasDay && hasTask) {
      return candidate;
    }
  }
  return null;
}

function detectColumns(sheet) {
  if (sheet.getLastRow() === 0) {
    sheet.getRange(1, 1, 1, 3).setValues([["Day", "Task / Activity", "Done"]]);
  }
  const lastCol = Math.max(3, sheet.getLastColumn());
  const headers = sheet.getRange(1, 1, 1, lastCol).getDisplayValues()[0];

  const dayCol = findCol(headers, ["day", "date"], 1, []);
  const taskCol = findCol(
    headers,
    ["task / activity", "task", "activity", "chore", "work", "todo"],
    dayCol === 2 ? 1 : 2,
    [dayCol]
  );
  const explicitDoneCol = findCol(
    headers,
    ["done", "status", "completed", "check"],
    0,
    [dayCol, taskCol]
  );
  const explicitCatCol = findCol(
    headers,
    ["category", "tag", "group", "type"],
    0,
    explicitDoneCol ? [dayCol, taskCol, explicitDoneCol] : [dayCol, taskCol]
  );
  const doneCol = explicitDoneCol || (explicitCatCol === 3 ? 4 : 3);
  const catCol = explicitCatCol && explicitCatCol !== doneCol ? explicitCatCol : 0;

  return {
    dayCol: dayCol,
    taskCol: taskCol,
    catCol: catCol,
    doneCol: doneCol,
    totalCols: Math.max(lastCol, dayCol, taskCol, doneCol, catCol),
  };
}

function setCheckboxDone(sheet, rowNumber, doneCol, doneValue, knownRawVal) {
  const cell = sheet.getRange(rowNumber, doneCol);
  const currentVal = arguments.length >= 5 ? knownRawVal : cell.getValue();
  if (typeof currentVal !== "boolean") {
    const rule = cell.getDataValidation();
    const isCheckbox =
      rule !== null &&
      rule.getCriteriaType() === SpreadsheetApp.DataValidationCriteria.CHECKBOX;
    if (!isCheckbox) {
      cell.insertCheckboxes();
    }
  }
  cell.setValue(Boolean(doneValue));
}

function writePlainTextCell(sheet, rowNumber, colNumber, textValue) {
  const cell = sheet.getRange(rowNumber, colNumber);
  const str = String(textValue || "");
  if (/^[=+\-@]/.test(str)) {
    cell.setNumberFormat("@");
  }
  cell.setValue(str);
}

function writeDayCell(sheet, rowNumber, dayCol, label) {
  const dayCell = sheet.getRange(rowNumber, dayCol);
  dayCell.setNumberFormat("@");
  dayCell.setValue(String(label || ""));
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
    if (cellTitle && (!title || cellTitle === title)) {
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
    let bestDateMatchRow = 0;
    let bestDateDist = Infinity;
    let titleOnlyMatchRow = 0;

    for (let i = 0; i < displayRows.length; i++) {
      const rawDayText = String(displayRows[i][cols.dayCol - 1] || "").trim();
      const parsedDm = parseRowDayMonth(rawDayText, rawRows[i][cols.dayCol - 1]);
      if (parsedDm !== null) {
        currentDm = parsedDm;
      } else if (rawDayText !== "") {
        currentDm = null;
      }

      const rTitle = normalizeTitle(displayRows[i][cols.taskCol - 1]);
      if (rTitle && rTitle === title) {
        const candidateRow = i + 2;
        if (!targetDm || currentDm === targetDm) {
          if (rowNumber < 2) {
            bestDateMatchRow = candidateRow;
            break;
          }
          const dist = Math.abs(candidateRow - rowNumber);
          if (dist < bestDateDist) {
            bestDateDist = dist;
            bestDateMatchRow = candidateRow;
          }
        } else if (!titleOnlyMatchRow) {
          titleOnlyMatchRow = candidateRow;
        }
      }
    }

    const chosenRow = bestDateMatchRow || titleOnlyMatchRow;
    if (chosenRow >= 2) {
      setCheckboxDone(
        sheet,
        chosenRow,
        cols.doneCol,
        done,
        rawRows[chosenRow - 2][cols.doneCol - 1]
      );
      SpreadsheetApp.flush();
      return jsonResponse({ ok: true, row: chosenRow, done: done });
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
  const rowMap = {};

  if (lastRow < 2) {
    if (items.length > 0) {
      return jsonResponse({ ok: false, error: "row_not_found" });
    }
    return jsonResponse({ ok: true, updated: 0, rows: [], row_map: {} });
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
    const rawDayText = String(displayRows[i][cols.dayCol - 1] || "").trim();
    const parsedDm = parseRowDayMonth(rawDayText, rawRows[i][cols.dayCol - 1]);
    if (parsedDm !== null) {
      seenDm = parsedDm;
    } else if (rawDayText !== "") {
      seenDm = null;
    }
    rowDms.push(seenDm);
  }

  const usedRows = {};

  if (items.length > 0) {
    for (let k = 0; k < items.length; k++) {
      const item = items[k] || {};
      const rNum = Number(item.row_number || 0);
      const tNorm = normalizeTitle(item.title);
      let matchedRow = 0;

      if (rNum >= 2 && rNum <= lastRow && !usedRows[rNum]) {
        const idx = rNum - 2;
        const cellNorm = normalizeTitle(displayRows[idx][cols.taskCol - 1]);
        if (cellNorm && (!tNorm || cellNorm === tNorm)) {
          matchedRow = rNum;
        }
      }

      if (!matchedRow && tNorm) {
        let bestDist = Infinity;
        let fallbackRow = 0;
        for (let i = 0; i < displayRows.length; i++) {
          const candidateRow = i + 2;
          if (usedRows[candidateRow]) {
            continue;
          }
          if (normalizeTitle(displayRows[i][cols.taskCol - 1]) === tNorm) {
            if (!targetDm || rowDms[i] === targetDm) {
              const dist = rNum >= 2 ? Math.abs(candidateRow - rNum) : i;
              if (dist < bestDist) {
                bestDist = dist;
                matchedRow = candidateRow;
              }
            } else if (!fallbackRow) {
              fallbackRow = candidateRow;
            }
          }
        }
        if (!matchedRow && fallbackRow >= 2) {
          matchedRow = fallbackRow;
        }
      }

      if (matchedRow >= 2) {
        usedRows[matchedRow] = true;
        if (rNum >= 2) {
          rowMap[String(rNum)] = matchedRow;
        }
        setCheckboxDone(
          sheet,
          matchedRow,
          cols.doneCol,
          done,
          rawRows[matchedRow - 2][cols.doneCol - 1]
        );
        updatedRows.push(matchedRow);
      }
    }

    if (updatedRows.length === 0) {
      return jsonResponse({ ok: false, error: "row_not_found" });
    }
  } else if (targetDm) {
    for (let i = 0; i < displayRows.length; i++) {
      const hasTitle = normalizeTitle(displayRows[i][cols.taskCol - 1]) !== "";
      if (rowDms[i] === targetDm && hasTitle) {
        const r = i + 2;
        setCheckboxDone(sheet, r, cols.doneCol, done, rawRows[i][cols.doneCol - 1]);
        updatedRows.push(r);
      }
    }
  }

  SpreadsheetApp.flush();
  return jsonResponse({
    ok: true,
    updated: updatedRows.length,
    rows: updatedRows,
    row_map: rowMap,
  });
}

function handleAddTasks(sheet, cols, body) {
  const targetDm = extractTargetDayMonth(body);
  const refParts = extractReferenceYearMonth(body, targetDm);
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
      refParts,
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

function buildMergedDayRowMap(sheet, dayCol, lastRow) {
  const mergedMap = {};
  if (lastRow < 2) {
    return mergedMap;
  }
  const mergedRanges = sheet.getRange(2, dayCol, lastRow - 1, 1).getMergedRanges();
  for (let i = 0; i < mergedRanges.length; i++) {
    const rng = mergedRanges[i];
    if (rng.getColumn() > dayCol || rng.getLastColumn() < dayCol) {
      continue;
    }
    const topCell = sheet.getRange(rng.getRow(), dayCol);
    const dm = parseRowDayMonth(topCell.getDisplayValue(), topCell.getValue());
    if (dm !== null) {
      const startR = Math.max(2, rng.getRow());
      const endR = Math.min(lastRow, rng.getLastRow());
      for (let r = startR; r <= endR; r++) {
        mergedMap[r] = dm;
      }
    }
  }
  return mergedMap;
}

function placeSingleTask(
  sheet,
  cols,
  targetDm,
  refParts,
  dayLabel,
  title,
  category,
  done
) {
  const lastRow = sheet.getLastRow();
  let lastDatedOrTaskRow = 1;

  if (lastRow >= 2 && targetDm) {
    const displayRows = sheet
      .getRange(2, 1, lastRow - 1, cols.totalCols)
      .getDisplayValues();
    const rawRows = sheet
      .getRange(2, 1, lastRow - 1, cols.totalCols)
      .getValues();
    const mergedDayMap = buildMergedDayRowMap(sheet, cols.dayCol, lastRow);

    let seenDm = null;
    let firstEmptySlotRow = 0;
    let lastRowForDate = 0;
    let firstLaterDateRow = 0;
    let existingDayDisplay = "";
    const targetSortKey = dmToSortKey(targetDm, refParts.year, refParts.month);

    for (let i = 0; i < displayRows.length; i++) {
      const rowNum = i + 2;
      const rawDayDisplay = String(displayRows[i][cols.dayCol - 1] || "").trim();
      const taskText = String(displayRows[i][cols.taskCol - 1] || "").trim();
      const parsedDm = parseRowDayMonth(rawDayDisplay, rawRows[i][cols.dayCol - 1]);
      const mergedDm = mergedDayMap[rowNum] || null;
      const explicitDm = parsedDm !== null ? parsedDm : mergedDm;

      if (explicitDm !== null) {
        seenDm = explicitDm;
      } else if (rawDayDisplay !== "") {
        seenDm = null;
      }

      if (rawDayDisplay || taskText || mergedDm !== null) {
        lastDatedOrTaskRow = rowNum;
      }

      const rowDm = explicitDm !== null
        ? explicitDm
        : (rawDayDisplay ? null : (taskText ? seenDm : null));

      if (rowDm === targetDm) {
        lastRowForDate = rowNum;
        if (rawDayDisplay && !existingDayDisplay) {
          existingDayDisplay = rawDayDisplay;
        }
        if (explicitDm === targetDm && !taskText && !firstEmptySlotRow) {
          firstEmptySlotRow = rowNum;
        }
      } else if (
        rowDm !== null &&
        targetSortKey > 0 &&
        dmToSortKey(rowDm, refParts.year, refParts.month) > targetSortKey &&
        !firstLaterDateRow
      ) {
        firstLaterDateRow = rowNum;
      }
    }

    // 1. Fill first pre-allocated empty row for that DD.MM date
    if (firstEmptySlotRow >= 2) {
      writePlainTextCell(sheet, firstEmptySlotRow, cols.taskCol, title);
      if (category && cols.catCol) {
        writePlainTextCell(sheet, firstEmptySlotRow, cols.catCol, category);
      }
      setCheckboxDone(
        sheet,
        firstEmptySlotRow,
        cols.doneCol,
        done,
        rawRows[firstEmptySlotRow - 2][cols.doneCol - 1]
      );
      return firstEmptySlotRow;
    }

    // 2. All pre-allocated rows for this DD.MM date are full -> insert a new row right below this date block
    if (lastRowForDate >= 2) {
      sheet.insertRowAfter(lastRowForDate);
      const newRow = lastRowForDate + 1;
      const labelToWrite = existingDayDisplay || dayLabel;
      writeDayCell(sheet, newRow, cols.dayCol, labelToWrite);
      writePlainTextCell(sheet, newRow, cols.taskCol, title);
      if (category && cols.catCol) {
        writePlainTextCell(sheet, newRow, cols.catCol, category);
      }
      setCheckboxDone(sheet, newRow, cols.doneCol, done);
      return newRow;
    }

    // 3. Date does not exist yet, and a later date exists -> insert chronologically before firstLaterDateRow
    if (firstLaterDateRow >= 2) {
      sheet.insertRowBefore(firstLaterDateRow);
      const newRow = firstLaterDateRow;
      if (newRow === 2 && lastRow >= 2) {
        // Inherit data row formatting from shifted row 3 instead of header row 1
        sheet
          .getRange(3, 1, 1, cols.totalCols)
          .copyFormatToRange(sheet, 1, cols.totalCols, 2, 2);
      }
      writeDayCell(sheet, newRow, cols.dayCol, dayLabel);
      writePlainTextCell(sheet, newRow, cols.taskCol, title);
      if (category && cols.catCol) {
        writePlainTextCell(sheet, newRow, cols.catCol, category);
      }
      setCheckboxDone(sheet, newRow, cols.doneCol, done);
      return newRow;
    }
  } else if (lastRow >= 2) {
    const checkRows = sheet
      .getRange(2, 1, lastRow - 1, Math.max(cols.dayCol, cols.taskCol))
      .getDisplayValues();
    for (let i = 0; i < checkRows.length; i++) {
      const dTxt = String(checkRows[i][cols.dayCol - 1] || "").trim();
      const tTxt = String(checkRows[i][cols.taskCol - 1] || "").trim();
      if (dTxt || tTxt) {
        lastDatedOrTaskRow = i + 2;
      }
    }
  }

  // 4. Date does not exist yet and is after all existing dates -> place right below last active row
  const appendRow = Math.max(2, lastDatedOrTaskRow + 1);
  writeDayCell(sheet, appendRow, cols.dayCol, dayLabel);
  writePlainTextCell(sheet, appendRow, cols.taskCol, title);
  if (category && cols.catCol) {
    writePlainTextCell(sheet, appendRow, cols.catCol, category);
  }
  setCheckboxDone(sheet, appendRow, cols.doneCol, done);
  return appendRow;
}

function extractReferenceYearMonth(body, targetDm) {
  const iso = String((body && body.date) || "").trim();
  const isoMatch = iso.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
  if (isoMatch) {
    return { year: Number(isoMatch[1]), month: Number(isoMatch[2]) };
  }
  const now = new Date();
  let fallbackMonth = now.getMonth() + 1;
  if (targetDm) {
    const parts = String(targetDm).split(".");
    if (parts.length >= 2) {
      fallbackMonth = Number(parts[1]) || fallbackMonth;
    }
  }
  return { year: now.getFullYear(), month: fallbackMonth };
}

function dmToSortKey(dm, refYear, refMonth) {
  if (!dm) {
    return 0;
  }
  const parts = String(dm).split(".");
  if (parts.length < 2) {
    return 0;
  }
  const day = Number(parts[0]);
  const month = Number(parts[1]);
  if (!day || !month) {
    return 0;
  }
  let year = Number(refYear) || new Date().getFullYear();
  const rMonth = Number(refMonth) || month;
  if (month === 12 && rMonth === 1) {
    year -= 1;
  } else if (month === 1 && rMonth === 12) {
    year += 1;
  }
  return year * 10000 + month * 100 + day;
}

function normalizeTitle(val) {
  return String(val || "")
    .trim()
    .replace(/\s+/g, " ")
    .toLowerCase();
}

function extractTargetDayMonth(body) {
  const iso = String((body && body.date) || "").trim();
  const isoMatch = iso.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
  if (isoMatch) {
    return Number(isoMatch[3]) + "." + Number(isoMatch[2]);
  }
  const dot = String((body && body.day_dot) || (body && body.day_short) || "").trim();
  return parseRowDayMonth(dot, dot);
}

function formatDayLabel(body, targetDm) {
  if (body && body.day_dot) {
    return String(body.day_dot).trim();
  }
  if (body && body.day_short) {
    return String(body.day_short).trim();
  }
  if (targetDm) {
    const parts = String(targetDm).split(".");
    const d = Number(parts[0]);
    const m = Number(parts[1]);
    return (
      (d < 10 ? "0" + d : String(d)) +
      "." +
      (m < 10 ? "0" + m : String(m))
    );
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

  // DD.MM or DD.MM.YYYY
  m = text.match(/^(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?\.?$/);
  if (m) {
    const day = Number(m[1]);
    let month = Number(m[2]);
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
    const first = Number(m[1]);
    const second = Number(m[2]);
    const day = second > 12 && first <= 12 ? second : first;
    const month = second > 12 && first <= 12 ? first : second;
    if (day >= 1 && day <= 31 && month >= 1 && month <= 12) {
      return day + "." + month;
    }
  }

  return null;
}

function findCol(headers, candidates, fallbackOneBased, excludeCols) {
  const excluded = excludeCols || [];
  for (let i = 0; i < headers.length; i++) {
    const colOneBased = i + 1;
    if (excluded.indexOf(colOneBased) !== -1) {
      continue;
    }
    const h = String(headers[i] || "").trim().toLowerCase();
    if (!h) {
      continue;
    }
    for (let j = 0; j < candidates.length; j++) {
      const c = candidates[j];
      if (h === c || h.indexOf(c) !== -1) {
        return colOneBased;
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
