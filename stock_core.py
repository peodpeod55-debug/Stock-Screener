"""โมดูลกลางสำหรับดึงข้อมูลหุ้น (ใช้ร่วมกันระหว่าง CLI และ Telegram bot)"""
import warnings
warnings.filterwarnings("ignore", category=FutureWarning, module="yfinance")
warnings.filterwarnings("ignore", message=".*Timestamp.utcnow is deprecated.*")

import logging
logging.getLogger("yfinance").setLevel(logging.CRITICAL)

import os
import csv
import json
import time
import random
import datetime
import threading
from zoneinfo import ZoneInfo
import pandas as pd
import yfinance as yf

_BKK = ZoneInfo("Asia/Bangkok")
from curl_cffi import requests as curl_requests
from yfinance.exceptions import YFRateLimitError

# Use a local cache folder next to this script so a corrupt cache can be
# cleared by just deleting the .yf_cache directory.
_CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".yf_cache")
os.makedirs(_CACHE_DIR, exist_ok=True)
try:
    yf.set_tz_cache_location(_CACHE_DIR)
except Exception:
    pass

# shared browser-impersonating session (avoids Yahoo rate-limiter)
_SESSION = curl_requests.Session(impersonate="chrome")

# session/แคชใช้ร่วมกันทุก thread (บอทรันสแกน+lookup พร้อมกันได้)
# → ยิง Yahoo ทีละคำขอผ่าน lock เดียว กันทั้ง race และ rate limit
_FETCH_LOCK = threading.Lock()


def _yf_ticker(symbol: str):
    return yf.Ticker(symbol, session=_SESSION)


def _retry(fn, tries: int = 4, base_delay: float = 1.5):
    """Run fn() with exponential backoff on rate-limit errors."""
    for attempt in range(tries):
        try:
            return fn()
        except YFRateLimitError:
            if attempt == tries - 1:
                raise
            time.sleep(base_delay * (2 ** attempt) + random.uniform(0, 0.5))
        except Exception as e:
            msg = str(e).lower()
            if "rate" in msg or "429" in msg or "too many" in msg:
                if attempt == tries - 1:
                    raise
                time.sleep(base_delay * (2 ** attempt) + random.uniform(0, 0.5))
            else:
                raise


def _pct(base, value):
    """% change from base to value, or None if base is unusable."""
    if base is None or value is None or base == 0:
        return None
    return (value - base) / base * 100


# ── ไฟล์สถานะ JSON: เขียน/อ่านให้ทนไฟดับ ────────────────────────
# ไฟล์สถานะทุกไฟล์ของระบบ (watchlist, คลังวันงบ, chat_ids, ...) ใช้คู่นี้:
# เขียนแบบ atomic กันไฟล์ครึ่งๆ กลางๆ / อ่านเจอไฟล์เสียให้เก็บหลักฐานไว้
# (โมดูลอื่น import ไปใช้ด้วย — อย่าย้ายออกจาก stock_core)

def save_json_atomic(path: str, obj) -> None:
    """เขียน JSON ลง .tmp ก่อนแล้วค่อยสลับแทนที่ (os.replace เป็น atomic
    บน Windows) — ไฟดับ/crash กลางการเขียนจะไม่ทิ้งไฟล์เสีย ของเดิมยังอยู่"""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_json_or_backup(path: str, default):
    """อ่าน JSON — ไฟล์ไม่มี (ครั้งแรก) คืน default เงียบๆ ตามปกติ
    แต่ไฟล์มีแล้ว parse ไม่ได้ = ข้อมูลเสีย: เปลี่ยนชื่อเก็บเป็น .bak
    ให้กู้มือได้ แทนที่จะทับทิ้งเงียบๆ รอบเขียนถัดไป แล้วคืน default"""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception:
        try:
            os.replace(path, path + ".bak")
        except OSError:
            pass
        return default


# ── caches (ลดจำนวน request กัน rate limit) ─────────────────────

# ชื่อบริษัท/สกุลเงินแทบไม่เปลี่ยน → เก็บถาวรในไฟล์ เรียก stock.info
# แค่ครั้งแรกที่เจอ ticker นั้นเท่านั้น
_NAME_CACHE_PATH = os.path.join(_CACHE_DIR, "ticker_names.json")
_NAME_CACHE = load_json_or_backup(_NAME_CACHE_PATH, {})


def _get_name_currency(stock, used_ticker):
    cached = _NAME_CACHE.get(used_ticker)
    if cached:
        return cached["name"], cached["currency"]
    try:
        info = _retry(lambda: stock.info) or {}
    except Exception:
        info = {}
    name = info.get("longName") or info.get("shortName") or used_ticker
    currency = info.get("currency", "THB")
    if info.get("longName") or info.get("shortName"):
        _NAME_CACHE[used_ticker] = {"name": name, "currency": currency}
        try:
            save_json_atomic(_NAME_CACHE_PATH, _NAME_CACHE)
        except Exception:
            pass
    return name, currency


# ผลลัพธ์ทั้งชุดจำไว้ชั่วคราว — ถามหุ้นตัวเดิมซ้ำจะตอบทันทีโดยไม่ยิง Yahoo
# ช่วงตลาดเปิดใช้ 60 วินาที (ให้ราคาตามทันตลาด) นอกเวลาใช้ 3 นาที
_RESULT_CACHE = {}  # normalized input -> (timestamp, data)


def _result_ttl_seconds():
    now = datetime.datetime.now(_BKK)
    if now.weekday() < 5 and datetime.time(10, 0) <= now.time() <= datetime.time(16, 45):
        return 60
    return 180


# ── วันประกาศงบ (จำอัตโนมัติจาก Yahoo + บันทึกเองได้) ──────────

# คลังวันงบคือสินทรัพย์หลักของสแกนโหมดข่าวแจ้งงบ — ไฟล์เสียห้ามทับทิ้งเงียบๆ
_EARN_STORE_PATH = os.path.join(_CACHE_DIR, "earnings_dates.json")
_EARN_STORE = load_json_or_backup(_EARN_STORE_PATH, {})

_EARN_REFRESH_SECONDS = 24 * 3600  # ดึงจาก Yahoo วันละครั้งพอ


def _save_earn_store():
    try:
        save_json_atomic(_EARN_STORE_PATH, _EARN_STORE)
    except Exception:
        pass


def _base_symbol(ticker: str) -> str:
    return ticker.upper().strip().replace(".BK", "")


def set_manual_earnings_date(ticker_input: str, date_obj: datetime.date) -> str:
    """บันทึกวันประกาศงบด้วยมือ (เผื่อ Yahoo ไม่มีหรือวันเลื่อน)"""
    base = _base_symbol(ticker_input)
    entry = _EARN_STORE.setdefault(base, {})
    manual = set(entry.get("manual_dates", []))
    manual.add(date_obj.isoformat())
    entry["manual_dates"] = sorted(manual)
    _save_earn_store()
    _RESULT_CACHE.clear()  # ให้ผลลัพธ์รอบหน้าเห็นวันที่ใหม่ทันที
    return base


def _parse_iso_dates(strings):
    out = []
    for s in strings:
        try:
            out.append(datetime.date.fromisoformat(s))
        except ValueError:
            pass
    return sorted(out)


def symbols_with_recent_earnings(days: int):
    """รายชื่อหุ้นที่คลังวันงบรู้ว่ามีวันงบภายใน days วันล่าสุด → {symbol: date}

    อ่านจากคลังในเครื่องล้วนๆ ไม่ยิงเครือข่าย — ครอบคลุมทั้งวันจากข่าว SET
    (manual), ที่ผู้ใช้บันทึกเองผ่านคำสั่ง "งบ XXX วันที่", และวันจาก Yahoo
    ที่เคยดึงไว้ (auto) — ใช้เป็นแหล่ง candidate ของสแกนโหมดข่าวแจ้งงบ"""
    today = datetime.date.today()
    out = {}
    for sym, entry in _EARN_STORE.items():
        dates = set(entry.get("manual_dates", [])) | set(entry.get("auto_dates", []))
        best = None
        for iso in dates:
            try:
                d = datetime.date.fromisoformat(iso)
            except ValueError:
                continue
            if 0 <= (today - d).days <= days and (best is None or d > best):
                best = d
        if best is not None:
            out[sym] = best
    return out


def upcoming_earnings(days: int = 14):
    """หุ้นที่คลังวันงบรู้ว่ามีวันงบภายใน days วันข้างหน้า → [(symbol, date)]

    อ่านจากคลังในเครื่องล้วนๆ ไม่ยิงเครือข่าย — วัน manual ชนะ auto
    (เหตุผลเดียวกับ next_earnings ใน get_stock_data: บริษัทเลื่อนวันได้)
    เรียงตามวันงบ แล้วตามชื่อ — ใช้ทำ "ปฏิทินงบ" ในบอท"""
    today = datetime.date.today()

    def next_within(entry, key):
        ds = _parse_iso_dates(entry.get(key, []))
        return min((d for d in ds if 0 <= (d - today).days <= days), default=None)

    out = []
    for sym, entry in _EARN_STORE.items():
        best = next_within(entry, "manual_dates") or next_within(entry, "auto_dates")
        if best is not None:
            out.append((sym, best))
    out.sort(key=lambda x: (x[1], x[0]))
    return out


def today_bkk() -> datetime.date:
    """วันที่ปัจจุบันตามเวลาไทย (ใช้แทน date.today() ในโค้ดใหม่ — เครื่อง/VPS อาจตั้ง timezone อื่น)"""
    return datetime.datetime.now(_BKK).date()


def next_earnings_date(ticker_input: str):
    """วันประกาศงบถัดไปจากคลังในเครื่องล้วนๆ — ไม่ยิงเน็ต (ต่างจาก get_stock_data ที่อาจดึง Yahoo)

    วันที่บันทึกเอง/จากข่าว SET (manual) ชนะวันจาก Yahoo (auto) — กติกาเดียวกับ next_earn
    ใน _fetch_stock_data · หุ้นที่ยังไม่เคยถูกดูเลยจะไม่มีในคลัง → None (ให้ผู้เรียกเขียน "ไม่มีข้อมูล")
    ใช้ทำบรรทัด ข.8 ของข้อความ PHASE 0 (คำสั่ง "วิเคราะห์")"""
    entry = _EARN_STORE.get(_base_symbol(ticker_input), {})
    manual = _parse_iso_dates(entry.get("manual_dates", []))
    auto = _parse_iso_dates(entry.get("auto_dates", []))
    today = today_bkk()
    return (min((d for d in manual if d > today), default=None)
            or min((d for d in auto if d > today), default=None))


def _get_earnings_dates(stock, used_ticker):
    """รวมวันงบจาก Yahoo (refresh วันละครั้ง) + ที่บันทึกเอง

    Returns (all_dates, manual_dates) — วันที่บันทึกเองแยกออกมา
    เพราะให้ priority สูงกว่า (กรณีบริษัทเลื่อนวันประกาศ)
    """
    base = _base_symbol(used_ticker)
    entry = _EARN_STORE.setdefault(base, {})
    now = time.time()
    if now - entry.get("fetched", 0) > _EARN_REFRESH_SECONDS:
        try:
            ed = _retry(lambda: stock.get_earnings_dates(limit=8))
            if ed is not None and len(ed.index) > 0:
                entry["auto_dates"] = sorted({ts.date().isoformat() for ts in ed.index})
            entry["fetched"] = now
            _save_earn_store()
        except Exception:
            # ดึงวันงบไม่ได้ ไม่เป็นไร — อย่าให้กระทบการดูราคาหลัก
            entry["fetched"] = now
    manual = _parse_iso_dates(entry.get("manual_dates", []))
    all_dates = sorted(set(_parse_iso_dates(entry.get("auto_dates", []))) | set(manual))
    return all_dates, manual


MARKET_OPEN = datetime.time(10, 0)
MARKET_CLOSE = datetime.time(16, 30)


def reaction_bars(dates, vols, earn_date, filed_at=None):
    """แท่งที่ตลาดตอบรับงบได้ → (ตำแหน่งแท่งที่มีแล้ว, ต้องใช้กี่แท่ง) — มีไม่ครบ = ยังตัดสินไม่ได้

    ยื่นหลังปิดตลาด → วันซื้อขายแรกหลังวันยื่น (แท่งของวันยื่นเกิดก่อนข่าว) · ก่อนเปิด → วันนั้น ·
    ระหว่างวัน หรือไม่รู้เวลา → สองวันซื้อขายแรกนับจากวันงบ ให้ผู้เรียกเลือกวันที่วอลุ่มพุ่งกว่า
    ข้ามแท่งวอลุ่ม 0: Yahoo สร้างแท่งหลอกในวันหยุดบางวัน (16 ธ.ค. 2026)
    """
    needed = 2
    if filed_at is not None:
        earn_date = filed_at.date()
        if filed_at.time() >= MARKET_CLOSE:
            earn_date += datetime.timedelta(days=1)
            needed = 1
        elif filed_at.time() < MARKET_OPEN:
            needed = 1
    traded = [i for i, day in enumerate(dates) if day >= earn_date and vols.iloc[i] > 0]
    return traded[:needed], needed


def _earnings_day_reaction(hist, closes, last_earn, filed_at=None):
    """ปฏิกิริยาราคา "วันที่ตลาดตอบรับงบ" (คำนวณย้อนหลังจากราคา 1 ปี)

    filed_at = เวลายื่นงบ (None = ไม่รู้) — ดู reaction_bars · ยังไม่มีแท่งหลังข่าว = None
    """
    if last_earn is None:
        return None
    dates = list(hist.index.date)
    vols = hist["Volume"]
    bars, _ = reaction_bars(dates, vols, last_earn, filed_at)
    if not bars or bars[0] == 0:
        return None

    def day_metrics(i):
        prev_close = closes.iloc[i - 1]
        prior_vols = vols.iloc[max(0, i - 20):i]
        avg = float(prior_vols.mean()) if len(prior_vols) > 0 else None
        vr = (float(vols.iloc[i]) / avg) if avg else None
        return {
            "date": dates[i],
            "gap_pct": _pct(prev_close, hist["Open"].iloc[i]),
            "change_pct": _pct(prev_close, closes.iloc[i]),
            "vol_ratio": vr,
        }

    return max((day_metrics(i) for i in bars), key=lambda m: m["vol_ratio"] or 0)


def _post_earnings_signals(hist, closes, price, last_earn):
    """สัญญาณติดตามหลังงบ ตามเกณฑ์:
    1) หลังงบทะลุไฮ 3 เดือน (วัดไฮจากช่วง *ก่อน* วันงบ)
    2) ยังทำไฮใหม่ต่อเนื่องอยู่ไหม (ไฮใหม่ล่าสุดกี่วันทำการก่อน)
    3) ไม่หลุด Low สุดก่อนวันงบ (ใช้ Low ต่ำสุด 5 วันทำการก่อนงบ)
    """
    if last_earn is None:
        return None
    dates = list(hist.index.date)
    start = next((i for i, dt in enumerate(dates) if dt >= last_earn), None)
    if start is None or start < 6:
        return None

    highs = hist["High"]
    lows = hist["Low"]

    # (1) ไฮ 3 เดือน (~63 วันทำการ) ก่อนวันงบ + ไฮ 5 วันก่อนงบ
    # (บันไดสองขั้น: ผ่านไฮ 5 วัน = เคลียร์แนวต้านระยะสั้น,
    #  ผ่านไฮ 3 เดือน = breakout เต็มตัว ได้คะแนนสูงกว่า)
    pre3m_high = float(highs.iloc[max(0, start - 63):start].max())
    pre5d_high = float(highs.iloc[start - 5:start].max())
    post_max_close = float(closes.iloc[start:].max())
    broke_pre3m_high = post_max_close > pre3m_high
    broke_pre5d_high = post_max_close > pre5d_high

    # (2) วันล่าสุดที่ราคาทำไฮใหม่หลังงบ (นับเป็นวันทำการย้อนจากวันล่าสุด)
    post_highs = highs.iloc[start:]
    running_max = post_highs.cummax()
    is_new_high = post_highs >= running_max  # วันที่ตั้งไฮใหม่ของช่วงหลังงบ
    last_new_high_pos = int(is_new_high.values.nonzero()[0][-1])
    days_since_new_high = len(post_highs) - 1 - last_new_high_pos

    # (2ข) ความถี่การทำไฮใหม่รายวัน — หุ้นที่ "ไปต่อเรื่อยๆ" ต้องทำ
    # ไฮใหม่ถี่ ไม่ใช่พุ่งวันเดียวแล้วนิ่ง (ไม่นับวันแรกหลังงบ
    # เพราะเป็นไฮใหม่ของช่วงโดยอัตโนมัติเสมอ)
    later = is_new_high.iloc[1:]
    new_high_days = int(later.sum())
    post_days = len(later)
    # ต้องมีข้อมูล ≥5 วันก่อนถึงเริ่มวัด — สัดส่วนช่วง 1-2 วันแรกไม่มีความหมาย
    new_high_ratio = (new_high_days / post_days) if post_days >= 5 else None

    # (2ค) ไฮรายสัปดาห์ยกสูงขึ้นต่อเนื่องกี่สัปดาห์ (นับถอยจากล่าสุด)
    post_dates = dates[start:]
    weekly_highs = []
    cur_key = None
    for d, h in zip(post_dates, post_highs):
        key = d.isocalendar()[:2]  # (ปี, สัปดาห์ ISO)
        if key != cur_key:
            weekly_highs.append(float(h))
            cur_key = key
        elif float(h) > weekly_highs[-1]:
            weekly_highs[-1] = float(h)
    i = len(weekly_highs) - 1
    # สัปดาห์ล่าสุดอาจยังไม่จบ — ถ้ายังไม่ผ่านไฮสัปดาห์ก่อน อย่าเพิ่ง
    # ตัดสตรีค ให้ประเมินจากสัปดาห์ที่จบแล้วแทน
    if i >= 1 and weekly_highs[i] <= weekly_highs[i - 1]:
        i -= 1
    weekly_hh_streak = 0
    while i >= 1 and weekly_highs[i] > weekly_highs[i - 1]:
        weekly_hh_streak += 1
        i -= 1

    # (3) Low สุด 5 วันทำการก่อนวันงบ = แนวรับสำคัญ
    pre_earn_low = float(lows.iloc[start - 5:start].min())
    above_pre_low = price > pre_earn_low

    return {
        "pre3m_high": pre3m_high,
        "broke_pre3m_high": broke_pre3m_high,
        "pre5d_high": pre5d_high,
        "broke_pre5d_high": broke_pre5d_high,
        "days_since_new_high": days_since_new_high,
        "new_high_days": new_high_days,
        "post_days": post_days,
        "new_high_ratio": new_high_ratio,
        "weekly_hh_streak": weekly_hh_streak,
        "weeks_observed": len(weekly_highs),
        "pre_earn_low": pre_earn_low,
        "above_pre_low": above_pre_low,
        "pct_above_pre_low": _pct(pre_earn_low, price),
    }


SCORE_MAX = 15


def signal_score(d):
    """คะแนนสัญญาณหลังงบ 0-15 + ดาว

    น้ำหนักมากสุดคือ "ความต่อเนื่องของการปรับขึ้น" (รวม 6 คะแนน):
    ไฮใหม่ยังสด + ทำไฮใหม่ถี่รายวัน + ไฮรายสัปดาห์ยกสูงขึ้นเรื่อยๆ
    คะแนนกลุ่มนี้ต้อง "พิสูจน์" ด้วยเวลา (ความถี่เริ่มนับเมื่อมีข้อมูล
    ≥5 วันหลังงบ, สตรีครายสัปดาห์ต้องข้ามสัปดาห์) — หุ้นเพิ่งออกงบ
    วันแรกจึงได้สูงสุด 11 (⭐⭐) และ ⭐⭐⭐ (13+) เป็นไปได้เฉพาะ
    หุ้นที่ทะลุไฮ 3 เดือน (3 คะแนน) และทำไฮต่อเนื่องจริงเท่านั้น
    """
    r = d.get("earn_reaction")
    s = d.get("post_signals")
    if r is None or s is None or r["change_pct"] is None:
        return None, ""
    pts = 0
    if r["change_pct"] >= 5:
        pts += 2
    elif r["change_pct"] >= 2.5:
        pts += 1
    if (r["vol_ratio"] or 0) >= 3:
        pts += 2
    elif (r["vol_ratio"] or 0) >= 2:
        pts += 1
    if s["broke_pre5d_high"]:
        pts += 1
    if s["broke_pre3m_high"]:
        pts += 3
    # ── ความต่อเนื่องของการปรับขึ้น (รวม 6) ──
    if s["days_since_new_high"] <= 1:
        pts += 2
    elif s["days_since_new_high"] <= 5:
        pts += 1
    ratio = s.get("new_high_ratio")
    if ratio is not None:
        if ratio >= 0.5:
            pts += 2
        elif ratio >= 0.3:
            pts += 1
    streak = s.get("weekly_hh_streak") or 0
    if streak >= 2:
        pts += 2
    elif streak == 1:
        pts += 1
    if s["above_pre_low"]:
        pts += 1
    if pts >= 13:
        stars = "⭐⭐⭐"
    elif pts >= 9:
        stars = "⭐⭐"
    elif pts >= 5:
        stars = "⭐"
    else:
        stars = ""
    return pts, stars


# ── watchlist (หุ้นที่ติดตามหลังงบออก) — แยกตามผู้ใช้ (chat_id) ──
# โครงสร้างไฟล์: {"<chat_id>": ["AOT", ...]}  (key เป็น string ตาม JSON)

_WATCHLIST_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "watchlist.json"
)


def _load_watchlists() -> dict:
    """คืน dict {chat_id_str: [symbols]} เสมอ
    ถ้าไฟล์ยังเป็น format เดิม (list) คืน {} — รอ migrate_legacy_watchlist()"""
    data = load_json_or_backup(_WATCHLIST_PATH, {})
    return data if isinstance(data, dict) else {}


def _save_watchlists(data: dict):
    save_json_atomic(_WATCHLIST_PATH, data)


def get_watchlist(chat_id):
    """หุ้นที่ chat นี้ติดตาม (list ว่างถ้าไม่มี)"""
    return list(_load_watchlists().get(str(chat_id), []))


def add_to_watchlist(ticker_input: str, chat_id):
    base = _base_symbol(ticker_input)
    data = _load_watchlists()
    key = str(chat_id)
    symbols = data.get(key, [])
    if base not in symbols:
        symbols.append(base)
        data[key] = symbols
        _save_watchlists(data)
    return base, list(symbols)


def remove_from_watchlist(ticker_input: str, chat_id):
    base = _base_symbol(ticker_input)
    data = _load_watchlists()
    key = str(chat_id)
    symbols = data.get(key, [])
    if base in symbols:
        symbols.remove(base)
        data[key] = symbols
        _save_watchlists(data)
        return base, list(symbols)
    return None, list(symbols)


def get_all_watched_symbols():
    """union หุ้นของทุก chat (ให้ตัว monitor ดึงตัวละครั้ง)"""
    seen = []
    for syms in _load_watchlists().values():
        for s in syms:
            if s not in seen:
                seen.append(s)
    return seen


# ── บันทึกไม้จริง (trade journal) ───────────────────────────────
# append-only เหมือน scan_log — แถวซื้อเก็บ "บริบท ณ ตอนเข้า" ไว้ด้วย
# (วันงบ / เส้น ⛔ / คะแนน) เพราะพวกนี้คำนวณย้อนหลังไม่ได้ ต้องเก็บสด
# ส่วนผลกำไร/R คำนวณตอนอ่านจากคู่ซื้อ-ขายเสมอ

_TRADES_LOG_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "trades_log.csv"
)
_TRADES_COLUMNS = ["datetime", "chat_id", "symbol", "side", "price",
                   "shares", "earn_date", "stop", "score"]


def log_trade(chat_id, symbol, side, price, shares=None,
              earn_date=None, stop=None, score=None):
    """ต่อท้าย trades_log.csv — side คือ 'buy' หรือ 'sell'"""
    is_new = not os.path.exists(_TRADES_LOG_PATH)
    with open(_TRADES_LOG_PATH, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow(_TRADES_COLUMNS)
        w.writerow([
            datetime.datetime.now(_BKK).strftime("%Y-%m-%d %H:%M"),
            chat_id,
            _base_symbol(symbol),
            side,
            f"{price:g}",
            int(shares) if shares else "",
            earn_date.isoformat() if earn_date else "",
            f"{stop:g}" if stop is not None else "",
            score if score is not None else "",
        ])


def load_trades(chat_id=None):
    """อ่านทุกแถวจาก trades_log.csv (แถวเสียข้ามเงียบๆ ไฟล์ไม่มี = ลิสต์ว่าง)

    chat_id=None คืนของทุก chat (ให้ stats.py รันเดี่ยวดูภาพรวม)"""
    out = []
    try:
        with open(_TRADES_LOG_PATH, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                try:
                    row = {
                        "datetime": datetime.datetime.strptime(
                            r["datetime"], "%Y-%m-%d %H:%M"),
                        "chat_id": r["chat_id"],
                        "symbol": r["symbol"],
                        "side": r["side"],
                        "price": float(r["price"]),
                        "shares": int(r["shares"]) if r.get("shares") else None,
                        "earn_date": datetime.date.fromisoformat(r["earn_date"])
                        if r.get("earn_date") else None,
                        "stop": float(r["stop"]) if r.get("stop") else None,
                        "score": int(r["score"]) if r.get("score") else None,
                    }
                except (KeyError, ValueError, TypeError):
                    continue
                if chat_id is not None and row["chat_id"] != str(chat_id):
                    continue
                out.append(row)
    except Exception:
        return []
    return out


def pair_trades(rows):
    """จับคู่ซื้อ→ขายตามลำดับเวลา ต่อ (chat, หุ้น) — เปิดได้ทีละหนึ่งไม้ต่อตัว

    คืน (closed, open_) — closed = [{"buy": แถวซื้อ, "sell": แถวขาย}],
    open_ = แถวซื้อที่ยังไม่มีขายจับคู่ (ซื้อซ้ำขณะไม้เปิด/ขายลอยๆ ถูกข้าม)"""
    open_pos, closed = {}, []
    for r in sorted(rows, key=lambda x: x["datetime"]):
        key = (r["chat_id"], r["symbol"])
        if r["side"] == "buy":
            open_pos.setdefault(key, r)
        elif r["side"] == "sell" and key in open_pos:
            closed.append({"buy": open_pos.pop(key), "sell": r})
    return closed, list(open_pos.values())


def get_open_trade(chat_id, symbol):
    """แถวซื้อของไม้ที่ยังเปิดอยู่ของ chat นี้ (None = ไม่มี)"""
    base = _base_symbol(symbol)
    _, open_ = pair_trades(load_trades(chat_id))
    for r in open_:
        if r["symbol"] == base:
            return r
    return None


def get_watchers(symbol: str):
    """คืน list chat_id (str) ที่ติดตามหุ้นตัวนี้"""
    return [cid for cid, syms in _load_watchlists().items() if symbol in syms]


def migrate_legacy_watchlist(chat_ids) -> bool:
    """ไฟล์ format เดิม (list ไม่ว่าง) → ยกให้ทุก chat_id ที่ส่งมา
    ทำครั้งเดียว idempotent (dict อยู่แล้วไม่ทำอะไร) คืน True ถ้า migrate จริง"""
    try:
        with open(_WATCHLIST_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return False
    if isinstance(data, list) and data and chat_ids:
        _save_watchlists({str(cid): list(data) for cid in chat_ids})
        return True
    return False


_RESULT_CACHE_MAX = 300


def _prune_result_cache():
    """กัน cache โตไม่จำกัดเมื่อบอทรันทิ้งไว้นานๆ"""
    if len(_RESULT_CACHE) < _RESULT_CACHE_MAX:
        return
    now = time.time()
    ttl = _result_ttl_seconds()
    for k in [k for k, (ts, _) in _RESULT_CACHE.items() if now - ts >= ttl]:
        _RESULT_CACHE.pop(k, None)
    while len(_RESULT_CACHE) >= _RESULT_CACHE_MAX:
        oldest = min(_RESULT_CACHE, key=lambda k: _RESULT_CACHE[k][0])
        _RESULT_CACHE.pop(oldest)


def get_stock_data(ticker_input: str, log: bool = False):
    """ดึงข้อมูลหุ้นหนึ่งตัว

    log=True → บันทึกผลลง lookup_log.csv ทุกครั้งที่ดึงข้อมูลสดจาก Yahoo
    (cache hit ไม่บันทึกซ้ำ)

    Returns dict of raw numbers, or None if ticker not found.
    Raises YFRateLimitError when Yahoo rate-limits us.
    """
    ticker = ticker_input.upper().strip()

    # ถามหุ้นตัวเดิมภายในช่วง TTL → ใช้ผลเดิมโดยไม่ยิง Yahoo ซ้ำ
    cached = _RESULT_CACHE.get(ticker)
    if cached and time.time() - cached[0] < _result_ttl_seconds():
        return cached[1]

    with _FETCH_LOCK:
        # เช็คซ้ำหลังได้ lock — thread อื่นอาจเพิ่งดึงตัวเดียวกันเสร็จ
        cached = _RESULT_CACHE.get(ticker)
        if cached and time.time() - cached[0] < _result_ttl_seconds():
            return cached[1]
        data = _fetch_stock_data(ticker)
    if data is not None and log:
        _log_lookup(data)
    return data


def fetch_history(ticker_input: str, period: str = "1y", auto_adjust: bool = True):
    """ดึงเฉพาะราคาย้อนหลัง (ใช้คำนวณสถิติ) — คืน (used_ticker, DataFrame) หรือ None

    auto_adjust=True (ราคา adjusted) เหมาะกับวัด return/drift (stats, backtest) ·
    ผู้เรียกที่ต้องเทียบราคากับ "เลขที่จดไว้ในอดีต" (เช่นเส้น ⛔ ของไม้เงา) ต้องส่ง
    False — ไม่งั้นวัน XD หลังงบ ราคาย้อนหลังถูก rescale แต่เลขที่จดไม่ถูก"""
    ticker = ticker_input.upper().strip()
    candidates = [ticker + ".BK", ticker] if "." not in ticker else [ticker]
    with _FETCH_LOCK:
        for t in candidates:
            s = _yf_ticker(t)
            h = _retry(lambda s=s: s.history(period=period, auto_adjust=auto_adjust))
            if h is not None and not h.empty:
                return t, h
    return None


def _fetch_stock_data(ticker: str):
    # รองรับหุ้นไทย (SET) อัตโนมัติ: ลอง .BK ก่อน แล้วค่อยลอง ticker ตรงๆ (US)
    candidates = [ticker + ".BK", ticker] if "." not in ticker else [ticker]

    stock = None
    used_ticker = None
    hist = None
    for t in candidates:
        s = _yf_ticker(t)
        # ดึง 1 ปีในครั้งเดียว: ได้ทั้ง 5 วัน / 3 เดือน / 52 สัปดาห์
        # จาก request เดียว (เมื่อก่อนต้องเรียก stock.info เพิ่มเพื่อเอา 52w)
        h = _retry(lambda s=s: s.history(period="1y"))
        if h is not None and not h.empty:
            stock, used_ticker, hist = s, t, h
            break
    if stock is None:
        return None

    name, currency = _get_name_currency(stock, used_ticker)

    closes = hist["Close"]
    price = closes.iloc[-1]
    prev_close = closes.iloc[-2] if len(closes) >= 2 else None
    open_today = hist["Open"].iloc[-1]

    # ── ปฏิกิริยาราคา (สำหรับดูการตอบสนองหลังประกาศงบ) ──
    day_change_pct = _pct(prev_close, price)
    gap_pct = _pct(prev_close, open_today)
    intraday_pct = _pct(open_today, price)  # จากราคาเปิดวันนี้ถึงล่าสุด
    chg_5d_pct = _pct(closes.iloc[-6], price) if len(closes) >= 6 else None
    chg_1m_pct = _pct(closes.iloc[-22], price) if len(closes) >= 22 else None

    # วอลุ่มวันล่าสุดเทียบค่าเฉลี่ย 20 วันก่อนหน้า (ไม่รวมวันล่าสุดเอง)
    vols = hist["Volume"]
    volume = float(vols.iloc[-1])
    prior = vols.iloc[:-1].tail(20)
    avg_vol_20 = float(prior.mean()) if len(prior) > 0 else None
    vol_ratio = (volume / avg_vol_20) if avg_vol_20 else None

    week = hist.tail(5)
    # หน้าต่าง 3 เดือนล่าสุดจากข้อมูล 1 ปี
    cutoff_3m = hist.index[-1] - pd.Timedelta(days=91)
    win3m = hist[hist.index >= cutoff_3m]

    # ── วันประกาศงบ + ราคาตั้งแต่งบออก ──
    earn_dates, manual_dates = _get_earnings_dates(stock, used_ticker)
    today = datetime.date.today()
    last_earn = max((dt for dt in earn_dates if dt <= today), default=None)
    # วันที่บันทึกเองชนะวันจาก Yahoo (กรณีบริษัทเลื่อนวันประกาศ)
    next_earn = min((dt for dt in manual_dates if dt > today), default=None) \
        or min((dt for dt in earn_dates if dt > today), default=None)
    since_earn_pct = filed_at = None
    awaiting_reaction = False
    if last_earn is not None:
        import set_news  # import ในฟังก์ชัน: set_news เอง import stock_core (กันวนซ้ำ)
        filed_at = set_news.results_filed_at(_base_symbol(used_ticker), last_earn)
        # ฐานเทียบ = ราคาปิดก่อนแท่งแรกที่ตลาดตอบรับงบได้ (ยื่นหลังปิดตลาด = ราคาปิดของวันยื่น)
        bars, _ = reaction_bars(hist.index.date, vols, last_earn, filed_at)
        awaiting_reaction = not bars
        if bars and bars[0] > 0:             # แท่งแรกของหุ้นเพิ่งเข้าเทรด = ไม่มีราคาก่อนงบให้เทียบ
            since_earn_pct = _pct(closes.iloc[bars[0] - 1], price)

    data = {
        "ticker": used_ticker,
        "name": name,
        "currency": currency,
        "last_date": hist.index[-1].strftime("%d/%m/%Y"),
        "price": price,
        "prev_close": prev_close,
        "open_today": open_today,
        "day_change_pct": day_change_pct,
        "gap_pct": gap_pct,
        "intraday_pct": intraday_pct,
        "chg_5d_pct": chg_5d_pct,
        "chg_1m_pct": chg_1m_pct,
        "volume": volume,
        "avg_vol_20": avg_vol_20,
        "vol_ratio": vol_ratio,
        "week_high": week["High"].max(),
        "week_low": week["Low"].min(),
        "hi3m": win3m["High"].max(),
        "lo3m": win3m["Low"].min(),
        # คำนวณจากข้อมูลราคา 1 ปีโดยตรง (สดกว่าค่าจาก stock.info)
        "hi52": hist["High"].max(),
        "lo52": hist["Low"].min(),
        "last_earnings": last_earn,
        "next_earnings": next_earn,
        "days_since_earnings": (today - last_earn).days if last_earn else None,
        "days_to_earnings": (next_earn - today).days if next_earn else None,
        "since_earnings_pct": since_earn_pct,
        "awaiting_reaction": awaiting_reaction,      # ยังไม่มีวันซื้อขายหลังแจ้งงบ
        "earn_reaction": _earnings_day_reaction(hist, closes, last_earn, filed_at),
        "post_signals": _post_earnings_signals(hist, closes, price, last_earn),
        "fetched_time": datetime.datetime.now(_BKK).strftime("%H:%M"),
    }
    _prune_result_cache()
    _RESULT_CACHE[ticker] = (time.time(), data)
    return data


# ── บันทึกทุกการกดดูลงไฟล์ (ไว้วิเคราะห์ย้อนหลัง) ───────────────

_LOOKUP_LOG_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "lookup_log.csv"
)


def _log_lookup(d):
    """ต่อท้าย lookup_log.csv — กดดูตัวเดิมซ้ำระหว่างวันจะได้ time series
    ของปฏิกิริยาราคาเก็บไว้"""
    is_new = not os.path.exists(_LOOKUP_LOG_PATH)
    try:
        r = d.get("earn_reaction") or {}
        score, _ = signal_score(d)
        with open(_LOOKUP_LOG_PATH, "a", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            if is_new:
                w.writerow([
                    "datetime", "ticker", "price", "day_change_pct", "gap_pct",
                    "vol_ratio", "earn_date", "reaction_pct",
                    "since_earn_pct", "score",
                ])
            w.writerow([
                datetime.datetime.now(_BKK).strftime("%Y-%m-%d %H:%M:%S"),
                d["ticker"],
                f"{d['price']:.2f}",
                f"{d['day_change_pct']:.2f}" if d["day_change_pct"] is not None else "",
                f"{d['gap_pct']:.2f}" if d["gap_pct"] is not None else "",
                f"{d['vol_ratio']:.2f}" if d["vol_ratio"] is not None else "",
                d["last_earnings"].isoformat() if d["last_earnings"] else "",
                f"{r['change_pct']:.2f}" if r.get("change_pct") is not None else "",
                f"{d['since_earnings_pct']:.2f}" if d["since_earnings_pct"] is not None else "",
                score if score is not None else "",
            ])
    except Exception:
        pass  # เขียน log ไม่ได้ (เช่นเปิดใน Excel ค้าง) ไม่ต้องล้มการดูหุ้น


# ── format helpers ──────────────────────────────────────────────

def format_pct(current, target):
    """% ห่างจากราคาปัจจุบันไปยังระดับ target"""
    if not current or current == 0 or target is None:
        return "N/A"
    pct = (target - current) / current * 100
    arrow = "▲" if pct >= 0 else "▼"
    return f"{arrow}{abs(pct):.1f}%"


def format_signed_pct(pct):
    """แสดง % เปลี่ยนแปลงแบบมีเครื่องหมาย เช่น +3.2% / -1.5%"""
    if pct is None:
        return "N/A"
    return f"{pct:+.2f}%"


def format_volume(v):
    if v is None:
        return "N/A"
    if v >= 1e9:
        return f"{v / 1e9:.2f}B"
    if v >= 1e6:
        return f"{v / 1e6:.2f}M"
    if v >= 1e3:
        return f"{v / 1e3:.1f}K"
    return f"{v:.0f}"


def volume_flag(vol_ratio):
    """สัญลักษณ์เตือนวอลุ่มผิดปกติ (สำคัญช่วงงบออก)"""
    if vol_ratio is None:
        return ""
    if vol_ratio >= 3:
        return " 🔥🔥"
    if vol_ratio >= 2:
        return " 🔥"
    if vol_ratio >= 1.5:
        return " ⚡"
    return ""
