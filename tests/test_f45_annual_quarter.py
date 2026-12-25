# -*- coding: utf-8 -*-
"""งบปี/ครึ่งปีมีแต่เลขสะสม → "งบโตแรง" ต้องตัดสินจากไตรมาสล่าสุด ไม่ใช่เลขทั้งปี

เหตุ (รีวิว 25 ธ.ค. 2026): F45 ประจำปีมีแต่คอลัมน์ 12 เดือน — FPT ทั้งปี +38% เข้าเกณฑ์ 🔥 ทั้งที่
ไตรมาส 4 ขาดทุน 88 ลบ. จากกำไร 268 ลบ. (9 เดือนแรกตลาดรู้ตั้งแต่ ส.ค.) · F45 ไตรมาส 3 มีเลข 9 เดือน
ในบรรทัดเดียวกันอยู่แล้ว → เก็บไว้ แล้วไตรมาส 4 = ทั้งปี − 9 เดือน ทั้งปีนี้และปีก่อน

ข้อความหน้า F45 ข้างล่างคัดจากหน้าจริงของ SET (FPT 6 ส.ค./6 พ.ย. 2026 · LHFG 15 ม.ค. 2026 · KKP 27 ส.ค. 2026)
"""
import asyncio
import csv
import datetime
import os
import sys
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import set_news  # noqa: E402
import telegram_bot as tb  # noqa: E402

BKK = ZoneInfo("Asia/Bangkok")

FPT_Q3 = """สรุปผลการดำเนินงานของ บจ. ไตรมาสที่ 3 (F45) (สอบทานแล้ว)
หลักทรัพย์ FPT
                     แบบสรุปผลการดำเนินงาน (F45)                      \t\t\t
(หน่วย : พันบาท)
งบการเงิน                              \t\t\t
                                   ไตรมาสที่ 3                 9 เดือน
                                      สอบทาน                    สอบทาน
สิ้นสุดวันที่\t\t\t            30 มิถุนายน                30 มิถุนายน
ปี       \t\t\t    2569         2568         2569         2568
กำไร (ขาดทุน) \t\t\t   496,350      644,152    2,099,922    1,192,825
ส่วนที่เป็นของผู้ถือ
หุ้นของบริษัทใหญ่ *
กำไร (ขาดทุน) \t\t\t      0.21         0.27         0.91         0.51
สุทธิ
ต่อหุ้น (บาท)
"""
FPT_FY = """สรุปผลการดำเนินงานของ บจ. ประจำปี (F45) (ตรวจสอบแล้ว)
หลักทรัพย์ FPT
                     แบบสรุปผลการดำเนินงาน (F45)                      \t\t\t
(หน่วย : พันบาท)
งบการเงิน                              \t\t\t
                                     12 เดือน
                                     ตรวจสอบ
สิ้นสุดวันที่\t\t\t     30 กันยายน
ปี       \t\t\t    2569         2568
กำไร (ขาดทุน) \t\t\t    2,011,770    1,460,758
ส่วนที่เป็นของผู้ถือ
หุ้นของบริษัทใหญ่ *
กำไร (ขาดทุน) \t\t\t         0.87         0.63
สุทธิ
ต่อหุ้น (บาท)
"""
LHFG_FY = (FPT_FY.replace("FPT", "LHFG").replace("30 กันยายน", "31 ธันวาคม")
           .replace("2569         2568", "2568         2567")
           .replace("2,011,770    1,460,758", "2,885,869    2,046,992"))
KKP_H1 = """สรุปผลการดำเนินงานของ บจ. งวดครึ่งปี (F45) (ตรวจสอบแล้ว)
หลักทรัพย์ KKP
                     แบบสรุปผลการดำเนินงาน (F45)                      \t\t\t
(หน่วย : พันบาท)
งบการเงิน                              \t\t\t
                                     6 เดือน
                                     ตรวจสอบ
สิ้นสุดวันที่\t\t\t    30 มิถุนายน
ปี       \t\t\t    2569         2568
กำไร (ขาดทุน) \t\t\t    4,077,581    2,471,021
ส่วนที่เป็นของผู้ถือ
หุ้นของบริษัทใหญ่ *
กำไร (ขาดทุน) \t\t\t         4.94         2.98
สุทธิ
ต่อหุ้น (บาท)
"""


def _q1(text, end, cur, prior):
    """แบบไตรมาส 1 มีแค่สองคอลัมน์ (ไม่มีเลขสะสมแยก)"""
    return (text.replace("งวดครึ่งปี", "ไตรมาสที่ 1").replace("6 เดือน", "ไตรมาสที่ 1")
            .replace("30 มิถุนายน", end).replace("4,077,581    2,471,021", f"{cur}    {prior}"))


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(set_news.stock_core, "set_manual_earnings_date", lambda *a, **k: None)
    monkeypatch.setattr(set_news.stock_core, "get_all_watched_symbols", lambda: [])
    monkeypatch.setattr(set_news.scanner, "load_universe", lambda: [])


@pytest.fixture
def file_f45(monkeypatch):
    """บริษัทยื่น F45 หนึ่งฉบับ ณ เวลา when → ผ่านทางเดินจริงทั้งหมดหลังโหลดหน้าเว็บ คืน entry ที่ใช้แจ้งเตือน"""
    def file(symbol, when, text):
        dt = datetime.datetime.strptime(when, "%Y-%m-%d %H:%M").replace(tzinfo=BKK)
        monkeypatch.setattr(set_news, "fetch_news_details", lambda urls, timeout_s=90: {u: text for u in urls})
        entry = {"symbol": symbol, "datetime": dt, "kinds": ["F45"], "headlines": [], "f45_url": f"u/{symbol}/{when}"}
        set_news._log_filing(dt, symbol, ["F45"])
        set_news._attach_f45_summaries({symbol: entry})
        return entry
    return file


def _strong(entry):
    return set_news.f45_is_strong(entry["f45_data"])


# ── ไตรมาส 4 = ทั้งปี − 9 เดือน ───────────────────────────────────

def test_annual_growth_from_the_first_nine_months_is_not_strong(file_f45):
    """FPT จริง: ทั้งปี +38% แต่ไตรมาส 4 พลิกเป็นขาดทุน 88.2 ลบ. → ห้ามติด 🔥 และต้องเห็นทั้งสองเลข"""
    file_f45("FPT", "2026-08-06 17:44", FPT_Q3)
    fy = file_f45("FPT", "2026-11-06 19:20", FPT_FY)
    assert not _strong(fy)
    assert "Q4/2569: พลิกเป็นขาดทุน 88.2 ลบ." in fy["f45"]
    assert "ทั้งปี: กำไร 2,011.8 ลบ. (+38% YoY)" in fy["f45"]


def test_annual_with_a_strong_last_quarter_is_strong(file_f45):
    """ทั้งปี +5% (ไม่ถึงเกณฑ์) แต่ไตรมาส 4 = 100 เทียบ 50 ลบ. → 🔥 (เกณฑ์เดิมมองไม่เห็น)"""
    file_f45("FPT", "2026-08-06 17:44", FPT_Q3.replace("2,099,922    1,192,825", "  950,000      950,000"))
    fy = file_f45("FPT", "2026-11-06 19:20", FPT_FY.replace("2,011,770    1,460,758", "1,050,000    1,000,000"))
    assert _strong(fy)
    assert "Q4/2569: กำไร 100.0 ลบ. (+100% YoY)" in fy["f45"]


def test_annual_without_nine_month_figures_is_never_strong(file_f45):
    """LHFG 15 ม.ค. 2026 ทั้งปี +41%: ไม่มีเลข 9 เดือน = ไม่รู้ไตรมาส 4 → ไม่ติด 🔥 และบอกว่าเป็นเลขทั้งปี"""
    fy = file_f45("LHFG", "2026-01-15 18:19", LHFG_FY)
    assert not _strong(fy)
    assert fy["f45"] == "งบปี/2568: กำไร 2,885.9 ลบ. (+41% YoY) • แยก Q4 ไม่ได้ (ไม่มีเลข 9 เดือน)"


def test_quarterly_forms_are_judged_exactly_as_before(file_f45):
    q3 = file_f45("FPT", "2026-08-06 17:44", FPT_Q3)
    assert not _strong(q3)                                               # 496 เทียบ 644
    assert q3["f45"] == "Q3/2569: กำไร 496.4 ลบ. (-23% YoY)"
    up = file_f45("AAA", "2026-08-06 17:45", FPT_Q3.replace("496,350      644,152", "840,000      644,152"))
    assert _strong(up)                                                   # +30.4%


# ── จับคู่งวดให้ถูก: ปีในแบบฟอร์มบริษัทกรอกเอง ไม่เหมือนกัน ────────

@pytest.mark.parametrize("q3_year", ["2569         2568         2569         2568",     # ปีปฏิทินของวันสิ้นงวด (TSTH)
                                     "2570         2569         2570         2569"])    # ปีบัญชี (PTL)
def test_fiscal_year_ending_march_matches_its_own_nine_months(file_f45, q3_year):
    """ปีบัญชีจบ มี.ค. 2570: 9 เดือนจบ ธ.ค. 2569 — ปีบนสองแบบไม่ตรงกัน ต้องจับคู่ด้วยเดือนสิ้นงวด"""
    file_f45("BTS", "2027-02-12 17:30",
             FPT_Q3.replace("30 มิถุนายน", "31 ธันวาคม")
             .replace("2569         2568         2569         2568", q3_year))
    fy = file_f45("BTS", "2027-05-28 17:30",
                  FPT_FY.replace("30 กันยายน", "31 มีนาคม").replace("2569         2568", "2570         2569"))
    assert "พลิกเป็นขาดทุน 88.2 ลบ." in fy["f45"]


@pytest.mark.parametrize("nine_months_filed,annual_filed,annual_year", [
    ("2026-11-13", "2026-12-10", "2568         2567"),     # มี 9 เดือน 2569 แล้วเพิ่งยื่นงบปี 2568
    ("2026-11-13", "2027-03-10", "2568         2567"),     # งบปี 2568 ช้าข้ามปี — วันยื่นอย่างเดียวชี้ไปปี 2569
])
def test_nine_months_of_another_year_are_not_subtracted(file_f45, nine_months_filed, annual_filed, annual_year):
    """ยื่นงบปีเก่าช้า: 9 เดือนของปี 2569 ห้ามเอาไปลบจากงบปี 2568"""
    file_f45("ECF", f"{nine_months_filed} 17:30", FPT_Q3.replace("30 มิถุนายน", "30 กันยายน"))
    late = file_f45("ECF", f"{annual_filed} 17:30",
                    FPT_FY.replace("30 กันยายน", "31 ธันวาคม").replace("2569         2568", annual_year))
    assert not _strong(late)
    assert "Q4" not in late["f45"].split("•")[0]


def test_amended_nine_months_replace_the_first_version(file_f45):
    file_f45("FPT", "2026-08-06 17:44", FPT_Q3)
    file_f45("FPT", "2026-08-20 17:44", FPT_Q3.replace("2,099,922    1,192,825", "1,911,770    1,410,758"))
    fy = file_f45("FPT", "2026-11-06 19:20", FPT_FY)
    assert "Q4/2569: กำไร 100.0 ลบ. (+100% YoY)" in fy["f45"]


# ── แบบครึ่งปี (KKP, KKC, WSOL): เลขสะสมเหมือนกัน ─────────────────

def test_half_year_form_is_split_when_the_first_quarter_is_known(file_f45):
    """KKP จริง: 6 เดือน 4,077.6 − ไตรมาส 1 = ไตรมาส 2 2,122.1 เทียบ 1,409.4 ลบ. (+51%)"""
    file_f45("KKP", "2026-04-21 08:00", _q1(KKP_H1, "31 มีนาคม", "1,955,494", "1,061,619"))
    h1 = file_f45("KKP", "2026-08-27 12:34", KKP_H1)
    assert _strong(h1)
    assert "Q2/2569: กำไร 2,122.1 ลบ. (+51% YoY)" in h1["f45"]


def test_half_year_form_alone_is_not_strong(file_f45):
    """KKP 27 ส.ค. 2026: ครึ่งปี +65% เคยติด 🔥 ทั้งที่ไม่ใช่เลขไตรมาส"""
    h1 = file_f45("KKP", "2026-08-27 12:34", KKP_H1)
    assert not _strong(h1)
    assert h1["f45"] == "งวด 6 ด./2569: กำไร 4,077.6 ลบ. (+65% YoY) • แยก Q2 ไม่ได้ (ไม่มีเลข 3 เดือน)"


# ── ทั้งสามรายงานใช้คำตัดสินเดียวกัน ─────────────────────────────

FRI_AM = datetime.datetime(2026, 11, 9, 8, 55, tzinfo=BKK)               # จันทร์ถัดจากศุกร์ 6 พ.ย. ที่ FPT ยื่นงบปี


@pytest.fixture
def annual_filers(file_f45):
    """ศุกร์ค่ำ: FPT (ทั้งปี +38%, Q4 ขาดทุน) · UPQ4 (ทั้งปี +5%, Q4 +100%) · TURN (Q4 พลิกเป็นกำไร) · NO9M (ทั้งปี +38%)"""
    def q3(cum):
        return FPT_Q3.replace("2,099,922    1,192,825", cum)

    def fy(cum):
        return FPT_FY.replace("2,011,770    1,460,758", cum)

    file_f45("FPT", "2026-08-06 17:44", FPT_Q3)
    file_f45("UPQ4", "2026-08-06 17:45", q3("950,000      950,000"))
    file_f45("TURN", "2026-08-06 17:46", q3("600,000      900,000"))
    return [file_f45("FPT", "2026-11-06 19:20", FPT_FY),
            file_f45("UPQ4", "2026-11-06 19:21", fy("1,050,000    1,000,000")),
            file_f45("TURN", "2026-11-06 19:22", fy("610,000      850,000")),      # ทั้งปี −28% · Q4 +10 จาก −50
            file_f45("NO9M", "2026-11-06 19:23", FPT_FY)]


def _section(text, mark):
    """บรรทัดในหมวดที่หัวข้อมี mark จนถึงบรรทัดว่าง"""
    lines = text.splitlines()
    i = next(n for n, line in enumerate(lines) if mark in line)
    return "\n".join(lines[i:lines.index("", i)])


def test_news_alert_fires_on_the_last_quarter(annual_filers):
    text = tb.build_news_alert_text(annual_filers)
    fire = {s for s in ("FPT", "UPQ4", "TURN", "NO9M")
            if any(f"<b>{s}</b>" in line and "🔥" in line for line in text.splitlines())}
    assert fire == {"UPQ4", "TURN"}


def test_morning_digest_groups_and_ranks_by_the_last_quarter(annual_filers):
    text, hot = tb.build_morning_digest(tb._digest_window_start(FRI_AM), FRI_AM)
    assert hot == ["TURN", "UPQ4"]                                       # พลิกเป็นกำไรขึ้นก่อน แล้วเรียง %YoY
    weak = _section(text, "ไม่เข้าเกณฑ์โตแรง")
    assert "FPT" in weak and "NO9M" in weak


def test_quarterly_rows_keep_the_growth_from_the_exact_figures(file_f45):
    """11 ส.ค. 2026 จริง: ONSENS +49.5% / SFLEX +48.9% — คิดใหม่จากล้านบาทที่ปัดแล้ว (1.37/0.92) ONSENS จะตกไปอยู่ล่าง"""
    file_f45("SFLEX", "2026-08-11 18:05", FPT_Q3.replace("496,350      644,152", " 79,160       53,150"))
    file_f45("ONSENS", "2026-08-11 17:54", FPT_Q3.replace("496,350      644,152", "  1,374          919"))
    _, hot = tb.build_morning_digest(datetime.datetime(2026, 8, 11, 9, 0, tzinfo=BKK),
                                     datetime.datetime(2026, 8, 12, 8, 55, tzinfo=BKK))
    assert hot == ["ONSENS", "SFLEX"]


def test_morning_confirm_only_checks_a_strong_last_quarter(annual_filers, monkeypatch):
    asked = []

    def price(symbol):
        asked.append(symbol)
        return {"day_change_pct": 3.0, "vol_ratio": 1.0, "gap_pct": 1.0}

    monkeypatch.setattr(tb.stock_core, "get_stock_data", price)
    tb.build_morning_confirm(FRI_AM.replace(hour=10, minute=30))
    assert asked == ["TURN", "UPQ4"]


# ── ไฟล์เลขสะสม ────────────────────────────────────────────────

def _rows(path):
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except OSError:
        return []


def test_results_file_keeps_its_columns_and_full_year_numbers(file_f45):
    """season_report.py อ่านไฟล์นี้ตามนิยามที่ล็อกไว้ — แถวงบปีต้องยังเป็นเลขทั้งปี คอลัมน์เดิม"""
    file_f45("FPT", "2026-08-06 17:44", FPT_Q3)
    file_f45("FPT", "2026-11-06 19:20", FPT_FY)
    q3, fy = _rows(set_news._RESULTS_PATH)
    assert list(fy) == ["news_datetime", "symbol", "period", "year", "profit_mb", "profit_prior_mb", "yoy_pct", "summary"]
    assert (q3["period"], q3["profit_mb"], q3["profit_prior_mb"]) == ("Q3", "496.35", "644.15")
    assert (fy["period"], fy["profit_mb"], fy["profit_prior_mb"], fy["yoy_pct"]) == ("งบปี", "2011.77", "1460.76", "37.7")


def test_reading_the_same_form_twice_adds_no_rows(file_f45):
    for _ in range(2):
        file_f45("FPT", "2026-08-06 17:44", FPT_Q3)
    assert len(_rows(set_news._RESULTS_PATH)) == 1
    assert len(_rows(set_news._CUMULATIVE_PATH)) == 1


def test_locked_cumulative_file_is_retried_not_lost(file_f45, monkeypatch, tmp_path):
    """Excel เปิดไฟล์เลขสะสมค้าง: ต้องเข้าคิวลองใหม่ — หายแล้วแยกไตรมาส 4 ของปีนั้นไม่ได้อีกเลย"""
    now = datetime.datetime.now(BKK).strftime("%Y-%m-%d %H:%M")          # คิวเก็บเฉพาะข่าวไม่กี่วันล่าสุด
    good = set_news._CUMULATIVE_PATH
    monkeypatch.setattr(set_news, "_CUMULATIVE_PATH", str(tmp_path))      # เขียนไม่ได้
    assert file_f45("FPT", now, FPT_Q3)["f45"]                            # แจ้งเตือนรอบนี้ยังมีตัวเลข
    assert list(set_news._load_f45_backlog()) == ["FPT"]
    monkeypatch.setattr(set_news, "_CUMULATIVE_PATH", good)
    set_news._attach_f45_summaries({})                                    # รอบถัดไป ไม่มีข่าวใหม่
    assert [r["symbol"] for r in _rows(good)] == ["FPT"]
    assert set_news._load_f45_backlog() == {}


# ── เลือกเอกสารให้ถูกฉบับ ─────────────────────────────────────────

F45_FORM = "สรุปผลการดำเนินงานของ บจ. ประจำปี (F45) (ก่อนตรวจสอบ)"
KBANK_OTHER = "สรุปผลการดำเนินงานของธนาคารและบริษัทย่อย สำหรับไตรมาส 4 และสำหรับปีสิ้นสุดวันที่ 31 ธันวาคม 2568"


@pytest.mark.parametrize("reader", ["check_new_earnings_news", "list_earnings_news"])
def test_f45_form_is_opened_not_the_lookalike_document(monkeypatch, reader):
    """KBANK 21 ม.ค. / PTT 12 พ.ย. ลงเอกสารหัวข้อคล้ายกันคู่กับ F45 — เดิมเปิดฉบับแรกในรายการซึ่งไม่ใช่แบบฟอร์ม"""
    now = datetime.datetime.now(BKK).replace(second=0, microsecond=0)
    opened = []

    def details(urls, timeout_s=90):
        opened.extend(urls)
        return {u: LHFG_FY for u in urls}

    monkeypatch.setattr(set_news, "fetch_news_details", details)
    monkeypatch.setattr(set_news, "fetch_company_news", lambda days_back=1: [
        {"id": "2", "symbol": "KBANK", "headline": KBANK_OTHER, "datetime": now, "url": "other"},
        {"id": "1", "symbol": "KBANK", "headline": F45_FORM, "datetime": now, "url": "form"}])
    out = getattr(set_news, reader)()
    assert opened == ["form"]
    assert "2,885.9" in out[0]["f45"]


def test_late_news_queues_the_f45_form_not_the_lookalike(monkeypatch):
    """ข่าวเก่าเกินกรอบแจ้งเตือน (เก็บตกวันจันทร์) ใช้กติกาเลือกฉบับเดียวกัน"""
    old = datetime.datetime.now(BKK) - datetime.timedelta(hours=30)
    opened = []
    monkeypatch.setattr(set_news, "fetch_news_details",
                        lambda urls, timeout_s=90: opened.extend(urls) or {u: LHFG_FY for u in urls})
    monkeypatch.setattr(set_news, "fetch_company_news", lambda days_back=1: [
        {"id": "2", "symbol": "KBANK", "headline": KBANK_OTHER, "datetime": old, "url": "other"},
        {"id": "1", "symbol": "KBANK", "headline": F45_FORM, "datetime": old, "url": "form"}])
    set_news.check_new_earnings_news(14, 2)
    assert opened == ["form"]
