"""
slip_reader.py — ให้ Gemini อ่านข้อมูลจากสลิปธนาคารไทย / PromptPay / TrueMoney
- อ่านครบ: ยอดเงิน, วัน-เวลาโอนจริง, เลขอ้างอิงสลิป (Ref), ชื่อผู้โอน/ผู้รับ
- รองรับ SDK ใหม่ (google-genai) และ SDK เดิม (google-generativeai)
- ลองหลายรุ่นอัตโนมัติ ตั้งรุ่นเองได้ใน secrets.toml:  GEMINI_MODEL = "gemini-2.5-flash"
- cache ผลตาม hash ของรูป -> สลิปเดิมไม่ยิง API ซ้ำ
- มีตัวช่วยสร้าง/เช็ก token สำหรับกันลงสลิปซ้ำใน Google Sheets
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import io
import json
import re

import pandas as pd
import streamlit as st
from PIL import Image

DEFAULT_MODELS = ["gemini-flash-latest", "gemini-2.5-flash", "gemini-2.5-flash-lite"]

PROMPT = (
    "This image is a Thai bank, PromptPay, or TrueMoney transfer slip. "
    "Reply with ONLY a valid JSON object (no markdown fences, no extra text) with these keys:\n"
    '  "amount": transferred amount in Thai Baht as a number (e.g. 1500 or 1500.5), or null if unreadable/not a slip,\n'
    '  "date": transfer date as "YYYY-MM-DD" in Gregorian year (convert Buddhist Era year minus 543, e.g. 2569 -> 2026), or null,\n'
    '  "time": transfer time in 24-hour "HH:MM", or null,\n'
    '  "ref": transaction reference / slip ID / order ID (letters and digits only, no spaces), or null,\n'
    '  "sender": sender account name trimmed (Thai or English), or null,\n'
    '  "receiver": receiver account name trimmed (Thai or English), or null.'
)


@dataclass
class SlipInfo:
    amount: float | None = None
    dt_str: str | None = None   # "YYYY-MM-DD HH:MM"
    ref: str = ""               # normalized uppercase alphanumeric
    sender: str = ""
    receiver: str = ""
    hash: str = ""              # full md5 hex
    error: str | None = None

    @property
    def short_hash(self) -> str:
        return self.hash[:12] if self.hash else ""

    @property
    def parsed_dt(self) -> datetime | None:
        if not self.dt_str:
            return None
        try:
            return datetime.strptime(self.dt_str, "%Y-%m-%d %H:%M")
        except ValueError:
            return None


def api_key() -> str:
    try:
        return str(st.secrets.get("GEMINI_API_KEY", "")).strip()
    except Exception:
        return ""


def is_ready() -> bool:
    return bool(api_key())


def _models() -> list:
    first = []
    try:
        m = str(st.secrets.get("GEMINI_MODEL", "")).strip()
        if m:
            first.append(m)
    except Exception:
        pass
    cached = _MODEL_CACHE.get(api_key()[:12]) or st.session_state.get("_gemini_working_model")
    if cached:
        first.insert(0, cached)
    seen, out = set(), []
    for m in first + DEFAULT_MODELS:
        if m not in seen:
            seen.add(m)
            out.append(m)
    return out


@st.cache_resource(show_spinner=False)
def _client(key: str):
    try:
        from google import genai as new_genai  # google-genai
        return ("new", new_genai.Client(api_key=key))
    except ImportError:
        import google.generativeai as old_genai  # google-generativeai (เลิกพัฒนาแล้ว)
        old_genai.configure(api_key=key)
        return ("old", old_genai)


def _resize_for_ai(img: Image.Image, max_side: int = 1024) -> Image.Image:
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    w, h = img.size
    if max(w, h) > max_side:
        scale = max_side / float(max(w, h))
        img = img.resize((int(w * scale), int(h * scale)), Image.BILINEAR)
    return img


def _fast_config(kind: str):
    """ปิด thinking + จำกัด output เป็น JSON สั้น ๆ เพื่อให้อ่านสลิปไวที่สุด"""
    if kind != "new":
        return None
    try:
        from google.genai import types
        return types.GenerateContentConfig(
            temperature=0,
            max_output_tokens=256,
            response_mime_type="application/json",
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        )
    except Exception:
        return None


_MODEL_CACHE: dict[str, str] = {}


def _is_auth_error(err: Exception) -> bool:
    s = str(err).upper()
    return any(tok in s for tok in (
        "401", "UNAUTHENTICATED", "API_KEY_INVALID", "API KEY NOT VALID",
        "ACCESS_TOKEN_TYPE_UNSUPPORTED", "PERMISSION_DENIED", "403",
    ))


def _friendly_error(err: Exception, models: list[str] | None = None) -> str:
    s = str(err)
    su = s.upper()
    if any(t in su for t in ("401", "UNAUTHENTICATED", "API_KEY_INVALID", "API KEY NOT VALID", "ACCESS_TOKEN_TYPE_UNSUPPORTED")):
        return "GEMINI_API_KEY ใช้ไม่ได้ — กรุณาใช้คีย์จาก Google AI Studio (ขึ้นต้นด้วย AIza...) แล้วตั้งค่าใน Secrets"
    if "403" in su or "PERMISSION_DENIED" in su:
        return "GEMINI_API_KEY ไม่มีสิทธิ์ใช้งานโมเดลนี้ (ตรวจสอบ Project / Billing / API Restriction)"
    if "429" in su or "RESOURCE_EXHAUSTED" in su or "QUOTA" in su:
        return "เกินโควตา Gemini ชั่วคราว รอสักครู่แล้วกด “อ่านใหม่”"
    if models:
        short = re.sub(r"\s+", " ", s)[:120]
        return f"เรียก Gemini ไม่สำเร็จ ({', '.join(models)}): {short}"
    return re.sub(r"\s+", " ", s)[:140]


def _discover_models(kind: str, client) -> list[str]:
    """ดึงรายชื่อโมเดล Gemini ที่รองรับ generateContent จาก API อัตโนมัติ (กรณีชื่อรุ่นเริ่มต้นถูกปิด)"""
    try:
        names = []
        skip = ("embedding", "imagen", "veo", "tts", "audio", "live", "whisper", "aqa", "learnlm")
        if kind == "new":
            for m in client.models.list():
                name = str(getattr(m, "name", "") or "").removeprefix("models/")
                actions = getattr(m, "supported_actions", None) or []
                if "gemini" in name.lower() and not any(k in name.lower() for k in skip):
                    if not actions or "generateContent" in actions:
                        names.append(name)
        else:
            for m in client.list_models():
                name = str(getattr(m, "name", "") or "").removeprefix("models/")
                methods = getattr(m, "supported_generation_methods", None) or []
                if "gemini" in name.lower() and not any(k in name.lower() for k in skip):
                    if "generateContent" in methods:
                        names.append(name)
        # เรียงให้รุ่น flash ที่ไม่ใช่ image/thinking มาก่อน และรุ่นใหม่กว่ามาก่อน
        def _rank(n: str):
            nl = n.lower()
            is_flash = 0 if "flash" in nl else 1
            is_lite = 1 if "lite" in nl else 0
            ver = re.findall(r"\d+(?:\.\d+)?", nl)
            ver_num = float(ver[0]) if ver else 0.0
            is_preview = 1 if ("preview" in nl or "exp" in nl) else 0
            return (is_flash, is_preview, is_lite, -ver_num, nl)
        return sorted(dict.fromkeys(names), key=_rank)[:8]
    except Exception:
        return []


def _ask(img: Image.Image) -> str:
    key = api_key()
    kind, client = _client(key)
    prepared = _resize_for_ai(img)
    cfg = _fast_config(kind)
    models = _models()
    tried: list[str] = []
    last_err = None

    def _try_list(candidates: list[str]):
        nonlocal last_err
        for model in candidates:
            if model in tried:
                continue
            tried.append(model)
            try:
                if kind == "new":
                    kwargs = {"model": model, "contents": [PROMPT, prepared]}
                    if cfg is not None:
                        try:
                            resp = client.models.generate_content(config=cfg, **kwargs)
                        except Exception as cfg_err:
                            # บางรุ่นไม่รองรับ thinking_config -> ลองแบบไม่ใส่ config
                            if "thinking" in str(cfg_err).lower() or "invalid" in str(cfg_err).lower():
                                resp = client.models.generate_content(**kwargs)
                            else:
                                raise
                    else:
                        resp = client.models.generate_content(**kwargs)
                else:
                    resp = client.GenerativeModel(model).generate_content([PROMPT, prepared])
                _MODEL_CACHE[key[:12]] = model
                st.session_state["_gemini_working_model"] = model
                return (getattr(resp, "text", "") or "").strip()
            except Exception as e:
                if _is_auth_error(e):
                    raise RuntimeError(_friendly_error(e))
                last_err = e
                continue
        return None

    res = _try_list(models)
    if res is not None:
        return res

    # ถ้ารุ่นเริ่มต้นหาไม่เจอ (404) ให้ดึงรายชื่อรุ่นที่เปิดใช้จริงจาก API มาลองอัตโนมัติ
    discovered = _discover_models(kind, client)
    if discovered:
        res = _try_list(discovered)
        if res is not None:
            return res

    raise RuntimeError(_friendly_error(last_err or RuntimeError("ไม่ทราบสาเหตุ"), tried))


def parse_amount(text: str):
    if text is None:
        return None
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        v = float(text)
        return round(v, 2) if v > 0 else None
    s = str(text).strip()
    if not s or "NONE" in s.upper():
        return None
    m = re.search(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        v = float(m.group(0).replace(",", ""))
        return round(v, 2) if v > 0 else None
    except ValueError:
        return None


def _clean_ref(val) -> str:
    if not val:
        return ""
    s = re.sub(r"[^A-Za-z0-9]", "", str(val)).upper()
    return s if len(s) >= 6 else ""


def _clean_name(val) -> str:
    if not val:
        return ""
    s = re.sub(r"\s+", " ", str(val)).strip()
    if s.lower() in ("null", "none", "n/a", "-"):
        return ""
    return s[:80]


def _normalize_dt(date_val, time_val) -> str | None:
    if not date_val:
        return None
    ds = str(date_val).strip()
    m = re.match(r"^(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})", ds)
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if y > 2400:
        y -= 543
    hh, mm = 0, 0
    if time_val:
        tm = re.search(r"(\d{1,2}):(\d{2})", str(time_val))
        if tm:
            hh, mm = int(tm.group(1)), int(tm.group(2))
            if not (0 <= hh <= 23 and 0 <= mm <= 59):
                hh, mm = 0, 0
    try:
        return datetime(y, mo, d, hh, mm).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return None


def parse_slip_json(text: str, file_hash_val: str = "") -> SlipInfo:
    """แปลงผลลัพธ์ JSON จาก Gemini เป็น SlipInfo (fallback เป็นอ่านเฉพาะยอดเงินถ้าไม่ใช่ JSON)"""
    raw = (text or "").strip()
    raw_clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE).strip()

    data = None
    try:
        obj = json.loads(raw_clean)
        if isinstance(obj, dict):
            data = obj
    except Exception:
        m = re.search(r"\{.*\}", raw_clean, flags=re.DOTALL)
        if m:
            try:
                obj = json.loads(m.group(0))
                if isinstance(obj, dict):
                    data = obj
            except Exception:
                data = None

    if data is None:
        amt = parse_amount(raw_clean)
        return SlipInfo(
            amount=amt,
            hash=file_hash_val,
            error=None if amt else "AI อ่านข้อมูลสลิปไม่ได้ กรุณากรอกเอง",
        )

    amt = parse_amount(data.get("amount"))
    dt_str = _normalize_dt(data.get("date"), data.get("time"))
    ref = _clean_ref(data.get("ref"))
    sender = _clean_name(data.get("sender"))
    receiver = _clean_name(data.get("receiver"))
    err = None if (amt or dt_str or ref) else "AI อ่านสลิปไม่ได้ กรุณากรอกเอง"
    return SlipInfo(
        amount=amt,
        dt_str=dt_str,
        ref=ref,
        sender=sender,
        receiver=receiver,
        hash=file_hash_val,
        error=err,
    )


def file_bytes(file) -> bytes:
    if hasattr(file, "getvalue"):
        return file.getvalue()
    if hasattr(file, "seek"):
        file.seek(0)
    return file.read()


def file_hash(file) -> str:
    return hashlib.md5(file_bytes(file)).hexdigest()


def read_slip(file) -> SlipInfo:
    """อ่านข้อมูลสลิปครบ (amount, dt_str, ref, sender, receiver, hash) — cache ตาม hash ของไฟล์"""
    h = file_hash(file)
    cache = st.session_state.setdefault("_slip_info_cache", {})
    if h in cache:
        return cache[h]
    if not is_ready():
        return SlipInfo(hash=h, error="ยังไม่ได้ตั้งค่า GEMINI_API_KEY")
    try:
        img = Image.open(io.BytesIO(file_bytes(file)))
        img.load()
        info = parse_slip_json(_ask(img), file_hash_val=h)
    except Exception as e:
        # เก็บ error ไว้ด้วย เพื่อไม่ให้ยิง API ซ้ำทุกครั้งที่หน้า rerun (กดปุ่ม 'อ่านใหม่' เพื่อลองอีกครั้ง)
        info = SlipInfo(hash=h, error=str(e))
    cache[h] = info
    return info


def read_amount(file):
    """คงฟังก์ชันเดิมไว้เพื่อความเข้ากันได้: คืนค่า (ยอดเงิน หรือ None, ข้อความ error หรือ None)"""
    info = read_slip(file)
    return (info.amount, info.error)


def forget(file):
    """ลบผล cache ของไฟล์นี้ (ใช้กับปุ่ม 'อ่านใหม่')"""
    h = file_hash(file)
    st.session_state.get("_slip_info_cache", {}).pop(h, None)
    st.session_state.get("_slip_cache", {}).pop(h, None)


# ------------------------------------------------------------
# ระบบ token / กันลงสลิปซ้ำ
# ------------------------------------------------------------
def build_slip_tokens(infos: list[SlipInfo], existing: str = "") -> str:
    """รวมเลขอ้างอิงและ hash สั้นของสลิปเป็นข้อความคั่นด้วย '|' เก็บในคอลัมน์ 'รหัสสลิป'"""
    tokens = []
    seen = set()

    def add(tok: str):
        tok = tok.strip()
        if tok and tok not in seen:
            seen.add(tok)
            tokens.append(tok)

    if existing:
        for t in str(existing).split("|"):
            add(t)
    for info in infos:
        if not info:
            continue
        if info.ref:
            add(f"ref:{info.ref}")
        if info.short_hash:
            add(f"h:{info.short_hash}")
    return "|".join(tokens)


def parse_slip_tokens(raw: str) -> tuple[set[str], set[str]]:
    refs, hashes = set(), set()
    if not raw or str(raw).strip().lower() == "nan":
        return refs, hashes
    for part in str(raw).split("|"):
        p = part.strip()
        if p.startswith("ref:") and len(p) > 4:
            refs.add(p[4:].upper())
        elif p.startswith("h:") and len(p) > 2:
            hashes.add(p[2:].lower())
    return refs, hashes


def find_duplicates(df: pd.DataFrame, infos: list[SlipInfo], exclude_row_id: int | None = None) -> list[dict]:
    """ตรวจว่ามีสลิปใดที่ ref หรือ hash ตรงกับแถวที่มีอยู่แล้วใน DataFrame"""
    if df is None or df.empty or "รหัสสลิป" not in df.columns or not infos:
        return []
    targets = [i for i in infos if i and (i.ref or i.short_hash)]
    if not targets:
        return []

    matches = []
    seen_ids = set()
    for _, row in df.iterrows():
        rid = int(row.get("ID", 0) or 0)
        if exclude_row_id is not None and rid == exclude_row_id:
            continue
        row_refs, row_hashes = parse_slip_tokens(row.get("รหัสสลิป", ""))
        if not row_refs and not row_hashes:
            continue
        reasons = []
        for info in targets:
            if info.ref and info.ref in row_refs:
                reasons.append(f"เลขอ้างอิง {info.ref}")
            elif info.short_hash and info.short_hash in row_hashes:
                reasons.append("ไฟล์รูปเดิม")
        if reasons and rid not in seen_ids:
            seen_ids.add(rid)
            matches.append({
                "id": rid,
                "date": str(row.get("วันที่", "")),
                "service": str(row.get("ประเภท", "")),
                "game": str(row.get("เกม", "")),
                "income": float(row.get("ยอดเข้า", 0) or 0),
                "note": str(row.get("รายละเอียด", "")),
                "reason": ", ".join(dict.fromkeys(reasons)),
            })
    return matches
