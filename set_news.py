"""ดึงข่าวบริษัทจากเว็บ SET — ตรวจว่าบริษัทไหน "แจ้งผลประกอบการแล้ว"

เว็บ SET มีระบบกันบอท (Incapsula) จึงต้องเปิดเบราว์เซอร์จริงผ่าน Playwright
(ดึงครั้งละ ~15-30 วินาที) แล้วเรียก API ภายในของหน้าเว็บจาก context เดียวกัน

หน้าที่หลัก:
  1. หาข่าวประเภท "งบออกแล้ว" — F45 (สรุปผลการดำเนินงาน) / งบการเงิน / MD&A
  2. บันทึกวันงบเข้าระบบอัตโนมัติ (stock_core.set_manual_earnings_date)
     → คะแนนสัญญาณ/สแกน/แจ้งเตือนใช้วันงบที่แม่นกว่า Yahoo ทันที
  3. คืนรายการข่าวใหม่ให้บอทส่งแจ้งเตือน

รันเองได้: python set_news.py   (ดูรายชื่อบริษัทที่แจ้งงบใน 1-2 วันล่าสุด)
"""
import os
import re
import sys
import csv
import json
import logging
import time
import datetime
import functools
import threading
from zoneinfo import ZoneInfo

import scanner
import stock_core

log = logging.getLogger("bot.set_news")

_BKK = ZoneInfo("Asia/Bangkok")
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_SEEN_PATH = os.path.join(_BASE_DIR, "news_seen.json")

NEWS_PAGE = "https://www.set.or.th/th/market/news-and-alert/news?newsType=company"
_API_PATH = "/api/cms/v1/news/set"   # คำขอต้นทางที่ SPA ยิง (ใช้ดักเพื่อสลับ query เท่านั้น)
_API_SUFFIX = "/news/set"            # path ลงท้ายของ "คำตอบ" — ดู _is_news_api_url
PER_PAGE = 3000  # วันพีคฤดูงบ บริษัทแจ้งข่าวรวมกันหลายร้อยรายการ

RESPONSE_TIMEOUT_S = 45  # รอ API ของหน้าเว็บตอบนานสุด (เดิม 90 วิ — ล่มทีนึงเผาเวลาเปล่า)
FETCH_RETRIES = 1        # โดนบล็อก/กันบอท/รอไม่ทัน → เปิด context ใหม่ลองอีกครั้งเดียว
# รอบลองซ้ำหลัง "รอคำตอบไม่ทัน" (ไม่มีใบถูกปฏิเสธ = เว็บช้า ไม่ใช่โดนกัน) รอนานขึ้น:
# เวลาตอบของ API โตตามจำนวนข่าว (~7 วิ + ~25 ms/ข่าว จาก log ก.ย.–พ.ย. 2026) — วันพีคส่งงบ
# ~1,450 ข่าวขึ้นไปชน 45 วิพอดี (ล้ม 13 รอบ ค่ำ 12–13 พ.ย. 2026) · โดนบล็อก/เจอหน้ากันบอท
# ยังใช้ 45 วิเท่าเดิม (รอนานขึ้นมีแต่เผาเวลา — incident 1 ก.ย.)
RETRY_RESPONSE_TIMEOUT_S = 90

# เปิดเบราว์เซอร์ทีละตัวพอ (job อัตโนมัติ + คำสั่งมือถือเรียกพร้อมกันได้)
_FETCH_LOCK = threading.Lock()

# TimeoutError ของ Playwright วางไว้ระดับโมดูล เพื่อให้ผู้เรียก (telegram_bot)
# แยกอาการ "รอคำตอบไม่ทัน" ออกจากอาการอื่นได้โดยไม่ต้อง import Playwright เอง
try:
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
except Exception:                       # ไม่มี Playwright = ดึงข่าวไม่ได้อยู่แล้ว
    class PlaywrightTimeout(Exception):
        """ตัวแทนตอนเครื่องไม่มี Playwright (ไม่มีใครโยนจริง)"""


# ── ดึงข่าวผ่าน Playwright ──────────────────────────────────────
# อาการที่แยกออกมาได้ ต้องแยกให้ออก: ล้มแบบ "รู้สาเหตุ" จะจบเร็วและอ่าน log รู้เรื่อง
# ทั้งสามคลาสยังเป็น Exception ธรรมดา — ผู้เรียกที่ except Exception จับได้เหมือนเดิม


class SetNewsError(Exception):
    """ดึงข่าวจากเว็บ SET ไม่สำเร็จแบบที่รู้สาเหตุ"""


class SetNewsBlocked(SetNewsError):
    """API ข่าวของ SET ตอบไม่ใช่ 200 (401/403/429/5xx) — โดนกันไว้ ไม่ใช่เว็บช้า"""

    def __init__(self, status: int):
        super().__init__(f"SET news API ตอบ HTTP {status}")
        self.status = status


class SetNewsChallenged(SetNewsError):
    """ได้หน้า challenge ของ Incapsula แทนหน้าข่าว — ต้องเปิด session ใหม่"""


# ข้อความที่โผล่เฉพาะ "หน้าที่ถูกบล็อกจริง" (เทียบแบบไม่สนตัวพิมพ์)
_CHALLENGE_MARKERS = ("incapsula incident", "request unsuccessful",
                      "<title>access denied")
# ระวัง: เว็บ SET วิ่งผ่าน Incapsula ตลอด — Imperva แทรก script "_Incapsula_Resource"
# ลงหน้า "ปกติ" ด้วย (ยืนยันจาก log จริง 3 ก.ย. 2026) จึงตั้งใจไม่เอามาเป็น marker
# (ไม่งั้นทุกรอบที่สำเร็จกลายเป็น Challenged = ข่าวหยุดทั้งระบบ)


def _is_challenge_html(html: str) -> bool:
    """True = HTML ที่ได้คือหน้ากันบอท ไม่ใช่หน้าข่าวจริง (ฟังก์ชันล้วน เทสต์ได้)"""
    low = (html or "").lower()
    return any(m in low for m in _CHALLENGE_MARKERS)


def _is_news_api_url(url) -> bool:
    """True = URL นี้คือ API รายการข่าวของ SET ไม่ว่าตอบจากโฮสต์ไหนใต้ set.or.th
    (ฟังก์ชันล้วน เทสต์ได้)

    ตั้งแต่ ~30 พ.ย. 2026 คำขอ www.set.or.th/api/cms/v1/news/set บางรอบถูกตอบ 302 ไป
    api2.cms.set.or.th/api/v1/news/set (query ติดไปครบ ข้อมูลชุดเดียวกัน) — เดิมเช็ค
    `_API_PATH in url` ซึ่ง URL ปลายทางไม่มี "/cms/" → คำตอบมาถึงใน ~0.5 วิแต่ไม่ถูกรับ
    รอจนหมดเวลา (~23% ของรอบ วินิจฉัย 10 ธ.ค. 2026) · เช็คจาก path ลงท้าย + โดเมน
    แทน ไม่ผูกกับโฮสต์/คำนำหน้า path ที่ SET ย้ายได้อีก
    """
    import urllib.parse as up
    try:
        parts = up.urlsplit(url or "")
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if host != "set.or.th" and not host.endswith(".set.or.th"):
        return False
    return parts.path.rstrip("/").endswith(_API_SUFFIX)


def _timeout_reason(bad, exc):
    """รอคำตอบ 200 ไม่ทัน — แต่ถ้าระหว่างรอมีใบที่ถูกปฏิเสธ นั่นคือสาเหตุจริง

    SPA ของ SET ยิง XHR ข่าว "หลัง" domcontentloaded เสมอ ตัวเช็คหลัง goto จึงมัก
    ยังไม่เห็น 403 ที่มาทีหลัง — ถ้าไม่แปลงตรงนี้ log จะบอก 403 แต่ธง/สถานะบอก Timeout
    """
    return SetNewsBlocked(bad[0]) if bad else exc


def _date_range(days_back: int, end=None, today=None):
    """ช่วงวันที่ของคำขอ (fromDate, toDate) รูป dd/mm/yyyy — ย้อน days_back วันจาก end

    end=None = วันนี้ (poll ปกติ) · days_back=0 = วันเดียว · end ระบุ = ดึงวันในอดีต (backfill_f45)
    """
    end = end or today or datetime.datetime.now(_BKK).date()
    frm = end - datetime.timedelta(days=days_back)
    return frm.strftime("%d/%m/%Y"), end.strftime("%d/%m/%Y")


def _fetch_once(days_back: int, timeout_s: int,
                response_timeout_s: int = RESPONSE_TIMEOUT_S, end=None):
    """ดึงหนึ่งครั้ง (เบราว์เซอร์/context/หน้า ชุดเดียว) — ตัวห่อข้างล่างจัดการ retry

    โยน SetNewsBlocked / SetNewsChallenged ทันทีที่รู้ผล ไม่รอ expect_response
    จนหมดเวลา (incident 1 ก.ย.: ล้ม 16 รอบ รอบละ 90 วิ เพราะรอคำตอบที่ไม่มีวันมา)
    response_timeout_s = รอคำตอบ API นานสุด · end = วันสุดท้ายของช่วง (None = วันนี้)
    """
    import urllib.parse as up
    from playwright.sync_api import sync_playwright

    frm, to = _date_range(days_back, end)

    # API ของ SET ต้องมี header พิเศษที่ SPA แนบมา (ยิง fetch เองโดน 401)
    # → ดักคำขอของหน้าเว็บเองแล้วสลับช่วงวันที่/จำนวนต่อหน้าเป็นของเรา
    # คำขอเลยออกไปพร้อม header ครบ แล้วเก็บ JSON ที่ตอบกลับ
    def _rewrite(route):
        req_url = route.request.url
        if _API_PATH not in req_url:
            route.continue_()
            return
        parts = up.urlsplit(req_url)
        q = dict(up.parse_qsl(parts.query))
        q["fromDate"] = frm
        q["toDate"] = to
        q["perPage"] = str(PER_PAGE)
        route.continue_(url=parts._replace(query=up.urlencode(q)).geturl())

    bad = []            # สถานะ != 200 ที่ API ข่าวตอบกลับมา (ตัวแรกคือสาเหตุจริง)

    def _watch(resp):
        if not _is_news_api_url(resp.url) or "sourceId=company" not in resp.url:
            return
        if resp.status >= 400:  # 3xx = redirect ระหว่างทาง ไม่ใช่การบล็อก
            log.warning("SET news API ตอบ %s: %s", resp.status, resp.url)
            bad.append(resp.status)

    with _FETCH_LOCK:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                ctx = browser.new_context(
                    locale="th-TH",
                    timezone_id="Asia/Bangkok",
                    viewport={"width": 1366, "height": 900},
                )
                # ใช้ฟังก์ชัน match แทน glob เพราะ query มี "/" ในวันที่
                # (glob ของ Playwright: "*" เดี่ยวไม่ match "/")
                ctx.route(lambda url: _API_PATH in url, _rewrite)
                page = ctx.new_page()
                # ดักคำตอบทุกใบก่อน goto — predicate ข้างล่างรับเฉพาะ 200
                # ใบที่ถูกปฏิเสธจึงต้องมีคนเห็น ไม่งั้นเงียบหายไปกับ timeout
                page.on("response", _watch)
                # หน้า newsType=company จะเรียก API พร้อม sourceId=company
                # เอง — รอเก็บคำตอบของคำขอนั้น (ที่ถูกสลับพารามิเตอร์แล้ว)
                # คำตอบอาจมาจากโฮสต์ที่ถูกส่งต่อ (302) — query ที่สลับไว้ติดไปด้วย
                try:
                    with page.expect_response(
                        lambda r: _is_news_api_url(r.url)
                        and "sourceId=company" in r.url
                        and r.status == 200,
                        timeout=response_timeout_s * 1000,
                    ) as resp_info:
                        page.goto(NEWS_PAGE, wait_until="domcontentloaded",
                                  timeout=timeout_s * 1000)
                        # หน้าโหลดจบแล้ว = รู้ผลได้เลย ไม่ต้องรอคำตอบที่ไม่มีวันมา
                        # (โยนออกจากบล็อกนี้ = Playwright ยกเลิกการรอให้เอง)
                        if bad:
                            raise SetNewsBlocked(bad[0])
                        try:
                            html_now = page.content()
                        except Exception:
                            html_now = ""   # หน้ากำลังเปลี่ยนอยู่ — รอคำตอบต่อตามปกติ
                        if _is_challenge_html(html_now):
                            raise SetNewsChallenged("ได้หน้ากันบอทของ SET (Incapsula)")
                    data = resp_info.value.json()
                except PlaywrightTimeout as e:
                    # ใบที่ถูกปฏิเสธมาทีหลัง (ตัวเช็คหลัง goto ยังไม่ทันเห็น) = สาเหตุจริง
                    raise _timeout_reason(bad, e)
            finally:
                browser.close()

    items = []
    for grp in (data or {}).get("newsGroups") or []:
        items += grp.get("newsInfoList") or []
    paginate = (data or {}).get("paginateNews") or {}
    items += paginate.get("newsInfoList") or []

    out, seen_ids = [], set()
    for it in items:
        nid = str(it.get("id") or "")
        sym = (it.get("symbol") or "").strip().upper()
        headline = (it.get("headline") or "").strip()
        if not nid or not sym or not headline or nid in seen_ids:
            continue
        seen_ids.add(nid)
        try:
            dt = datetime.datetime.fromisoformat(it["datetime"])
        except (KeyError, ValueError, TypeError):
            continue
        out.append({
            "id": nid,
            "datetime": dt,
            "symbol": sym,
            "headline": headline,
            "url": it.get("url") or "",
        })
    out.sort(key=lambda x: x["datetime"], reverse=True)
    return out


def fetch_company_news(days_back: int = 1, timeout_s: int = RESPONSE_TIMEOUT_S, *,
                       end=None, _fetch=_fetch_once):
    """คืน list ข่าวบริษัท [{id, datetime, symbol, headline, url}]
    ตั้งแต่ days_back วันก่อนจนถึงวันนี้ (เรียงใหม่ → เก่า)

    เปิดหน้าเว็บจริงก่อนเพื่อผ่านระบบกันบอท แล้วเรียก API จากในหน้า
    ล้มเหลว → โยน exception ให้ผู้เรียกจัดการ (อย่าให้บอทหลักล้ม)

    โดนบล็อก/เจอหน้ากันบอท/รอคำตอบไม่ทัน = อาการที่ "เปิด context ใหม่แล้วอาจผ่าน"
    → ลองใหม่อีก FETCH_RETRIES ครั้งด้วยเบราว์เซอร์ชุดใหม่ · อาการอื่น (เช่น เว็บ
    เปลี่ยนโครงสร้าง) ลองซ้ำก็ล้มเหมือนเดิม จึงโยนออกไปทันที
    timeout_s คุมเฉพาะ goto (เปิดหน้า) — ส่วนการรอคำตอบ API ใช้ RESPONSE_TIMEOUT_S และรอบลองซ้ำ
    หลัง "รอไม่ทัน" (เว็บช้า ไม่ใช่โดนกัน) ใช้ RETRY_RESPONSE_TIMEOUT_S
    (ต่างจาก fetch_news_details ที่ timeout_s คุมทั้งสองอย่าง)
    end = วันสุดท้ายของช่วง (None = วันนี้) — ดึงวันในอดีตทีละวันได้ด้วย days_back=0
    (_fetch = ทางฉีดตัวดึงปลอมในเทสต์ — จะได้ไม่ต้องมี Playwright)
    """
    last_err = None
    extra = {} if end is None else {"end": end}
    for attempt in range(1, FETCH_RETRIES + 2):
        t0 = time.monotonic()
        try:
            out = _fetch(days_back, timeout_s, **extra)
        except (SetNewsBlocked, SetNewsChallenged, PlaywrightTimeout) as e:
            last_err = e
            if isinstance(e, PlaywrightTimeout):
                extra["response_timeout_s"] = RETRY_RESPONSE_TIMEOUT_S
            log.warning("SET news: ดึงล้มเหลว ใน %.1f วิ (ครั้งที่ %d): %s",
                        time.monotonic() - t0, attempt, e)
            continue
        log.info("SET news: ดึง %d ข่าว ใน %.1f วิ (ครั้งที่ %d)",
                 len(out), time.monotonic() - t0, attempt)
        return out
    raise last_err


# ── ดึงเนื้อหาข่าวรายตัว (ใช้อ่านแบบ F45) ───────────────────────

F45_DETAIL_MAX = 15  # อ่านรายละเอียด F45 สูงสุดกี่ฉบับต่อรอบ (กันวันพีคใช้เวลานานเกิน)


def fetch_news_details(urls, timeout_s: int = 90):
    """เปิดหน้ารายละเอียดข่าวทีละ URL ในเบราว์เซอร์เดียว คืน {url: ข้อความในหน้า}

    เข้าหน้า detail ตรงๆ จะได้ "ไม่มีข้อมูล" — ต้องแวะหน้า list ก่อน
    ให้ session ผ่านระบบกันบอท แล้วค่อยไล่เปิดทีละหน้า
    URL ไหนเปิดไม่สำเร็จจะไม่อยู่ในผลลัพธ์ (ผู้เรียกต้องเช็คเอง)
    """
    from playwright.sync_api import sync_playwright

    out = {}
    if not urls:
        return out
    with _FETCH_LOCK:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                ctx = browser.new_context(
                    locale="th-TH",
                    timezone_id="Asia/Bangkok",
                    viewport={"width": 1366, "height": 900},
                    service_workers="block",
                )
                page = ctx.new_page()
                with page.expect_response(
                    lambda r: _is_news_api_url(r.url) and r.status == 200,
                    timeout=timeout_s * 1000,
                ):
                    page.goto(NEWS_PAGE, wait_until="domcontentloaded",
                              timeout=timeout_s * 1000)
                for u in urls:
                    try:
                        page.goto(u, wait_until="domcontentloaded",
                                  timeout=timeout_s * 1000)
                        # รอจนเนื้อข่าวโหลด (แบบ F45 มีคำว่า "กำไร" เสมอ)
                        page.wait_for_function(
                            "document.body && document.body.innerText.includes('กำไร')",
                            timeout=20000,
                        )
                        out[u] = page.inner_text("body")
                    except Exception:
                        continue
            finally:
                browser.close()
    return out


# ── แกะตัวเลขจากแบบสรุปผลการดำเนินงาน (F45) ─────────────────────

def _extract_numbers(line: str):
    """ตัวเลขบนบรรทัด F45 — วงเล็บ = ค่าติดลบ, ข้าม "(แก้ไข)" ที่ไม่มีตัวเลข"""
    out = []
    for tok in re.findall(r"\(?\d[\d,]*(?:\.\d+)?\)?", line):
        neg = tok.startswith("(") or tok.endswith(")")
        try:
            val = float(tok.strip("()").replace(",", ""))
        except ValueError:
            continue
        out.append(-val if neg else val)
    return out


_THAI_MONTHS = ("มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน",
                "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม")


def _f45_columns(text):
    """(คอลัมน์สะสมคลุมกี่เดือน, เดือนสิ้นงวด) จากหัวตารางของแบบ F45 — อ่านไม่ได้ = None

    หัวตารางอยู่ระหว่างชื่อแบบกับแถว "สิ้นสุดวันที่": "ไตรมาสที่ 3   9 เดือน" · "12 เดือน" · "6 เดือน" ·
    "ไตรมาสที่ 1" (ไม่มีคอลัมน์สะสมแยก — ตัวมันเองคือ 3 เดือนแรก)"""
    m = re.search(r"แบบสรุปผลการดำเนินงาน(.*?)^\s*สิ้นสุดวันที่([^\n]*)", text, re.S | re.M)
    if not m:
        return None, None
    head, ends = m.groups()
    cum = re.search(r"(\d+)\s*เดือน", head)
    if cum:
        months = int(cum.group(1))
    else:
        months = 3 if re.search(r"ไตรมาสที่\s*1", head) else None
    return months, next((n for n, name in enumerate(_THAI_MONTHS, 1) if name in ends), None)


def parse_f45(text: str):
    """อ่านแบบสรุปผลการดำเนินงาน (F45) จากข้อความหน้าเว็บ

    คืน {"period", "year", "profit_cur", "profit_prior", "end_month", "cumulative"} (กำไรหน่วย: บาท)
    หรือ None ถ้าอ่านไม่ได้ — เค้าโครง F45 เป็นมาตรฐานเดียวกันทุกบริษัท:
    บรรทัด "กำไร (ขาดทุน)" แรกคือกำไรสุทธิ [ปีนี้ ปีก่อน ...]
    (แบบราย 6/9 เดือนมี 4 คอลัมน์ — สองตัวแรกคือไตรมาสล่าสุดเสมอ สองตัวหลังคือสะสมตั้งแต่ต้นปี)
    งบปี/ครึ่งปีมีแต่เลขสะสม → profit_cur/profit_prior เป็นเลขทั้งงวด ไม่ใช่ไตรมาสล่าสุด (ดู _read_f45)
    cumulative = (กี่เดือน, ปีนี้, ปีก่อน) หรือ None
    """
    if "F45" not in text:
        return None
    unit = 1000.0 if re.search(r"หน่วย\s*:\s*พันบาท", text) else 1.0
    months, end_month = _f45_columns(text)

    m = re.search(r"ไตรมาสที่\s*(\d)", text)
    if m:
        period = f"Q{m.group(1)}"
    elif re.search(r"งวด\s*1\s*ปี|ประจำปี", text):
        period = "งบปี"
    else:
        m6 = re.search(r"งวด\s*(\d+)\s*เดือน", text)
        n = m6.group(1) if m6 else months      # แบบครึ่งปี: หัวข้อเขียน "งวดครึ่งปี" เลขเดือนอยู่ที่หัวตาราง
        period = f"งวด {n} ด." if n else ""

    year = None
    ym = re.search(r"^ปี\s+(\d{4})\s+(\d{4})", text, re.M)
    if ym:
        year = ym.group(1)

    for line in text.splitlines():
        if "กำไร" not in line or "ต่อหุ้น" in line:
            continue
        nums = _extract_numbers(line)
        if len(nums) >= 2:
            if len(nums) >= 4:
                cum = nums[2:4]
            elif period.startswith("Q") and months != 3:
                cum = None                     # แบบรายไตรมาสที่ไม่มีคอลัมน์สะสม — สองเลขนี้คือไตรมาสเดียว
            else:
                cum = nums[:2]
            return {
                "period": period,
                "year": year,
                "profit_cur": nums[0] * unit,
                "profit_prior": nums[1] * unit,
                "end_month": end_month,
                "cumulative": (months, cum[0] * unit, cum[1] * unit) if cum and months else None,
            }
    return None


def _profit_phrase(cur, prior) -> str:
    """เทียบกำไรกับปีก่อนเป็นคำ เช่น "กำไร 120.5 ลบ. (+45% YoY)" (หน่วยบาท)"""
    cur_mb, prior_mb = cur / 1e6, prior / 1e6
    if cur >= 0 and prior > 0:
        pct = (cur - prior) / prior * 100
        return f"กำไร {cur_mb:,.1f} ลบ. ({pct:+.0f}% YoY)"
    if cur >= 0 and prior <= 0:
        return (f"พลิกเป็นกำไร {cur_mb:,.1f} ลบ. "
                f"(ปีก่อนขาดทุน {abs(prior_mb):,.1f} ลบ.)")
    if cur < 0 and prior >= 0:
        return f"พลิกเป็นขาดทุน {abs(cur_mb):,.1f} ลบ."
    pct = (abs(cur) - abs(prior)) / abs(prior) * 100 if prior else None
    trend = ""
    if pct is not None:
        trend = (f" (ขาดทุนเพิ่ม {pct:.0f}%)" if pct > 0
                 else f" (ขาดทุนลด {abs(pct):.0f}%)")
    return f"ขาดทุน {abs(cur_mb):,.1f} ลบ.{trend}"


def format_f45_summary(f45) -> str:
    """สรุปสั้นๆ เช่น "Q1/2569: กำไร 120.5 ลบ. (+45% YoY)"

    งบปี/ครึ่งปี: ไตรมาสล่าสุดขึ้นก่อน ตามด้วยเลขทั้งงวด — แยกไตรมาสไม่ได้ก็บอกเหตุผล"""
    year = f"/{f45['year']}" if f45["year"] else ""
    body = _profit_phrase(f45["profit_cur"], f45["profit_prior"])
    label = f"{f45['period'] or 'งวดล่าสุด'}{year}"
    cumulative = f45.get("cumulative")
    if f45["period"].startswith("Q") or not cumulative:
        return f"{label}: {body}"
    months = cumulative[0]
    if f45.get("quarter") is None:
        return f"{label}: {body} • แยก Q{months // 3} ไม่ได้ (ไม่มีเลข {months - 3} เดือน)"
    whole = "ทั้งปี" if months == 12 else f"{months} เดือน"
    return f"Q{months // 3}{year}: {_profit_phrase(*f45['quarter'])} • {whole}: {body}"


# ── เกณฑ์ "งบโตแรง" (ตรงกับ workflow: โต ≥30% YoY หรือพลิกเป็นกำไร) ──

MIN_STRONG_GROWTH_PCT = 30


def _growth_pct(cur, prior):
    """%YoY เทียบปีก่อน — None ถ้าปีก่อนไม่มีกำไรให้เทียบ"""
    return (cur - prior) / prior * 100 if prior > 0 else None


def f45_growth_pct(parsed):
    """%YoY ของเลขบนแบบฟอร์ม (งบปี = ทั้งปีเทียบทั้งปี)"""
    return _growth_pct(parsed["profit_cur"], parsed["profit_prior"])


def _is_strong_quarter(quarter) -> bool:
    """quarter = (กำไรไตรมาสล่าสุด, ปีก่อน) · None = แยกไตรมาสไม่ได้ → ไม่ตัดสินว่าแรง"""
    if quarter is None or quarter[0] <= 0:
        return False
    growth = _growth_pct(*quarter)
    return growth is None or growth >= MIN_STRONG_GROWTH_PCT      # None = พลิกเป็นกำไร


def f45_is_strong(parsed) -> bool:
    """งบโตแรงไหม — ดูเฉพาะไตรมาสล่าสุด (parsed["quarter"] จาก _read_f45) ไม่ใช่เลขทั้งปี:
    FPT งบปี 2569 ทั้งปี +38% แต่ไตรมาส 4 พลิกเป็นขาดทุน (9 เดือนแรกตลาดรู้ไปแล้ว)"""
    return _is_strong_quarter(parsed["quarter"])


# ── เลขสะสมจาก F45 (ไว้หักออกจากงบปี/ครึ่งปี ให้เหลือไตรมาสล่าสุด) ──
# แยกไฟล์จาก earnings_results.csv เพราะไฟล์นั้น tools/season_report.py อ่านตามนิยามที่ล็อกไว้

_CUMULATIVE_PATH = os.path.join(_BASE_DIR, "f45_cumulative.csv")


def _period_end(parsed, news_dt):
    """เดือนสิ้นงวดแบบ "2026-09" (ค.ศ.) — None ถ้าแบบฟอร์มไม่บอกเดือน

    แถว "ปี" บริษัทกรอกเองไม่เหมือนกัน: บางรายใส่ปีปฏิทินของวันสิ้นงวด บางรายใส่ปีบัญชีซึ่งมากกว่า 1 ปี
    จึงยึดสิ้นงวดล่าสุดก่อนวันยื่น · แถวปีเก่ากว่านั้น = เพิ่งยื่นงบค้างปีเก่า เชื่อแถวปี"""
    month = parsed.get("end_month")
    if not month:
        return None
    year = news_dt.year if month < news_dt.month else news_dt.year - 1
    if parsed["year"]:
        year = min(year, int(parsed["year"]) - 543)
    return f"{year}-{month:02d}"


def _load_cumulative():
    """{หุ้น: [แถวเลขสะสม ตามลำดับที่เขียน]} (กำไรหน่วยบาท) — ไฟล์ไม่มี/แถวเสีย ข้ามไปไม่ล้ม caller"""
    out = {}
    try:
        with open(_CUMULATIVE_PATH, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                try:
                    out.setdefault(r["symbol"], []).append({
                        "news_datetime": r["news_datetime"],
                        "end": r["period_end"],
                        "months": int(r["months"]),
                        "cur": float(r["profit_mb"]) * 1e6,
                        "prior": float(r["profit_prior_mb"]) * 1e6,
                    })
                except (KeyError, ValueError, TypeError):
                    continue
    except OSError:
        pass
    return out


def _last_quarter(history, end, months, cur, prior):
    """(กำไรไตรมาสล่าสุด, ปีก่อน) = เลขสะสมงวดนี้ − เลขสะสมที่จบก่อนหน้า 3 เดือน · ไม่มีงวดก่อน = None"""
    year, month = map(int, end.split("-"))
    i = year * 12 + month - 1 - 3
    want = (f"{i // 12}-{i % 12 + 1:02d}", months - 3)
    for row in reversed(history):              # ฉบับแก้ไขต่อท้ายไฟล์ — ใช้ฉบับล่าสุด
        if (row["end"], row["months"]) == want:
            return cur - row["cur"], prior - row["prior"]
    return None


def _read_f45(symbol, text, news_dt):
    """parse_f45 + "end" (เดือนสิ้นงวด) + "quarter" (กำไรไตรมาสล่าสุด, ปีก่อน)

    แบบรายไตรมาส = เลขบนแบบฟอร์ม · แบบที่มีแต่เลขสะสม = หักงวดสะสมก่อนหน้าที่เคยเก็บไว้
    ไม่มีงวดก่อนให้หัก = None (ห้ามเอาเลขทั้งปีไปตัดสินแทนไตรมาส)"""
    parsed = parse_f45(text)
    if not parsed:
        return None
    parsed["end"] = _period_end(parsed, news_dt)
    cumulative = parsed.get("cumulative")
    if parsed["period"].startswith("Q"):
        parsed["quarter"] = (parsed["profit_cur"], parsed["profit_prior"])
    elif cumulative and parsed["end"]:
        parsed["quarter"] = _last_quarter(_load_cumulative().get(symbol, []), parsed["end"], *cumulative)
    else:
        parsed["quarter"] = None
    return parsed


def _log_cumulative(entry):
    """ต่อท้าย f45_cumulative.csv — เลขเดิมของงวดเดิมไม่เขียนซ้ำ ฉบับแก้ไขต่อเป็นแถวใหม่ · คืน False ถ้าเขียนไม่ได้"""
    parsed = entry["f45_data"]
    cumulative, end = parsed.get("cumulative"), parsed.get("end")
    if not cumulative or not end:
        return True
    months, cur, prior = cumulative
    values = [str(round(cur / 1e6, 6)), str(round(prior / 1e6, 6))]
    same = [r for r in _load_cumulative().get(entry["symbol"], []) if (r["end"], r["months"]) == (end, months)]
    if same and [str(round(same[-1][k] / 1e6, 6)) for k in ("cur", "prior")] == values:
        return True
    is_new = not os.path.exists(_CUMULATIVE_PATH)
    try:
        with open(_CUMULATIVE_PATH, "a", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            if is_new:
                w.writerow(["news_datetime", "symbol", "period_end", "months", "profit_mb", "profit_prior_mb"])
            w.writerow([entry["datetime"].strftime("%Y-%m-%d %H:%M"), entry["symbol"], end, months, *values])
    except Exception as e:
        log.warning("เขียน f45_cumulative.csv ไม่ได้ (%s: %s) — %s จะลองใหม่รอบหน้า",
                    type(e).__name__, e, entry.get("symbol"))
        return False
    return True


# ── สะสมตัวเลขงบลงไฟล์ (ไว้วิเคราะห์ว่างบโต → drift แรงจริงไหม) ──

_RESULTS_PATH = os.path.join(_BASE_DIR, "earnings_results.csv")
_FILINGS_PATH = os.path.join(_BASE_DIR, "filings_log.csv")


def _log_f45_result(entry):
    """ต่อท้าย earnings_results.csv — กันซ้ำด้วย (หุ้น, งวด, ปี)
    เพราะคำสั่ง "ข่าวงบ" อ่าน F45 ฉบับเดิมซ้ำได้หลายรอบ

    บริษัทยื่นฉบับแก้ไขได้ (ตัวเลข/สรุปเปลี่ยนจากที่บันทึกไว้) — เคสนั้น
    ต่อท้ายเป็นแถวใหม่แทนการ skip: ไฟล์ยัง append-only (เก็บประวัติว่า
    เคยประกาศผิด) และฝั่งอ่าน (สรุปงบเช้า/ยืนยันรอบเช้า) เลือกแถว
    news_datetime ล่าสุดต่อ symbol อยู่แล้ว จึงได้เลขแก้ไขเองอัตโนมัติ"""
    parsed = entry.get("f45_data")
    if not parsed:
        return True  # ไม่มีตัวเลขให้เขียน = ไม่ใช่ความล้มเหลว
    if not _log_cumulative(entry):
        return False  # เลขสะสมหาย = แยกไตรมาส 4 ของปีนั้นไม่ได้อีก → ให้ผู้เรียกคงในคิวลองใหม่ทั้งชุด
    key = (entry["symbol"], parsed.get("period") or "", str(parsed.get("year") or ""))
    new_vals = (f"{parsed['profit_cur'] / 1e6:.2f}",
                f"{parsed['profit_prior'] / 1e6:.2f}",
                entry.get("f45") or "")
    last_match = None  # ยื่นแก้ไขได้หลายครั้ง — ต้องเทียบกับฉบับล่าสุดของงวดนี้
    try:
        with open(_RESULTS_PATH, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                if (r["symbol"], r["period"], r["year"]) == key:
                    last_match = r
    except OSError:
        pass  # ไฟล์ไม่มี/อ่านไม่ได้ (เช่น Excel ล็อค) — เทียบไม่ได้ก็ลองเขียนไปเลย
    if last_match is not None and new_vals == (
            last_match.get("profit_mb") or "",
            last_match.get("profit_prior_mb") or "",
            last_match.get("summary") or ""):
        return True  # ฉบับเดิมถูกอ่านซ้ำ — ไม่ใช่ฉบับแก้ไข (ไฟล์มีเลขนี้แล้ว)
    is_new = not os.path.exists(_RESULTS_PATH)
    try:
        with open(_RESULTS_PATH, "a", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            if is_new:
                w.writerow(["news_datetime", "symbol", "period", "year",
                            "profit_mb", "profit_prior_mb", "yoy_pct", "summary"])
            g = f45_growth_pct(parsed)
            w.writerow([
                entry["datetime"].strftime("%Y-%m-%d %H:%M"),
                entry["symbol"],
                parsed.get("period") or "",
                parsed.get("year") or "",
                new_vals[0],
                new_vals[1],
                f"{g:.1f}" if g is not None else "",
                new_vals[2],
            ])
    except Exception as e:
        # ไฟล์เปิดค้างใน Excel ฯลฯ — อย่าให้ล้มการแจ้งเตือน แต่ต้องไม่เงียบ:
        # ผู้เรียกคงตัวนี้ไว้ในคิว f45_backlog ลองเขียนใหม่รอบหน้า
        log.warning("เขียน earnings_results.csv ไม่ได้ (%s: %s) — %s จะลองใหม่รอบหน้า",
                    type(e).__name__, e, entry.get("symbol"))
        return False
    return True


def _log_filing(news_datetime, symbol, kinds):
    """ต่อท้าย filings_log.csv — บันทึกดิบว่าใครแจ้งงบเมื่อไหร่ (ทุกข่าวงบ
    ที่ยังไม่เคยเห็น รวมข่าวเก่าเกิน max_age_hours ด้วย) ใช้ทำสรุปงบเช้า
    หนึ่งแถวต่อหนึ่งข่าว — หุ้นเดียวแจ้งหลายข่าวจะมีหลายแถว"""
    is_new = not os.path.exists(_FILINGS_PATH)
    try:
        with open(_FILINGS_PATH, "a", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            if is_new:
                w.writerow(["news_datetime", "symbol", "kinds"])
            w.writerow([
                news_datetime.strftime("%Y-%m-%d %H:%M"),
                symbol,
                "/".join(kinds),
            ])
    except Exception as e:
        # ไฟล์เปิดค้างใน Excel ฯลฯ — อย่าให้ล้มการแจ้งเตือน แต่ต้องไม่เงียบ:
        # ผู้เรียกไม่ mark seen แล้วปล่อยรอบถัดไป retry (แถวหายจาก filings_log
        # = หายจากสรุปงบเช้า + สแกนโหมดข่าว ถาวร)
        log.warning("เขียน filings_log.csv ไม่ได้ (%s: %s) — %s จะลองใหม่รอบหน้า",
                    type(e).__name__, e, symbol)
        return False
    return True


# ── คิว F45 ที่ยังไม่ได้อ่านตัวเลข (วันพีคเกินโควตาต่อรอบ) ──────
# เดิมข่าวถูก mark "เห็นแล้ว" ทันทีแต่อ่านรายละเอียดได้แค่ F45_DETAIL_MAX
# ฉบับ/รอบ → ตัวที่เกินไม่มีวันได้ตัวเลข (ไม่เข้าสรุปงบเช้า/ยืนยันรอบเช้า)
# แก้ด้วยคิวถาวร: ตัวที่เกิน (หรือโหลดหน้าไม่สำเร็จ) เข้าคิวไว้ทยอยอ่าน
# รอบถัดไปจนหมด — ตัวเลขแค่มาช้า ไม่หายอีก

_F45_BACKLOG_PATH = os.path.join(_BASE_DIR, "f45_backlog.json")
F45_BACKLOG_MAX_TRIES = 3   # โหลดหน้าล้มเหลวได้กี่ครั้งก่อนตัดทิ้ง (ลิงก์ตาย)
F45_BACKLOG_MAX_DAYS = 7    # เก็บคิวไว้นานสุดกี่วัน (เท่ากรอบ news_seen)


def _load_f45_backlog():
    try:
        with open(_F45_BACKLOG_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_f45_backlog(backlog):
    # ตัดตัวที่เก่าเกินกรอบ / ลองครบโควตาแล้ว ออกตอนบันทึก
    cutoff = (datetime.datetime.now(_BKK)
              - datetime.timedelta(days=F45_BACKLOG_MAX_DAYS)).isoformat()
    pruned = {sym: it for sym, it in backlog.items()
              if it.get("datetime", "") >= cutoff
              and it.get("tries", 0) < F45_BACKLOG_MAX_TRIES}
    try:
        stock_core.save_json_atomic(_F45_BACKLOG_PATH, pruned)
    except Exception:
        pass


def _backlog_put(backlog, sym, url, dt, failed=False, corrected=False):
    """เพิ่ม/อัปเดตหุ้นในคิว — ฉบับใหม่สุดชนะ (บริษัทยื่นแก้ไขได้)
    failed=True คือเพิ่งโหลดหน้าไม่สำเร็จ → นับครั้งไว้ตัดตอนครบโควตา
    corrected ติดไปกับฉบับในคิว — ป้าย 📝 ต้องไม่หายแม้อ่านข้ามรอบ"""
    item = backlog.setdefault(sym, {"tries": 0})
    item["url"] = url
    item["datetime"] = dt.isoformat()
    item["corrected"] = corrected
    if failed:
        item["tries"] = item.get("tries", 0) + 1


def _queue_late_f45(late, by_symbol):
    """ส่ง F45 ที่เก่าเกินกรอบแจ้งเตือนเข้าคิว f45_backlog — ได้ตัวเลขลง earnings_results
    แบบเงียบ ๆ ด้วยโควตาที่เหลือของรอบนี้/รอบถัดไป (ทางเดียวกับตัวที่เกินโควตาวันพีค)

    ข้ามหุ้นที่รอบนี้มี F45 ฉบับใหม่กว่าอยู่แล้ว (by_symbol) หรือคิวมีฉบับใหม่กว่า
    หมายเหตุ: คิวเก็บ F45_BACKLOG_MAX_DAYS วันนับจากเวลาข่าว — ข่าวเก่ากว่านั้นใช้ backfill_f45
    """
    if not late:
        return
    backlog = _load_f45_backlog()
    for sym, it in late.items():
        if by_symbol.get(sym, {}).get("f45_url"):
            continue
        if backlog.get(sym, {}).get("datetime", "") >= it["datetime"].isoformat():
            continue
        _backlog_put(backlog, sym, it["url"], it["datetime"],
                     corrected="(แก้ไข" in it["headline"])
    _save_f45_backlog(backlog)


def _attach_f45_summaries(by_symbol):
    """เติมสรุปตัวเลข F45 ("f45"/"f45_data") ให้หุ้นที่มีข่าว F45
    และบันทึกตัวเลขลง earnings_results.csv

    โควตาที่เหลือในรอบ (วันเงียบ) ใช้ล้างคิว f45_backlog ของรอบก่อนๆ
    — ตัวเลขจากคิวลง earnings_results.csv อย่างเดียว (แจ้งเตือนของมัน
    ผ่านไปแล้วตอนข่าวเข้าครั้งแรก)"""
    targets = {sym: e["f45_url"] for sym, e in by_symbol.items() if e.get("f45_url")}
    backlog = _load_f45_backlog()
    if not targets and not backlog:
        return
    # จัดคิวเมื่อวันพีคเกินโควตา: หุ้นในลิสต์ติดตาม/universe ได้อ่านก่อน
    # ที่เหลือเรียงตามเวลาข่าวใหม่สุด (union ทุกคน — เป็นแค่ลำดับความสำคัญ)
    watch = set(stock_core.get_all_watched_symbols())
    uni = set(scanner.load_universe())
    ordered = sorted(
        targets,
        key=lambda s: (0 if (s in watch or s in uni) else 1,
                       -by_symbol[s]["datetime"].timestamp()),
    )
    take = ordered[:F45_DETAIL_MAX]
    for sym in ordered[F45_DETAIL_MAX:]:  # เกินโควตารอบนี้ → เข้าคิว
        _backlog_put(backlog, sym, targets[sym], by_symbol[sym]["datetime"],
                     corrected=by_symbol[sym].get("f45_corrected", False))
    # โควตาที่เหลือหยิบจากคิวเก่ามาอ่าน — ข้ามตัวที่อ่านรอบนี้อยู่แล้ว
    spare = [s for s in backlog
             if s not in targets][: max(0, F45_DETAIL_MAX - len(take))]
    urls = ([targets[s] for s in take]
            + [backlog[s]["url"] for s in spare])
    if not urls:
        _save_f45_backlog(backlog)
        return
    try:
        details = fetch_news_details(urls)
    except Exception:
        _save_f45_backlog(backlog)  # คิวที่เพิ่งเพิ่มต้องไม่หาย
        return  # อ่านรายละเอียดไม่ได้ ไม่เป็นไร — แจ้งเตือนแบบไม่มีตัวเลขแทน
    for sym in take:
        text = details.get(targets[sym])
        if not text:
            # โหลดหน้าไม่สำเร็จ → เข้าคิวลองใหม่รอบหน้า
            _backlog_put(backlog, sym, targets[sym], by_symbol[sym]["datetime"],
                         failed=True,
                         corrected=by_symbol[sym].get("f45_corrected", False))
            continue
        parsed = _read_f45(sym, text, by_symbol[sym]["datetime"])
        if not parsed:
            backlog.pop(sym, None)  # อ่านเนื้อหาได้แต่ parse ไม่ได้ — ไม่ลองซ้ำ
            continue
        summary = format_f45_summary(parsed)
        if by_symbol[sym].get("f45_corrected"):
            summary += " (📝 ฉบับแก้ไข)"
        by_symbol[sym]["f45"] = summary
        by_symbol[sym]["f45_data"] = parsed
        if _log_f45_result(by_symbol[sym]):
            backlog.pop(sym, None)  # ตัวเลขลงไฟล์แล้ว — พ้นคิว
        else:
            # เขียน earnings_results ไม่ได้ (เช่น Excel ล็อค) — เข้าคิวลองเขียน
            # รอบหน้า (ไม่นับ tries: ไม่ใช่ลิงก์ตาย แค่ไฟล์ไม่ว่าง — แจ้งเตือน
            # รอบนี้ยังมีตัวเลขให้ผู้ใช้ตามปกติ)
            _backlog_put(backlog, sym, targets[sym], by_symbol[sym]["datetime"],
                         corrected=by_symbol[sym].get("f45_corrected", False))
    for sym in spare:
        item = backlog[sym]
        text = details.get(item["url"])
        if not text:
            item["tries"] = item.get("tries", 0) + 1
            continue
        try:
            dt = datetime.datetime.fromisoformat(item["datetime"])
        except (KeyError, ValueError):
            dt = datetime.datetime.now(_BKK)
        parsed = _read_f45(sym, text, dt)
        if not parsed:
            del backlog[sym]  # อ่านเนื้อหาได้แต่ parse ไม่ได้ — ไม่ลองซ้ำ
            continue
        summary = format_f45_summary(parsed)
        if item.get("corrected"):
            summary += " (📝 ฉบับแก้ไข)"
        if _log_f45_result({"symbol": sym, "datetime": dt,
                            "f45": summary,
                            "f45_data": parsed}):
            del backlog[sym]
        # เขียนล้ม → คงในคิว (ไม่นับ tries) ลองเขียนรอบหน้า
    _save_f45_backlog(backlog)


# ── แยกประเภทข่าว "งบออกแล้ว" ───────────────────────────────────

def classify_earnings_news(headline: str):
    """คืนชนิดข่าวงบ หรือ None ถ้าไม่เกี่ยว

    ระวังข่าวหลอก เช่น "ชี้แจงกรณีงบการเงิน..." (คำถามจาก ตลท.)
    จึงเช็ค "งบการเงิน" เฉพาะตอนขึ้นต้นหัวข้อเท่านั้น
    """
    h = headline.strip()
    if "สรุปผลการดำเนินงาน" in h:
        return "F45"
    if h.startswith("งบการเงิน"):
        return "งบการเงิน"
    if "คำอธิบายและวิเคราะห์ของฝ่ายจัดการ" in h or "MD&A" in h.upper():
        return "MD&A"
    return None


def _is_f45_form(headline: str) -> bool:
    """ฉบับที่มีตารางตัวเลขให้อ่าน — บางบริษัท (PTT, KBANK) ลงเอกสารอีกฉบับหัวข้อ "สรุปผลการดำเนินงานของธนาคาร…"
    คู่กันในนาทีเดียว เดิมบอทเปิดฉบับนั้นแล้วไม่เคยได้ตัวเลข"""
    return "(F45)" in headline


# ── สถานะข่าวที่เห็นแล้ว (กันแจ้งซ้ำ) ───────────────────────────

def _load_seen():
    try:
        with open(_SEEN_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_seen(seen, complete=True):
    """บันทึกข่าวที่เห็นแล้ว — mtime ของไฟล์คือ "เวลาที่เก็บข่าวครบล่าสุด" (poll_days_back /
    news_data_age_hours อ่าน)

    complete=False = รอบนี้มีข่าวที่เขียน filings_log ไม่สำเร็จ (ยังไม่ถูกจดว่าเห็นแล้ว ต้องลองใหม่):
    ยังบันทึกแถวที่เขียนสำเร็จ (ไม่งั้นรอบหน้าเขียนซ้ำ/แจ้งซ้ำ) แต่ *คงเวลาไฟล์เดิม* — ถ้าปล่อยให้ขยับ
    poll_days_back() จะคืน 0 แล้วรอบถัดไปดึงเฉพาะวันนี้ ข่าวของเมื่อวานที่เขียนไม่ได้ไม่ถูกลองใหม่อีกเลย
    (ถดถอยจาก b1ace59 — รีวิว 29 พ.ย. 2026 T-A) · ยังไม่เคยมีไฟล์ = ถือว่าครบล่าสุดเมื่อวาน (ดึงย้อน 1 วันต่อ)
    """
    # เก็บเฉพาะ 7 วันล่าสุด กันไฟล์โตไม่จำกัด
    cutoff = (datetime.datetime.now(_BKK) - datetime.timedelta(days=7)).isoformat()
    pruned = {k: v for k, v in seen.items() if v >= cutoff}
    try:
        keep = os.path.getmtime(_SEEN_PATH)
    except OSError:
        keep = time.time() - 86400
    try:
        stock_core.save_json_atomic(_SEEN_PATH, pruned)
        if not complete:
            os.utime(_SEEN_PATH, (keep, keep))
    except Exception:
        pass


def last_complete_fetch():
    """เวลาที่ดึงข่าวครบรอบล่าสุด (mtime ของ news_seen.json — ดู _save_seen) · None = ยังไม่เคยดึง"""
    try:
        return datetime.datetime.fromtimestamp(os.path.getmtime(_SEEN_PATH), _BKK)
    except OSError:
        return None


def news_data_age_hours():
    """อายุ (ชั่วโมง) ของข้อมูลข่าวรอบล่าสุดที่ "เก็บครบ" — ดูจาก mtime ของ
    news_seen.json ซึ่งขยับทุกครั้งที่ poll สำเร็จและเขียน filings_log ครบทุกแถว
    (แม้ไม่มีข่าวใหม่) · รอบที่มีแถวเขียนไม่สำเร็จไม่ขยับ (ดู _save_seen)

    ใช้สองที่: สแกนโหมดข่าวแจ้งงบเช็คว่าข้อมูลสดพอไหม และ news poll
    คำนวณว่าต้องดึงย้อนกี่วันเพื่ออุดช่องที่ขาด — คืน None ถ้ายังไม่เคยดึงเลย"""
    last = last_complete_fetch()
    return None if last is None else (time.time() - last.timestamp()) / 3600


POLL_MAX_DAYS_BACK = 7


def poll_days_back(now=None):
    """poll รอบถัดไปต้องดึงย้อนกี่วัน — นับเป็นวันปฏิทินจากรอบล่าสุดที่เก็บครบ (mtime news_seen.json —
    รอบที่เขียน filings_log ไม่ครบไม่นับ ดู _save_seen)

    0 = วันนี้เก็บครบไปแล้ว → เฉพาะข่าววันนี้ (เดิมดึง "เมื่อวาน+วันนี้" ทุกรอบ: วันพีคติดกัน
    รายการเกิน ~1,450 ข่าว API ตอบไม่ทัน 45 วิ — ค่ำ 13 พ.ย. 2026 ถ้าดึงเฉพาะวันนี้เหลือ ~700)
    1 = รอบแรกของวัน คลุมข่าวหลังรอบสุดท้ายของเมื่อวาน · มากกว่านั้น = อุดช่องที่บอทไม่ได้ดึง
    (ศุกร์→จันทร์ = 3) สูงสุด POLL_MAX_DAYS_BACK · ยังไม่เคยดึง = 1
    """
    last = last_complete_fetch()
    if last is None:
        return 1
    now = now or datetime.datetime.now(_BKK)
    return max(0, min(POLL_MAX_DAYS_BACK, (now.date() - last.date()).days))


# ── หน้าที่หลักสองแบบ ───────────────────────────────────────────

def check_new_earnings_news(max_age_hours: float = 14, days_back: int = 1):
    """สำหรับ job อัตโนมัติ: คืนเฉพาะข่าวงบ "ที่ยังไม่เคยเห็น"
    จัดกลุ่มต่อหุ้น [{symbol, datetime, kinds, headlines}]

    ทุกข่าวงบที่เจอ (ใหม่หรือเก่า) จะถูกบันทึกวันงบเข้าระบบเสมอ
    แต่แจ้งเตือนเฉพาะข่าวอายุไม่เกิน max_age_hours ชั่วโมง
    (กันสแปมย้อนหลังตอนเพิ่งเริ่มใช้ครั้งแรก)

    days_back ปกติ 1 วัน — โหมดเก็บตกหลังบอทปิดนานส่งค่ามากกว่านั้น
    """
    news = fetch_company_news(days_back=days_back)
    seen = _load_seen()
    now = datetime.datetime.now(_BKK)
    by_symbol = {}
    late_f45 = {}       # หุ้น → F45 ที่เก่าเกิน max_age_hours (ไม่แจ้ง แต่ต้องได้ตัวเลข)
    unwritten = 0       # ข่าวที่เขียน filings_log ไม่สำเร็จรอบนี้ (>0 = ห้ามขยับตัวบอกเวลา)
    for it in news:
        kind = classify_earnings_news(it["headline"])
        if kind is None or it["id"] in seen:
            continue
        stock_core.set_manual_earnings_date(it["symbol"], it["datetime"].date())
        if not _log_filing(it["datetime"], it["symbol"], [kind]):
            # เขียน filings_log ไม่ได้ (เช่น Excel เปิดค้าง) → ไม่ mark seen +
            # ไม่แจ้งรอบนี้ — รอบถัดไป (~10 นาที) เห็นข่าวนี้อีกและลองใหม่ทั้งชุด
            # (แจ้งช้าดีกว่าแถวหายถาวรจากสรุปงบเช้า/สแกนโหมดข่าว) · จะ "เห็นอีก" ได้ต่อเมื่อ
            # หน้าต่างดึงยังคลุมวันของข่าวนี้ → _save_seen ข้างล่างต้องไม่ขยับตัวบอกเวลา
            unwritten += 1
            continue
        seen[it["id"]] = it["datetime"].isoformat()
        if (now - it["datetime"]).total_seconds() / 3600 > max_age_hours:
            # ไม่แจ้ง (กันสแปมย้อนหลัง) แต่ตัวเลขงบต้องไม่หาย: เดิม continue ตรงนี้ทำให้ F45
            # ที่เก็บตกทีหลัง (ศุกร์ค่ำ→เช้าจันทร์ / หลังเครื่องปิดนาน / หลัง poll ล้มข้ามคืน)
            # ไม่เคยถูกอ่านเลย — ลูปไล่ใหม่→เก่า จึงเก็บฉบับแรกที่เจอ (= ใหม่สุด) ต่อหุ้น
            if _is_f45_form(it["headline"]) and it["url"] and it["symbol"] not in late_f45:
                late_f45[it["symbol"]] = it
            continue
        entry = by_symbol.setdefault(it["symbol"], {
            "symbol": it["symbol"],
            "datetime": it["datetime"],
            "kinds": [],
            "headlines": [],
        })
        if kind not in entry["kinds"]:
            entry["kinds"].append(kind)
        entry["headlines"].append(it["headline"])
        # บางบริษัทยื่น F45 หลายฉบับพร้อมกัน (เช่นแก้ไขงวดเก่า + งวดล่าสุด)
        # ลูปไล่จากข่าวใหม่ → เก่า จึงเก็บเฉพาะฉบับแรกที่เจอ (= ใหม่สุด)
        if _is_f45_form(it["headline"]) and "f45_url" not in entry:
            entry["f45_url"] = it["url"]
            # ป้ายฉบับแก้ไข — หัวข่าว SET ต่อท้ายด้วย "(แก้ไข)" เสมอ
            # ต้องตั้งคู่กับ f45_url เพื่อให้ป้ายตรงกับฉบับที่ถูกอ่านจริง
            entry["f45_corrected"] = "(แก้ไข" in it["headline"]
        if it["datetime"] > entry["datetime"]:
            entry["datetime"] = it["datetime"]
    _save_seen(seen, complete=not unwritten)
    _queue_late_f45(late_f45, by_symbol)
    _attach_f45_summaries(by_symbol)
    return sorted(by_symbol.values(), key=lambda x: x["datetime"], reverse=True)


def list_earnings_news(days_back: int = 1):
    """สำหรับคำสั่งเรียกดูเอง: คืนข่าวงบทั้งหมดในช่วง (เห็นแล้วก็แสดง)
    จัดกลุ่มต่อหุ้น พร้อมบันทึกวันงบเข้าระบบให้ด้วย"""
    news = fetch_company_news(days_back=days_back)
    by_symbol = {}
    for it in news:
        kind = classify_earnings_news(it["headline"])
        if kind is None:
            continue
        stock_core.set_manual_earnings_date(it["symbol"], it["datetime"].date())
        entry = by_symbol.setdefault(it["symbol"], {
            "symbol": it["symbol"],
            "datetime": it["datetime"],
            "kinds": [],
        })
        if kind not in entry["kinds"]:
            entry["kinds"].append(kind)
        if _is_f45_form(it["headline"]) and "f45_url" not in entry:
            entry["f45_url"] = it["url"]
            entry["f45_corrected"] = "(แก้ไข" in it["headline"]
        if it["datetime"] > entry["datetime"]:
            entry["datetime"] = it["datetime"]
    _attach_f45_summaries(by_symbol)
    return sorted(by_symbol.values(), key=lambda x: x["datetime"], reverse=True)


# ── อ่านย้อนหลังสำหรับ "สรุปงบเช้า" (ไม่ยิง Playwright เลย) ──────

def _row_quarter(r, cumulative):
    """(กำไรไตรมาสล่าสุด, ปีก่อน) ล้านบาท ของแถวใน earnings_results.csv — None = แยกไตรมาสไม่ได้"""
    cur, prior = float(r["profit_mb"]), float(r["profit_prior_mb"])
    if (r.get("period") or "").startswith("Q"):
        return cur, prior
    history = cumulative.get(r["symbol"], [])
    for own in reversed(history):              # แถวเลขสะสมของฉบับเดียวกัน (เขียนคู่กันใน _log_f45_result)
        if own["news_datetime"] == r["news_datetime"] and abs(own["cur"] / 1e6 - cur) < 0.01:
            quarter = _last_quarter(history, own["end"], own["months"], own["cur"], own["prior"])
            return (quarter[0] / 1e6, quarter[1] / 1e6) if quarter else None
    return None


def load_results_since(dt):
    """คืน list ของ dict จาก earnings_results.csv ที่ news_datetime >= dt
    (profit แปลงเป็น float, yoy_pct เป็น float หรือ None)

    profit_mb/profit_prior_mb/yoy_pct = เลขบนแบบฟอร์ม (งบปี = ทั้งปี) · ตัดสิน/เรียงลำดับให้ใช้
    quarter_mb (ไตรมาสล่าสุด, ปีก่อน), quarter_yoy และ strong แทน — quarter_mb เป็น None เมื่อแยกไตรมาสไม่ได้

    ไฟล์ไม่มี/อ่านพัง → คืนลิสต์ว่าง แถวเสียข้ามไปเงียบๆ ไม่ล้ม caller"""
    out = []
    cumulative = _load_cumulative()
    try:
        with open(_RESULTS_PATH, encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for r in reader:
                try:
                    news_dt = datetime.datetime.strptime(
                        r["news_datetime"], "%Y-%m-%d %H:%M").replace(tzinfo=_BKK)
                    if news_dt < dt:
                        continue
                    yoy = float(r["yoy_pct"]) if r.get("yoy_pct") else None
                    quarter = _row_quarter(r, cumulative)
                    growth = _growth_pct(*quarter) if quarter else None
                    if yoy is not None and r["period"].startswith("Q"):
                        growth = yoy          # คิดจากเลขเต็มไว้แล้ว — คิดใหม่จากล้านบาทที่ปัดเศษจะเพี้ยน
                    out.append({
                        "news_datetime": news_dt,
                        "symbol": r["symbol"],
                        "period": r.get("period") or "",
                        "year": r.get("year") or "",
                        "profit_mb": float(r["profit_mb"]),
                        "profit_prior_mb": float(r["profit_prior_mb"]),
                        "yoy_pct": yoy,
                        "summary": r.get("summary") or "",
                        "quarter_mb": quarter,
                        "quarter_yoy": growth,
                        "strong": _is_strong_quarter(quarter),
                    })
                except (KeyError, ValueError, TypeError):
                    continue  # แถวเสีย (คอลัมน์ขาด/parse ไม่ได้) — ข้าม
    except Exception:
        return []
    return out


FILING_BATCH_DAYS = 5        # เอกสารงบชุดเดียวกันห่างกันไม่เกินกี่วัน (MD&A/ฉบับแก้ไขมักตามมาวันถัดไป)


@functools.lru_cache(maxsize=1)
def _filing_times(path, mtime_ns, size):
    """{หุ้น: [เวลายื่น]} จาก filings_log.csv — อ่านใหม่เมื่อไฟล์เปลี่ยน (สแกนถามหลายร้อยตัวต่อรอบ)"""
    out = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            try:
                when = datetime.datetime.strptime(r["news_datetime"], "%Y-%m-%d %H:%M").replace(tzinfo=_BKK)
                out.setdefault(r["symbol"], []).append(when)
            except (KeyError, ValueError, TypeError):
                continue  # แถวเสีย — ข้าม
    return out


def results_filed_at(symbol, day):
    """เวลาที่ตลาดรู้งบ = ข่าวแรกของชุดเอกสารงบที่มีข่าวในวัน day

    วันงบที่จดไว้คือวันของข่าวล่าสุดในชุด: LHFG ส่ง F45 เย็น 20 ก.ค. 2026 แล้วส่ง MD&A ซ้ำเย็น 21 ก.ค.
    → ต้องย้อนไปหาฉบับแรก · None = วันนั้นไม่มีข่าว (วันงบจาก Yahoo/ผู้ใช้พิมพ์เอง) หรืออ่านไฟล์ไม่ได้"""
    try:
        st = os.stat(_FILINGS_PATH)
        times = _filing_times(_FILINGS_PATH, st.st_mtime_ns, st.st_size).get(symbol, [])
    except (OSError, ValueError, csv.Error):
        return None
    first = None
    for when in sorted(times, reverse=True):
        if when.date() > day:
            continue
        if first is None and when.date() < day:
            return None
        if first is not None and (first.date() - when.date()).days > FILING_BATCH_DAYS:
            break
        first = when
    return first


def load_filings_since(dt):
    """คืน {symbol: {"datetime": ..., "kinds": [...]}} จาก filings_log.csv
    ตั้งแต่ dt เป็นต้นมา — เก็บเวลาล่าสุดต่อ symbol พร้อมรวม kinds ทุกแถว

    ไฟล์ไม่มี/อ่านพัง → คืน dict ว่าง แถวเสียข้ามไปเงียบๆ ไม่ล้ม caller"""
    out = {}
    try:
        with open(_FILINGS_PATH, encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for r in reader:
                try:
                    news_dt = datetime.datetime.strptime(
                        r["news_datetime"], "%Y-%m-%d %H:%M").replace(tzinfo=_BKK)
                    if news_dt < dt:
                        continue
                    sym = r["symbol"]
                    kinds = [k for k in (r.get("kinds") or "").split("/") if k]
                except (KeyError, ValueError, TypeError):
                    continue  # แถวเสีย — ข้าม
                entry = out.setdefault(sym, {"datetime": news_dt, "kinds": []})
                for k in kinds:
                    if k not in entry["kinds"]:
                        entry["kinds"].append(k)
                if news_dt > entry["datetime"]:
                    entry["datetime"] = news_dt
    except Exception:
        return {}
    return out


# ── เติมตัวเลข F45 ที่หาย (รันมือ) ───────────────────────────────

def backfill_f45(since, until=None, *, log_fn=print):
    """เติมตัวเลข F45 ให้บริษัทที่ filings_log บอกว่ายื่นแล้ว แต่ earnings_results ยังไม่มีแถว

    since/until = วันที่ข่าว (date) · "ไม่มีแถว" = ไม่มีแถวของหุ้นนั้นที่ news_datetime >= since
    ดึงรายการข่าวทีละวัน (ทั้งฤดูในคำขอเดียวเกินทั้งเพดานเวลาและ PER_PAGE) เฉพาะวันที่มีตัวขาด
    แล้วอ่านหน้า F45 รอบละ F45_DETAIL_MAX ฉบับ · เขียนผ่าน _log_f45_result ตัวเดิม (เวลาข่าวจริง,
    กันซ้ำด้วย หุ้น+งวด+ปี → รันซ้ำได้) · ไม่แจ้งเตือน ไม่แตะ news_seen/คิว backlog
    ควรรันตอนบอทไม่ได้ poll ข่าว (นอก 07:00–09:45 / 17:00–21:45 หรือเสาร์-อาทิตย์)
    คืนรายงาน dict: missing / written / unparsed / no_page / not_in_list / failed_days
    """
    start = datetime.datetime.combine(since, datetime.time(0, 0), _BKK)
    until = until or datetime.datetime.now(_BKK).date()
    have = {r["symbol"] for r in load_results_since(start)}
    need = {}                               # วัน → {หุ้นที่ยื่น F45 วันนั้นและยังไม่มีตัวเลข}
    try:
        with open(_FILINGS_PATH, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                day = (r.get("news_datetime") or "")[:10]
                sym = r.get("symbol") or ""
                if ("F45" not in (r.get("kinds") or "").split("/") or sym in have
                        or not since.isoformat() <= day <= until.isoformat()):
                    continue
                need.setdefault(day, set()).add(sym)
    except OSError:
        pass
    missing = set().union(*need.values()) if need else set()
    rep = {"missing": len(missing), "written": 0, "unparsed": [], "no_page": [],
           "not_in_list": [], "failed_days": []}
    done = set()                            # ได้ตัวเลข/รู้ผลแล้ว — หุ้นเดียวยื่นหลายวันไม่อ่านซ้ำ
    for day in sorted(need, reverse=True):  # ใหม่→เก่า: ฉบับล่าสุดของแต่ละหุ้นได้อ่านก่อน
        want = need[day] - done
        if not want:
            continue
        try:
            news = fetch_company_news(days_back=0, end=datetime.date.fromisoformat(day))
        except Exception as e:
            log_fn(f"{day}: ดึงรายการข่าวไม่ได้ ({type(e).__name__}: {e})")
            rep["failed_days"].append(day)
            continue
        picks = {}                          # หุ้น → ข่าว F45 ใหม่สุดของวันนั้น (news เรียงใหม่→เก่า)
        for it in news:
            if (it["symbol"] in want and it["symbol"] not in picks and it["url"]
                    and _is_f45_form(it["headline"])):
                picks[it["symbol"]] = it
        log_fn(f"{day}: ขาด {len(want)} · เจอ F45 ในรายการข่าว {len(picks)}")
        syms = sorted(picks)
        for i in range(0, len(syms), F45_DETAIL_MAX):
            batch = syms[i:i + F45_DETAIL_MAX]
            try:
                details = fetch_news_details([picks[s]["url"] for s in batch])
            except Exception as e:
                log_fn(f"{day}: อ่านหน้า F45 ไม่ได้ ({type(e).__name__}: {e})")
                details = {}
            for sym in batch:
                it = picks[sym]
                text = details.get(it["url"])
                if not text:
                    rep["no_page"].append(sym)
                    continue
                parsed = _read_f45(sym, text, it["datetime"])
                if not parsed:
                    rep["unparsed"].append(sym)
                    done.add(sym)
                    continue
                summary = format_f45_summary(parsed)
                if "(แก้ไข" in it["headline"]:
                    summary += " (📝 ฉบับแก้ไข)"
                if _log_f45_result({"symbol": sym, "datetime": it["datetime"],
                                    "f45": summary, "f45_data": parsed}):
                    rep["written"] += 1
                    done.add(sym)
    known = done | set(rep["no_page"])
    rep["not_in_list"] = sorted(missing - known)
    rep["unparsed"].sort()
    rep["no_page"] = sorted(set(rep["no_page"]) - done)
    return rep


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--backfill":
        # python set_news.py --backfill 2026-10-15 [2026-11-20]
        _since = datetime.date.fromisoformat(sys.argv[2])
        _until = datetime.date.fromisoformat(sys.argv[3]) if len(sys.argv) > 3 else None
        print(f"\nเติมตัวเลข F45 ที่หาย ตั้งแต่ {_since} (อ่านทีละวัน ใช้เวลาหลายนาที)...\n")
        _rep = backfill_f45(_since, _until)
        print(f"\nขาด {_rep['missing']} บริษัท · เติมได้ {_rep['written']}")
        for _k, _label in (("unparsed", "อ่านหน้าได้แต่แกะตัวเลขไม่ได้"),
                           ("no_page", "โหลดหน้าไม่สำเร็จ"),
                           ("not_in_list", "ไม่เจอ F45 ในรายการข่าว"),
                           ("failed_days", "วันที่ดึงรายการข่าวไม่ได้")):
            if _rep[_k]:
                print(f"{_label} ({len(_rep[_k])}): {' '.join(_rep[_k])}")
        sys.exit(0)
    print("\nกำลังเช็คข่าว SET (~15-30 วินาที)...\n")
    rows = list_earnings_news(days_back=2)
    if not rows:
        print("ไม่พบบริษัทแจ้งผลประกอบการใน 2 วันล่าสุด")
    for r in rows:
        print(f"  {r['datetime']:%d/%m %H:%M}  {r['symbol']:<10} {'/'.join(r['kinds'])}")
        if r.get("f45"):
            print(f"  {'':<18}{r['f45']}")
    print(f"\nรวม {len(rows)} บริษัท (บันทึกวันงบเข้าระบบแล้ว)\n")
