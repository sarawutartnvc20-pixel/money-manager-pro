"""
logic.py — ตรรกะคำนวณล้วน ๆ (ไม่พึ่ง Streamlit) เพื่อให้ทดสอบได้ง่าย
- เรทค่ากลางแบบขั้นบันได + โหมด "ยอดรวมค่ากลางแล้ว / ยังไม่รวม"
- คำนวณยอดออก/กำไร จากสลิปจริง
- แปลงวันที่จาก Google Sheets ให้ถูกต้อง + สรุปรายวัน/รายเดือน
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo

import pandas as pd

# ------------------------------------------------------------
# ค่าคงที่
# ------------------------------------------------------------
TZ = ZoneInfo("Asia/Bangkok")

YOK_FEE = 40.0               # ค่าโยกเฟส/โยกเมล FC Mobile (ไม่รวมค่ากลาง)
WALLET_FEE = 10.0            # ค่าโอนวอเลท
NO_NOTE_FEE = 5.0            # ลืมเขียนโน๊ต
LOYAL_DISCOUNT = 20.0        # ส่วนลดค่ากลางให้ลูกค้าเก่า (ติ๊กแล้วหักจากค่ากลางทันที เช่น 60 -> 40)
TOPUP_EXTRAS = ("nonote",)   # ค่าบริการเสริมที่ลูกค้าโอนเพิ่มแยกจากยอดหลัก -> บวกเข้ายอดเข้า+กำไร
INF = float("inf")
RATES_FILE = Path(__file__).resolve().parent / "office_data" / "rates.json"


@dataclass(frozen=True)
class Game:
    """เรทค่ากลางและค่าบริการเสริมของแต่ละเกม — เพิ่มเกมใหม่แค่เพิ่มในดิก GAMES ด้านล่าง"""
    name: str
    icon: str
    color: str
    tiers: tuple                 # ((ยอดไอดีสูงสุดของขั้น, ค่ากลาง), ...)  ขั้นสุดท้ายใส่ INF ได้
    percent: float | None = None  # ถ้ายอดเกินขั้นสุดท้ายให้คิดเป็น % (ใช้เมื่อขั้นสุดท้ายไม่ใช่ INF)
    extras: tuple = ()           # ((key, ป้ายชื่อ, จำนวนเงิน), ...) ติ๊กเพิ่มได้ ไม่รวมค่ากลาง (รับกลางไอดี)
    exchange_rates: tuple = ()   # เรทค่าแลกไอดี เช่น (60, 200)
    exchange_extras: tuple = ()  # ค่าบริการเสริมของการแลกไอดี


GAMES: dict[str, Game] = {
    "FC Mobile": Game(
        "FC Mobile", "⚽", "#2a78d6",
        tiers=((1490, 60), (2490, 80), (3990, 100), (5990, 120), (7990, 140), (9999, 160)),
        percent=0.02,   # 10,000 ขึ้นไป คิด 2%
        extras=(("yok", "🔄 โยกเฟส/โยกเมล", YOK_FEE), ("wallet", "👛 โอนวอเลท", 10.0), ("nonote", "✍️ ลืมเขียนโน๊ต", NO_NOTE_FEE)),
        exchange_rates=(60, 200),
        exchange_extras=(("yok", "🔄 โยกเฟส/โยกเมล", YOK_FEE), ("wallet", "👛 โอนวอเลท", 10.0), ("nonote", "✍️ ลืมเขียนโน๊ต", NO_NOTE_FEE)),
    ),
    "eFootball": Game(
        "eFootball", "🎮", "#e8590c",
        tiers=((600, 20), (1200, 30), (1999, 40), (INF, 50)),
        extras=(("wallet", "👛 โอนวอเลท", 10.0), ("nonote", "✍️ ลืมเขียนโน๊ต", NO_NOTE_FEE)),
        exchange_rates=(50,),
        exchange_extras=(("nonote", "✍️ ลืมเขียนโน๊ต", NO_NOTE_FEE),),
    ),
}
DEFAULT_GAME = "FC Mobile"      # รายการเก่าที่ยังไม่มีชื่อเกมในชีท นับเป็นเกมนี้
FEE_TIERS = GAMES[DEFAULT_GAME].tiers
PERCENT_RATE = GAMES[DEFAULT_GAME].percent


def _serialize_game(g: Game) -> dict:
    return {
        "name": g.name,
        "icon": g.icon,
        "color": g.color,
        "tiers": [
            {"max": None if lim == INF else float(lim), "fee": float(fee)}
            for lim, fee in g.tiers
        ],
        "percent": None if not g.percent else float(g.percent),
        "extras": [
            {"key": k, "label": lbl, "amount": float(amt)}
            for k, lbl, amt in g.extras
        ],
        "exchange_rates": [float(r) for r in g.exchange_rates],
        "exchange_extras": [
            {"key": k, "label": lbl, "amount": float(amt)}
            for k, lbl, amt in g.exchange_extras
        ],
    }


_DEFAULT_RATES_SNAPSHOT: dict = {
    "loyal_discount": float(LOYAL_DISCOUNT),
    "topup_extras": list(TOPUP_EXTRAS),
    "games": {name: _serialize_game(g) for name, g in GAMES.items()},
}


def get_rates_dict() -> dict:
    """ส่งออกตารางเรทกลางปัจจุบันเป็น JSON-friendly dict สำหรับแสดง/แก้ไขบนหน้าเว็บ"""
    return {
        "loyal_discount": float(LOYAL_DISCOUNT),
        "topup_extras": list(TOPUP_EXTRAS),
        "games": {name: _serialize_game(g) for name, g in GAMES.items()},
    }


def apply_rates_dict(data: dict) -> dict:
    """นำตารางเรทกลางจาก dict มาปรับใช้ทันที (มีผลกับ GAMES / LOYAL_DISCOUNT / TOPUP_EXTRAS)"""
    global LOYAL_DISCOUNT, TOPUP_EXTRAS, FEE_TIERS, PERCENT_RATE
    if not isinstance(data, dict):
        raise ValueError("รูปแบบข้อมูลเรทกลางไม่ถูกต้อง")

    if "loyal_discount" in data and data["loyal_discount"] is not None:
        ld = float(data["loyal_discount"])
        if ld < 0:
            raise ValueError("ส่วนลดลูกค้าเก่าต้องไม่ติดลบ")
        LOYAL_DISCOUNT = ld

    if "topup_extras" in data and isinstance(data["topup_extras"], list):
        clean_topup = [str(k).strip() for k in data["topup_extras"] if str(k).strip()]
        TOPUP_EXTRAS = tuple(dict.fromkeys(clean_topup))

    games_in = data.get("games")
    if isinstance(games_in, dict):
        new_games: dict[str, Game] = {}
        for gname, gcfg in games_in.items():
            if not isinstance(gcfg, dict):
                continue
            prev = GAMES.get(gname)
            icon = str(gcfg.get("icon") or (prev.icon if prev else "🎮"))
            color = str(gcfg.get("color") or (prev.color if prev else "#2a78d6"))

            raw_tiers = gcfg.get("tiers") or []
            parsed_tiers = []
            for t in raw_tiers:
                if not isinstance(t, dict):
                    continue
                mx = t.get("max")
                lim = INF if (mx is None or str(mx).strip() in ("", "∞", "inf", "INF")) else float(mx)
                fee = float(t.get("fee", 0) or 0)
                if fee < 0:
                    raise ValueError(f"ค่ากลางของ {gname} ต้องไม่ติดลบ")
                parsed_tiers.append((lim, fee))
            if not parsed_tiers:
                raise ValueError(f"เกม {gname} ต้องมีขั้นเรทอย่างน้อย 1 ขั้น")
            parsed_tiers.sort(key=lambda x: x[0])

            pct_raw = gcfg.get("percent")
            pct = None
            if pct_raw not in (None, "", 0, "0"):
                pct_val = float(pct_raw)
                pct = pct_val if pct_val > 0 else None

            def _parse_extras(raw_list):
                out = []
                seen_k = set()
                for idx, ex in enumerate(raw_list or [], start=1):
                    if not isinstance(ex, dict):
                        continue
                    lbl = str(ex.get("label", "") or "").strip()
                    if not lbl:
                        continue
                    amt = float(ex.get("amount", 0) or 0)
                    if amt < 0:
                        raise ValueError(f"ราคาบริการเสริม '{lbl}' ต้องไม่ติดลบ")
                    key = re.sub(r"[^a-zA-Z0-9_]", "", str(ex.get("key", "") or "").strip().lower())
                    if not key:
                        key = f"extra_{idx}"
                    base_k = key
                    n = 2
                    while key in seen_k:
                        key = f"{base_k}_{n}"
                        n += 1
                    seen_k.add(key)
                    out.append((key, lbl, amt))
                return tuple(out)

            extras = _parse_extras(gcfg.get("extras"))
            ex_extras = _parse_extras(gcfg.get("exchange_extras"))
            raw_ex_rates = gcfg.get("exchange_rates") or []
            ex_rates = tuple(float(r) for r in raw_ex_rates if r not in (None, "") and float(r) >= 0)
            if not ex_rates and prev:
                ex_rates = prev.exchange_rates

            new_games[gname] = Game(
                name=gname,
                icon=icon,
                color=color,
                tiers=tuple(parsed_tiers),
                percent=pct,
                extras=extras,
                exchange_rates=ex_rates,
                exchange_extras=ex_extras,
            )

        if new_games:
            GAMES.clear()
            GAMES.update(new_games)
            dg = DEFAULT_GAME if DEFAULT_GAME in GAMES else next(iter(GAMES))
            FEE_TIERS = GAMES[dg].tiers
            PERCENT_RATE = GAMES[dg].percent

    return get_rates_dict()


def save_rates_dict(data: dict) -> dict:
    """บันทึกตารางเรทกลางลง office_data/rates.json และปรับใช้ทันที"""
    applied = apply_rates_dict(data)
    RATES_FILE.parent.mkdir(parents=True, exist_ok=True)
    RATES_FILE.write_text(json.dumps(applied, ensure_ascii=False, indent=2), encoding="utf-8")
    return applied


def reset_rates_to_default() -> dict:
    """คืนค่าตารางเรทกลางกลับเป็นค่าเริ่มต้น"""
    applied = apply_rates_dict(copy.deepcopy(_DEFAULT_RATES_SNAPSHOT))
    if RATES_FILE.exists():
        RATES_FILE.unlink()
    return applied


def load_rates_if_present() -> None:
    if not RATES_FILE.exists():
        return
    try:
        raw = json.loads(RATES_FILE.read_text(encoding="utf-8"))
        apply_rates_dict(raw)
    except Exception:
        pass


load_rates_if_present()

SERVICES = ["รับกลางไอดี", "การแลกไอดี", "เช่าจอดูบอล", "คิวเล่นเกม GTA VI"]

TH_MONTHS = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.",
             "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
TH_MONTHS_FULL = ["มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน",
                  "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"]
TH_WEEKDAYS = ["จ.", "อ.", "พ.", "พฤ.", "ศ.", "ส.", "อา."]


def now_th() -> datetime:
    """เวลาปัจจุบันตามเวลาไทย (ไม่ติด tzinfo) — เซิร์ฟเวอร์ Streamlit Cloud ใช้ UTC"""
    return datetime.now(TZ).replace(tzinfo=None)


def today_th() -> date:
    return now_th().date()


# ------------------------------------------------------------
# ค่ากลาง
# ------------------------------------------------------------
def tier_fee(price: float, game: str = DEFAULT_GAME) -> float:
    """ค่ากลางตามตารางเรทของเกม โดยเทียบจาก 'ยอดไอดี' (price)"""
    g = GAMES[game]
    for limit, fee in g.tiers:
        if price <= limit:
            return float(fee)
    if g.percent:
        return round(price * g.percent, 2)
    return float(g.tiers[-1][1])


@dataclass
class FeeResult:
    base_fee: float            # ค่ากลางที่คิดจริง (หลังหักส่วนลดแล้ว)
    price: float               # ยอดที่ใช้เทียบเรท (ยอดไอดี)
    ambiguous: bool = False    # ยอดตกช่วงคาบเกี่ยวระหว่าง 2 เรท
    alt_fee: float | None = None
    warning: str = ""
    list_fee: float = 0.0      # ค่ากลางตามตารางเรท (ก่อนหักส่วนลด)
    discount: float = 0.0      # ส่วนลดที่หักจริง


def _charged(fee: float, discount: float) -> float:
    """ค่ากลางที่เก็บจริง = ค่ากลางตามเรท - ส่วนลด (ไม่ติดลบ)"""
    return max(float(fee) - float(discount or 0), 0.0)


def calc_middleman_fee(amount: float, extras: float = 0.0, includes_fee: bool = False,
                       game: str = DEFAULT_GAME, discount: float = 0.0) -> FeeResult:
    """
    includes_fee=False  (ยอดยังไม่รวมค่ากลาง)  -> เทียบเรทจากยอดที่โอนมาตรง ๆ
                         เช่น FC Mobile โอน 1491 -> เรท 80
    includes_fee=True   (ยอดรวมค่ากลางแล้ว)   -> หักค่ากลาง (และค่าบริการเสริม) ออกก่อนแล้วค่อยเทียบเรท
                         เช่น FC Mobile โอน 1500 -> 1500-60 = 1440 ยังไม่เกิน 1490 -> เรท 60
    discount            -> ส่วนลดลูกค้าเก่า หักจากค่ากลางที่เรทกำหนด (เช่น เรท 60 ลด 20 = เก็บ 40)
                           ยอดไอดี = ยอดโอน - ค่ากลางที่เก็บจริง จึงยังเทียบเรทจากยอดไอดีจริงได้ถูกต้อง
    """
    g = GAMES[game]
    amount = float(amount or 0)
    d = float(discount or 0)

    def done(rate_fee, price, **kw):
        return FeeResult(_charged(rate_fee, d), price, list_fee=float(rate_fee),
                         discount=float(rate_fee) - _charged(rate_fee, d), **kw)

    if not includes_fee:
        t = tier_fee(amount, game)
        return done(t, amount)

    net = amount - float(extras or 0)
    lowest = float(g.tiers[0][1])
    if net <= _charged(lowest, d):
        return done(lowest, max(net - _charged(lowest, d), 0.0),
                    warning="ยอดโอนน้อยกว่าค่ากลางขั้นต่ำ ตรวจสอบยอดอีกครั้ง")

    # 1) หาเรทที่ "ลงตัว" : ค่ากลางตามเรท f ที่ทำให้ tier(net - (f - ส่วนลด)) == f
    for _, fee in g.tiers:
        price = net - _charged(fee, d)
        if tier_fee(price, game) == fee:
            return done(fee, price)
    if g.percent:
        price = (net + d) / (1 + g.percent)
        if price > g.tiers[-1][0]:
            list_fee = round(price * g.percent, 2)
            return done(list_fee, round(net - _charged(list_fee, d), 2))

    # 2) ยอดตกช่วงคาบเกี่ยว (เช่น FC Mobile 1,551–1,569) : ใช้เรทที่สูงกว่าเพื่อไม่ให้ร้านคิดขาด
    #    และแจ้งเตือนให้เช็กกับลูกค้า
    prev = None
    for _, fee in g.tiers:
        if tier_fee(net - _charged(fee, d), game) <= fee:
            return done(fee, net - _charged(fee, d), ambiguous=True, alt_fee=prev,
                        warning="ยอดอยู่ช่วงคาบเกี่ยวระหว่าง 2 เรท ระบบเลือกเรทที่สูงกว่า")
        prev = float(fee)
    list_fee = round((net + d) * g.percent / (1 + g.percent), 2) if g.percent else float(g.tiers[-1][1])
    return done(list_fee, round(net - _charged(list_fee, d), 2), ambiguous=True, alt_fee=prev,
                warning="ยอดอยู่ช่วงคาบเกี่ยวระหว่างเรท ตรวจสอบกับลูกค้า")


@dataclass
class Calc:
    income: float
    expense: float
    profit: float
    base_fee: float = 0.0
    extra_fee: float = 0.0
    expected_profit: float = 0.0
    expected_expense: float = 0.0
    from_slip: bool = False       # ยอดออกมาจากสลิป/กรอกจริง
    diff: float | None = None     # กำไรจริง - กำไรที่ควรได้
    fee: FeeResult | None = None
    other_mode_profit: float | None = None   # กำไรถ้าคิดอีกโหมด (ไว้ช่วยแนะนำ)
    discount: float = 0.0         # ส่วนลดลูกค้าเก่าที่หักจากค่ากลางจริง
    notes: list[str] = field(default_factory=list)


def extras_of(is_yok: bool, is_no_note: bool) -> float:
    return (YOK_FEE if is_yok else 0.0) + (NO_NOTE_FEE if is_no_note else 0.0)


def calc_topup(extras_def: tuple, selected_keys, in_amounts: list[float] | tuple[float, ...] = ()) -> float:
    """คำนวณยอดบริการเสริมที่ต้องบวกเพิ่มนอกเหนือจากยอดเงินเข้า (เช่น +5 ลืมเขียนโน๊ต)
    ถ้ามีสลิปเข้าหลายใบ และมีใบที่ยอดตรงกับค่าบริการเสริมนั้นอยู่แล้ว (เช่น [660, 5])
    แปลว่ารวมอยู่ในยอดเงินเข้าแล้ว -> ไม่บวกซ้ำ"""
    amts = [float(a) for a in in_amounts if a]
    total = 0.0
    for xk, _, xa in extras_def:
        if xk in selected_keys and xk in TOPUP_EXTRAS:
            if len(amts) >= 2 and any(abs(a - float(xa)) < 0.01 for a in amts):
                continue
            total += float(xa)
    return total


def match_extras_combo(extras_def: tuple, selected_keys, target_diff: float) -> list[tuple[str, str, float]]:
    """หาชุดค่าบริการเสริม (1 ตัวหรือหลายตัวรวมกัน) ที่ผลรวมตรงกับ target_diff พอดี
    เช่น FC Mobile (+5, +10, +40) จับคู่ได้ทั้ง 5, 10, 15, 40, 45, 50, 55 โดยไม่ชนกัน"""
    if target_diff is None or target_diff <= 0:
        return []
    avail = [(xk, xl, float(xa)) for xk, xl, xa in extras_def if xk not in selected_keys and float(xa) > 0]
    if not avail:
        return []
    # ค้นหาตั้งแต่ชุดขนาดเล็ก (1 ตัว -> 2 ตัว -> 3 ตัว) และเลือกเฉพาะคำตอบที่ชัดเจนไม่กำกวม
    n = len(avail)
    for size in range(1, n + 1):
        hits = []
        # iterative combination via bitmask filtered by popcount
        for mask in range(1, 1 << n):
            if mask.bit_count() != size:
                continue
            combo = [avail[i] for i in range(n) if mask & (1 << i)]
            if abs(sum(x[2] for x in combo) - float(target_diff)) < 0.01:
                hits.append(combo)
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            return []
    return []


def compute_middleman(income: float, extras: float, includes_fee: bool,
                      actual_out: float | None = None, game: str = DEFAULT_GAME,
                      topup: float = 0.0, discount: float = 0.0) -> Calc:
    """extras = ผลรวมค่าบริการเสริมที่ติ๊กไว้ (โยก/โน๊ต/วอเลท ฯลฯ)
    topup  = ส่วนของ extras ที่ลูกค้า "โอนเพิ่มแยกต่างหาก" นอกเหนือจากยอดเงินเข้าที่กรอก
             (เช่น ลืมเขียนโน๊ต -> ลูกค้าโอนมาเพิ่ม 5 บาท) จะถูกบวกเข้าทั้งยอดเข้าและกำไร
    discount = ส่วนลดลูกค้าเก่า (เช่น 20) หักจากค่ากลางทันที ส่วนค่าบริการเสริมไม่ถูกลด
    """
    topup = min(float(topup or 0), float(extras or 0))
    in_slip = float(extras or 0) - topup          # extras ที่อยู่ในยอดเงินเข้าที่กรอกอยู่แล้ว
    total_income = float(income or 0) + topup     # ยอดเข้ารวมที่ร้านได้รับจริง

    fr = calc_middleman_fee(income, in_slip, includes_fee, game, discount)
    expected_profit = fr.base_fee + extras
    expected_expense = max(0.0, total_income - expected_profit)

    other = calc_middleman_fee(income, in_slip, not includes_fee, game, discount)
    other_profit = other.base_fee + extras

    c = Calc(income=total_income, expense=expected_expense, profit=expected_profit,
             base_fee=fr.base_fee, extra_fee=extras,
             expected_profit=expected_profit, expected_expense=expected_expense,
             fee=fr, other_mode_profit=other_profit, discount=fr.discount)
    if actual_out is not None and actual_out > 0:
        c.from_slip = True
        c.expense = float(actual_out)
        c.profit = round(total_income - actual_out, 2)
        c.diff = round(c.profit - expected_profit, 2)
    return c


def compute_exchange(rate: float, extras: float, actual_out: float | None = None) -> Calc:
    """การแลกไอดี: รายรับ = เรทค่าแลก + ค่าบริการเสริม"""
    income = float(rate) + float(extras or 0)
    out = float(actual_out or 0)
    return Calc(income=income, expense=out, profit=round(income - out, 2),
                base_fee=float(rate), extra_fee=float(extras or 0),
                expected_profit=income, expected_expense=0.0, from_slip=out > 0)


def compute_rental(income: float) -> Calc:
    return Calc(income=income, expense=0.0, profit=income, expected_profit=income)


# ------------------------------------------------------------
# วันที่
# ------------------------------------------------------------
_DMY = re.compile(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})(?:[ ,T]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?")
_YMD = re.compile(r"^(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})(?:[ T]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?")


def _fix_be(y: int) -> int:
    return y - 543 if y > 2400 else y


def parse_sheet_datetime(val) -> pd.Timestamp:
    """รองรับ: '2026-10-15 04:55', '15/10/2026 4:55:00', ปี พ.ศ., และเลข serial ของ Google Sheets"""
    if val is None:
        return pd.NaT
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        if pd.isna(val):
            return pd.NaT
        if 20000 < float(val) < 80000:
            return pd.Timestamp(datetime(1899, 12, 30) + timedelta(days=float(val))).round("min")
        return pd.NaT
    s = str(val).strip()
    if not s:
        return pd.NaT
    try:
        f = float(s)
        if 20000 < f < 80000:
            return parse_sheet_datetime(f)
    except ValueError:
        pass
    m = _YMD.match(s)
    if m:
        y, mo, d, hh, mm, ss = m.groups()
        try:
            return pd.Timestamp(_fix_be(int(y)), int(mo), int(d), int(hh or 0), int(mm or 0), int(ss or 0))
        except ValueError:
            return pd.NaT
    m = _DMY.match(s)
    if m:
        d, mo, y, hh, mm, ss = m.groups()
        try:
            return pd.Timestamp(_fix_be(int(y)), int(mo), int(d), int(hh or 0), int(mm or 0), int(ss or 0))
        except ValueError:
            return pd.NaT
    ts = pd.to_datetime(s, errors="coerce", dayfirst=True)
    if pd.notna(ts) and ts.year > 2400:
        ts = ts.replace(year=ts.year - 543)
    return ts


def with_dates(df: pd.DataFrame) -> pd.DataFrame:
    """เพิ่มคอลัมน์ dt / day / year / month ให้ DataFrame"""
    out = df.copy()
    out["dt"] = pd.to_datetime(out["วันที่"].map(parse_sheet_datetime), errors="coerce")
    # ทำให้คอลัมน์วันที่เป็นรูปแบบเดียวกันทั้งหมด (เช่น ตอนดาวน์โหลด CSV)
    out["วันที่"] = [
        ts.strftime("%Y-%m-%d %H:%M") if pd.notna(ts) else ("" if raw is None else str(raw))
        for ts, raw in zip(out["dt"], out["วันที่"])
    ]
    if "เกม" not in out.columns:
        out["เกม"] = ""
    # รับกลางไอดี/แลกไอดีที่ยังไม่มีชื่อเกม (รายการเก่า) นับเป็น FC Mobile
    out["เกม"] = [
        (g if g in GAMES else DEFAULT_GAME) if t in GAME_SERVICES else (g if g in GAMES else "")
        for t, g in zip(out["ประเภท"], out["เกม"])
    ]
    out["cat"] = [category_of(t, g) for t, g in zip(out["ประเภท"], out["เกม"])]
    out["day"] = out["dt"].dt.date
    out["year"] = out["dt"].dt.year
    out["month"] = out["dt"].dt.month
    return out


GAME_SERVICES = ("รับกลางไอดี", "การแลกไอดี")     # บริการที่แยกตามเกม
EX_PREFIX = "แลก · "
CATEGORIES = list(GAMES) + [EX_PREFIX + g for g in GAMES] + ["เช่าจอดูบอล", "คิวเล่นเกม GTA VI"]


def category_of(service: str, game: str) -> str:
    """รหัสหมวดสำหรับจัดกลุ่ม: รับกลาง -> ชื่อเกม, แลกไอดี -> 'แลก · ชื่อเกม', อื่น ๆ -> ชื่อบริการ"""
    if service == "รับกลางไอดี":
        return game
    if service == "การแลกไอดี":
        return EX_PREFIX + game
    return service


def category_label(cat: str) -> str:
    if cat in GAMES:
        return f"💎 รับกลาง · {cat}"
    if cat.startswith(EX_PREFIX):
        return f"🔄 แลกไอดี · {cat[len(EX_PREFIX):]}"
    return {"เช่าจอดูบอล": "⚽ เช่าจอดูบอล", "คิวเล่นเกม GTA VI": "🚗 คิวเล่นเกม GTA VI"}.get(cat, f"• {cat}" if cat else "• อื่น ๆ")


EX_COLORS = {"FC Mobile": "#6250d6", "eFootball": "#c2255c"}


def category_color(cat: str) -> str:
    if cat in GAMES:
        return GAMES[cat].color
    if cat.startswith(EX_PREFIX):
        return EX_COLORS.get(cat[len(EX_PREFIX):], "#6250d6")
    return {"เช่าจอดูบอล": "#1baf7a", "คิวเล่นเกม GTA VI": "#e64980"}.get(cat, "#94a3b8")


def th_date(d: date, weekday: bool = True, full_month: bool = False) -> str:
    m = (TH_MONTHS_FULL if full_month else TH_MONTHS)[d.month - 1]
    s = f"{d.day} {m} {d.year + 543}"
    return f"{TH_WEEKDAYS[d.weekday()]} {s}" if weekday else s


def th_month(year: int, month: int, full: bool = True) -> str:
    return f"{(TH_MONTHS_FULL if full else TH_MONTHS)[month - 1]} {year + 543}"


def format_ago(dt_val, now_dt: datetime | None = None) -> str:
    """ข้อความเวลาแบบสั้นภาษาไทย เช่น '12 นาทีที่แล้ว', '3 ชม.ที่แล้ว', '2 วันที่แล้ว'"""
    if dt_val is None or pd.isna(dt_val):
        return ""
    if now_dt is None:
        now_dt = now_th()
    ts = dt_val.to_pydatetime() if hasattr(dt_val, "to_pydatetime") else dt_val
    diff = now_dt - ts
    secs = int(diff.total_seconds())
    if secs < -60:
        return "ในอนาคต"
    if secs < 60:
        return "เมื่อสักครู่"
    mins = secs // 60
    if mins < 60:
        return f"{mins} นาทีที่แล้ว"
    hours = mins // 60
    if hours < 24:
        return f"{hours} ชม.ที่แล้ว"
    days = hours // 24
    return f"{days} วันที่แล้ว"


# ------------------------------------------------------------
# สรุปยอด
# ------------------------------------------------------------
def totals(df: pd.DataFrame) -> dict:
    if df is None or df.empty:
        return {"count": 0, "in": 0.0, "out": 0.0, "profit": 0.0}
    return {
        "count": int(len(df)),
        "in": float(df["ยอดเข้า"].sum()),
        "out": float(df["ยอดออก"].sum()),
        "profit": float(df["กำไร"].sum()),
    }


def daily_summary(df: pd.DataFrame) -> pd.DataFrame:
    """สรุปรายวัน (ต้องผ่าน with_dates มาก่อน) เรียงวันล่าสุดก่อน"""
    d = df.dropna(subset=["dt"])
    if d.empty:
        return pd.DataFrame(columns=["day", "count", "in", "out", "profit"])
    g = d.groupby("day").agg(count=("ID", "size"), **{
        "in": ("ยอดเข้า", "sum"), "out": ("ยอดออก", "sum"), "profit": ("กำไร", "sum")})
    return g.reset_index().sort_values("day", ascending=False).reset_index(drop=True)


def monthly_summary(df: pd.DataFrame, year: int) -> pd.DataFrame:
    """สรุป 12 เดือนของปีที่เลือก (เดือนที่ไม่มีรายการ = 0)"""
    d = df.dropna(subset=["dt"])
    d = d[d["year"] == year]
    base = pd.DataFrame({"month": range(1, 13)})
    if d.empty:
        g = pd.DataFrame(columns=["month", "count", "in", "out", "profit"])
    else:
        g = d.groupby("month").agg(count=("ID", "size"), **{
            "in": ("ยอดเข้า", "sum"), "out": ("ยอดออก", "sum"), "profit": ("กำไร", "sum")}).reset_index()
    m = base.merge(g, on="month", how="left").fillna(0)
    m["count"] = m["count"].astype(int)
    for c in ("in", "out", "profit"):
        m[c] = m[c].astype(float)
    m["label"] = m["month"].map(lambda x: TH_MONTHS[x - 1])
    return m
