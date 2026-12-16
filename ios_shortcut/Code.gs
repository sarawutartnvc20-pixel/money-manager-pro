/**
 * Money Manager Pro — iOS Shortcut Webhook (Google Apps Script)
 * ผูกกับ Google Sheets เดิม (แท็บ "Transactions", คอลัมน์ A-L)
 *
 * Script Properties ที่ต้องตั้งใน Apps Script (Project Settings -> Script Properties):
 *   API_TOKEN             = รหัสลับที่คุณตั้งเอง (เอาไว้ใส่ใน iOS Shortcut)
 *   GEMINI_API_KEY        = คีย์ Gemini API เดียวกับใน Streamlit Secrets
 *   GEMINI_MODEL          = gemini-3.5-flash-lite  (ไม่ใส่ก็ได้ ค่าเริ่มต้นคือรุ่นนี้)
 *   CLOUDINARY_CLOUD_NAME = ชื่อ cloud_name จาก Cloudinary
 *   CLOUDINARY_API_KEY    = api_key จาก Cloudinary
 *   CLOUDINARY_API_SECRET = api_secret จาก Cloudinary
 */

const SHEET_NAME = "Transactions";
const TZ = "Asia/Bangkok";

function doGet() {
  return ContentService
    .createTextOutput(JSON.stringify({ ok: true, service: "Money Manager Pro Webhook" }))
    .setMimeType(ContentService.MimeType.JSON);
}

function doPost(e) {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(25000)) {
    return _json({ ok: false, message: "⚠️ ระบบกำลังบันทึกรายการอื่นอยู่ กรุณาลองอีกครั้ง" });
  }

  try {
    const props = PropertiesService.getScriptProperties();
    const expectedToken = (props.getProperty("API_TOKEN") || "").trim();
    if (!expectedToken) {
      return _json({ ok: false, message: "❌ ยังไม่ได้ตั้งค่า API_TOKEN ใน Script Properties" });
    }

    const body = JSON.parse((e && e.postData && e.postData.contents) || "{}");
    if (String(body.token || "").trim() !== expectedToken) {
      return _json({ ok: false, message: "🔒 Token ไม่ถูกต้อง" });
    }

    const action = String(body.action || "in_fc_yok").trim();
    const imgB64 = String(body.image_base64 || "").replace(/^data:[^;]+;base64,/, "").replace(/\s+/g, "");
    const mimeType = String(body.mime_type || "image/jpeg").trim();
    const note = String(body.note || "").trim();

    if (!imgB64) {
      return _json({ ok: false, message: "❌ ไม่พบข้อมูลรูปภาพสลิป" });
    }

    // 1) ให้ Gemini อ่านข้อมูลจากสลิป
    const slip = readSlipWithGemini(imgB64, mimeType, props);
    if (!slip.amount || slip.amount <= 0) {
      return _json({ ok: false, message: "❌ AI อ่านยอดเงินจากสลิปไม่ได้ กรุณาลองรูปที่ชัดขึ้น" });
    }

    // 2) อัปโหลดรูปขึ้น Cloudinary (ถ้าตั้งค่าไว้)
    const subfolder = action === "out_latest" ? "outgoing" : "incoming";
    const slipUrl = uploadToCloudinary(imgB64, mimeType, subfolder, props);

    const sh = getTransactionsSheet();

    // 3) กรณีสลิปเงินออก -> จับคู่ปิดรายการ "รอโอนออก" ล่าสุด
    if (action === "out_latest") {
      return _json(closeLatestPending(sh, slip, slipUrl, note));
    }

    // 4) กรณีสลิปเงินเข้า -> สร้างรายการใหม่
    return _json(createIncomingRow(sh, action, slip, slipUrl, note));
  } catch (err) {
    return _json({ ok: false, message: "❌ เกิดข้อผิดพลาด: " + err.message });
  } finally {
    lock.releaseLock();
  }
}

// ============================================================
// คำนวณเรทค่ากลาง (ตรงกับ logic.py)
// ============================================================
function tierFee(price, game) {
  if (game === "eFootball") {
    if (price <= 600) return 20;
    if (price <= 1200) return 30;
    if (price <= 1999) return 40;
    return 50;
  }
  // FC Mobile (ค่าเริ่มต้น)
  if (price <= 1490) return 60;
  if (price <= 2490) return 80;
  if (price <= 3990) return 100;
  if (price <= 5990) return 120;
  if (price <= 7990) return 140;
  if (price <= 9999) return 160;
  return Math.round(price * 0.02 * 100) / 100;
}

function createIncomingRow(sh, action, slip, slipUrl, extraNote) {
  const amount = Math.round(slip.amount * 100) / 100;
  let service = "รับกลางไอดี";
  let game = "FC Mobile";
  let extraFee = 0;
  let extraLabel = "";

  if (action === "in_fc_yok") {
    service = "รับกลางไอดี";
    game = "FC Mobile";
    extraFee = 40;
    extraLabel = "โยกเฟส/โยกเมล (+40)";
  } else if (action === "in_fc") {
    service = "รับกลางไอดี";
    game = "FC Mobile";
  } else if (action === "in_ef") {
    service = "รับกลางไอดี";
    game = "eFootball";
  } else if (action === "in_rental") {
    service = "เช่าจอดูบอล";
    game = "";
  }

  let expense = 0;
  let profit = amount;
  let status = "โอนแล้ว";
  const parts = [];

  if (service === "รับกลางไอดี") {
    const baseFee = tierFee(amount, game);
    profit = Math.round((baseFee + extraFee) * 100) / 100;
    expense = Math.max(0, Math.round((amount - profit) * 100) / 100);
    status = "รอโอนออก";
    parts.push("ค่ากลาง " + fmtNum(baseFee));
    if (extraLabel) parts.push(extraLabel);
  }

  const meta = [slip.bank, slip.sender].filter(Boolean).join(" · ");
  if (meta) parts.push(meta);
  if (extraNote) parts.push(extraNote);
  parts.push("iOS");

  const newId = nextRowId(sh);
  const nowStr = Utilities.formatDate(new Date(), TZ, "yyyy-MM-dd HH:mm");
  const nextRow = Math.max(sh.getLastRow() + 1, 2);

  // คอลัมน์ A-L: ID, วันที่, ประเภท, รายละเอียด, ยอดเข้า, ยอดออก, กำไร, สถานะโอนออก, สลิปเข้า, สลิปเข้า 2, สลิปออก, เกม
  const rowValues = [[
    newId,
    nowStr,
    service,
    safeText(parts.join(" | ")),
    amount,
    expense,
    profit,
    status,
    slipUrl || "",
    "",
    "",
    game,
  ]];
  sh.getRange(nextRow, 1, 1, 12).setValues(rowValues);

  const bankTag = slip.bank ? " (" + slip.bank + ")" : "";
  const msg = service === "รับกลางไอดี"
    ? "✅ บันทึก #" + newId + " เข้า " + fmtNum(amount) + "฿" + bankTag +
      "\n💸 ต้องโอนออก: " + fmtNum(expense) + "฿ | 📈 กำไร: " + fmtNum(profit) + "฿"
    : "✅ บันทึก #" + newId + " " + service + " เข้า " + fmtNum(amount) + "฿" + bankTag;

  return { ok: true, id: newId, amount: amount, expense: expense, profit: profit, message: msg };
}

function closeLatestPending(sh, slip, slipUrl, extraNote) {
  const lastRow = sh.getLastRow();
  if (lastRow < 2) {
    return { ok: false, message: "⚠️ ไม่พบรายการที่รอโอนออกในชีท" };
  }

  const data = sh.getRange(2, 1, lastRow - 1, 12).getValues();
  let targetIdx = -1;
  for (let i = data.length - 1; i >= 0; i--) {
    const status = String(data[i][7] || "").trim();
    if (status === "รอโอนออก") {
      targetIdx = i;
      break;
    }
  }

  if (targetIdx === -1) {
    return { ok: false, message: "⚠️ ไม่มีรายการสถานะ 'รอโอนออก' ให้ปิดยอด" };
  }

  const rowNum = targetIdx + 2;
  const row = data[targetIdx];
  const rowId = row[0];
  const income = Number(row[4]) || 0;
  const actualOut = Math.round(slip.amount * 100) / 100;
  const profit = Math.round((income - actualOut) * 100) / 100;

  let desc = String(row[3] || "").trim();
  const outMeta = [slip.bank ? "ออก:" + slip.bank : "", extraNote].filter(Boolean).join(" ");
  if (outMeta) desc = desc ? desc + " | " + outMeta : outMeta;

  sh.getRange(rowNum, 4).setValue(safeText(desc));       // รายละเอียด
  sh.getRange(rowNum, 6).setValue(actualOut);            // ยอดออก
  sh.getRange(rowNum, 7).setValue(profit);               // กำไร
  sh.getRange(rowNum, 8).setValue("โอนแล้ว");            // สถานะโอนออก
  if (slipUrl) sh.getRange(rowNum, 11).setValue(slipUrl); // สลิปออก

  const msg = "✅ ปิดยอด #" + rowId + " โอนออก " + fmtNum(actualOut) + "฿" +
    "\n💰 เข้า " + fmtNum(income) + " − ออก " + fmtNum(actualOut) + " = 📈 กำไร " + fmtNum(profit) + "฿";

  return { ok: true, id: rowId, income: income, expense: actualOut, profit: profit, message: msg };
}

// ============================================================
// Gemini API — อ่านยอดเงิน + ชื่อธนาคาร + ชื่อผู้โอนจากสลิป
// ============================================================
function readSlipWithGemini(imgB64, mimeType, props) {
  const apiKey = (props.getProperty("GEMINI_API_KEY") || "").trim();
  if (!apiKey) throw new Error("ยังไม่ได้ตั้งค่า GEMINI_API_KEY ใน Script Properties");

  const model = (props.getProperty("GEMINI_MODEL") || "gemini-3.5-flash-lite").trim();
  const url = "https://generativelanguage.googleapis.com/v1beta/models/" + encodeURIComponent(model) +
              ":generateContent?key=" + encodeURIComponent(apiKey);

  const prompt =
    "This image is a Thai bank (K PLUS / SCB / GSB / PromptPay) or TrueMoney Wallet transfer slip. " +
    "Extract ONLY valid JSON with keys: " +
    '{"amount": number_or_null, "bank": "short Thai bank/wallet name like กสิกร, วอเลท, ออมสิน, SCB or empty string", "sender": "short sender name or empty string"}. ' +
    "No markdown, no explanation, JSON only.";

  const payload = {
    contents: [{
      parts: [
        { text: prompt },
        { inline_data: { mime_type: mimeType, data: imgB64 } }
      ]
    }],
    generationConfig: { temperature: 0 }
  };

  const resp = UrlFetchApp.fetch(url, {
    method: "post",
    contentType: "application/json",
    payload: JSON.stringify(payload),
    muteHttpExceptions: true,
  });

  if (resp.getResponseCode() !== 200) {
    throw new Error("Gemini API (" + resp.getResponseCode() + "): " + resp.getContentText().slice(0, 200));
  }

  const parsed = JSON.parse(resp.getContentText());
  const text = (((parsed.candidates || [])[0] || {}).content || {}).parts
    ? parsed.candidates[0].content.parts.map(function (p) { return p.text || ""; }).join("")
    : "";

  const clean = text.replace(/```json|```/gi, "").trim();
  try {
    const obj = JSON.parse(clean);
    return {
      amount: obj.amount ? Number(String(obj.amount).replace(/,/g, "")) : null,
      bank: String(obj.bank || "").trim(),
      sender: String(obj.sender || "").trim(),
    };
  } catch (e) {
    const m = clean.match(/\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?/);
    return {
      amount: m ? Number(m[0].replace(/,/g, "")) : null,
      bank: "",
      sender: "",
    };
  }
}

// ============================================================
// Cloudinary — อัปโหลดรูปสลิปแบบ Signed Upload (ไม่ต้องใช้ไลบรารีเสริม)
// ============================================================
function uploadToCloudinary(imgB64, mimeType, subfolder, props) {
  const cloudName = (props.getProperty("CLOUDINARY_CLOUD_NAME") || "").trim();
  const apiKey = (props.getProperty("CLOUDINARY_API_KEY") || "").trim();
  const apiSecret = (props.getProperty("CLOUDINARY_API_SECRET") || "").trim();
  if (!cloudName || !apiKey || !apiSecret) return "";

  const timestamp = Math.floor(Date.now() / 1000).toString();
  const folder = "money_manager_pro";
  const sigBase = "folder=" + folder + "&timestamp=" + timestamp + apiSecret;
  const sigBytes = Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_1, sigBase, Utilities.Charset.UTF_8);
  const signature = sigBytes.map(function (b) {
    const v = (b < 0 ? b + 256 : b).toString(16);
    return v.length === 1 ? "0" + v : v;
  }).join("");

  const resp = UrlFetchApp.fetch("https://api.cloudinary.com/v1_1/" + encodeURIComponent(cloudName) + "/image/upload", {
    method: "post",
    payload: {
      file: "data:" + mimeType + ";base64," + imgB64,
      api_key: apiKey,
      timestamp: timestamp,
      folder: folder,
      signature: signature,
    },
    muteHttpExceptions: true,
  });

  if (resp.getResponseCode() === 200) {
    const data = JSON.parse(resp.getContentText());
    return data.secure_url || "";
  }
  return "";
}

// ============================================================
// Helpers
// ============================================================
function getTransactionsSheet() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  return ss.getSheetByName(SHEET_NAME) || ss.getSheets()[0];
}

function nextRowId(sh) {
  const lastRow = sh.getLastRow();
  if (lastRow < 2) return 1;
  const colA = sh.getRange(2, 1, lastRow - 1, 1).getValues();
  let maxId = 0;
  for (let i = 0; i < colA.length; i++) {
    const n = parseInt(colA[i][0], 10);
    if (!isNaN(n) && n > maxId) maxId = n;
  }
  return maxId + 1;
}

function safeText(s) {
  const str = String(s || "");
  return /^[=+\-@\t\r]/.test(str) ? "'" + str : str;
}

function fmtNum(n) {
  const num = Number(n) || 0;
  return num % 1 === 0 ? num.toLocaleString("en-US") : num.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function _json(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
