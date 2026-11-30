# -*- coding: utf-8 -*-
"""แพ็ค 1 ของรีวิวรอบ 7 (docs/review-2026-11-29.md ของ Stock-lab §4.1) — บั๊กที่ยืนยันแล้ว 2 ข้อ

T-A  ข่าวที่ _log_filing เขียนไม่สำเร็จไม่ถูกจดว่าเห็นแล้ว (ถูก) แต่ _save_seen รันทุกรอบ → เวลาของ
     news_seen.json ขยับ → poll_days_back() คืน 0 → รอบถัดไปดึงเฉพาะวันนี้ ข่าวของเมื่อวานที่เขียน
     ไม่ได้ไม่ถูกลองใหม่อีกเลย (ถดถอยจาก b1ace59 — โค้ดเก่าดึง "เมื่อวาน+วันนี้" ทุกรอบจึงลองใหม่เอง)
T-G  พิมพ์ "เงา" ระหว่างตลาดเปิด: ลูปตัดสินจุดออกรวมแท่งวันนี้ที่ยังไม่ปิด แล้วเขียน shadow_log.csv ถาวร
"""
import datetime
import json
import os
import sys
from zoneinfo import ZoneInfo

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import set_news  # noqa: E402
import shadow    # noqa: E402

_BKK = ZoneInfo("Asia/Bangkok")


# ── T-A: รอบที่เขียน filings_log ไม่ครบ ต้องไม่ปิดหน้าต่างดึงย้อน ─────────

def _now():
    return datetime.datetime.now(_BKK)


def _seen_file_last_complete(dt, seen=None):
    """news_seen.json ที่ "เก็บครบล่าสุด" เมื่อ dt (mtime คือตัวบอกเวลาที่ poll_days_back อ่าน)"""
    with open(set_news._SEEN_PATH, "w", encoding="utf-8") as f:
        json.dump(seen or {}, f)
    os.utime(set_news._SEEN_PATH, (dt.timestamp(), dt.timestamp()))


def _item(nid, symbol, hours_ago):
    return {"id": nid, "symbol": symbol, "url": f"u-{nid}",
            "headline": "สรุปผลการดำเนินงาน ไตรมาส 3/2569",
            "datetime": _now() - datetime.timedelta(hours=hours_ago)}


def _poll(monkeypatch, items, fail=()):
    """check_new_earnings_news หนึ่งรอบ — หุ้นใน fail เขียน filings_log ไม่ได้ (Excel เปิดไฟล์ค้าง)"""
    monkeypatch.setattr(set_news, "fetch_company_news", lambda days_back=1: list(items))
    monkeypatch.setattr(set_news.stock_core, "set_manual_earnings_date", lambda *a, **k: None)
    monkeypatch.setattr(set_news, "_attach_f45_summaries", lambda by: None)
    monkeypatch.setattr(set_news, "_log_filing", lambda dt, sym, kinds: sym not in fail)
    return set_news.check_new_earnings_news()


def test_failed_filing_write_keeps_yesterday_in_the_next_poll_window(monkeypatch):
    """รอบแรกของวัน (ดึงย้อน 1 วัน) เขียนข่าวของเมื่อวานไม่ได้ → รอบถัดไปต้องยังดึงเมื่อวานด้วย"""
    _seen_file_last_complete(_now() - datetime.timedelta(days=1))
    assert set_news.poll_days_back() == 1
    out = _poll(monkeypatch, [_item("n1", "AOT", 10)], fail={"AOT"})
    assert out == [] and "n1" not in set_news._load_seen()
    assert set_news.poll_days_back() == 1, \
        "เดิมคืน 0 = รอบถัดไปดึงเฉพาะวันนี้ ข่าวเมื่อวานที่เขียนไม่ได้ไม่ถูกลองใหม่อีกเลย"


def test_complete_round_still_narrows_the_window_to_today(monkeypatch):
    """พฤติกรรมของ b1ace59 ต้องอยู่: เก็บครบแล้ววันนี้ = รอบถัดไปดึงเฉพาะวันนี้ (กันชนเพดานเวลาวันพีค)"""
    _seen_file_last_complete(_now() - datetime.timedelta(days=1))
    out = _poll(monkeypatch, [_item("n1", "AOT", 10)])
    assert [e["symbol"] for e in out] == ["AOT"]
    assert set_news.poll_days_back() == 0


def test_partial_round_saves_written_rows_but_keeps_the_window(monkeypatch):
    """แถวที่เขียนสำเร็จต้องถูกจดว่าเห็นแล้ว (ไม่งั้นรอบหน้าเขียนซ้ำ/แจ้งซ้ำ) — แต่ตัวบอกเวลาต้องไม่ขยับ"""
    _seen_file_last_complete(_now() - datetime.timedelta(days=1))
    out = _poll(monkeypatch, [_item("n1", "AOT", 10), _item("n2", "PTT", 9)], fail={"AOT"})
    assert [e["symbol"] for e in out] == ["PTT"]
    seen = set_news._load_seen()
    assert "n2" in seen and "n1" not in seen
    assert set_news.poll_days_back() == 1


def test_window_closes_once_the_retry_succeeds(monkeypatch):
    _seen_file_last_complete(_now() - datetime.timedelta(days=1))
    _poll(monkeypatch, [_item("n1", "AOT", 10)], fail={"AOT"})
    out = _poll(monkeypatch, [_item("n1", "AOT", 10)])            # ไฟล์ปลดล็อกแล้ว
    assert [e["symbol"] for e in out] == ["AOT"]
    assert "n1" in set_news._load_seen()
    assert set_news.poll_days_back() == 0


def test_failed_write_on_first_ever_poll_does_not_pretend_today_is_complete(monkeypatch):
    """ยังไม่เคยมี news_seen.json (ค่าเริ่ม = ดึงย้อน 1 วัน) — รอบแรกเขียนไม่ครบต้องไม่กลายเป็น 0"""
    assert not os.path.exists(set_news._SEEN_PATH)
    _poll(monkeypatch, [_item("n1", "AOT", 10), _item("n2", "PTT", 9)], fail={"AOT"})
    assert "n2" in set_news._load_seen()
    assert set_news.poll_days_back() >= 1


def test_news_age_reports_last_complete_round_not_last_fetch(monkeypatch):
    """ผลข้างเคียงที่ตั้งใจ: อายุข้อมูลข่าว (สถานะ / สแกนโหมดข่าว / เก็บตกตอนบูต) นับจากรอบที่ "เก็บครบ"
    ล่าสุด — ระหว่างที่ filings_log ยังเขียนไม่ได้ ข้อมูลยังไม่ครบจริง จึงไม่ควรดูสด"""
    _seen_file_last_complete(_now() - datetime.timedelta(hours=30))
    _poll(monkeypatch, [_item("n1", "AOT", 10)], fail={"AOT"})
    assert set_news.news_data_age_hours() > 29


# ── T-G: ไม้เงาไม่ตัดสินจุดออกจากแท่งที่ยังไม่ปิด ───────────────────────

def _hist(rows):
    """rows = [(วันที่, open, close)] เก่า→ใหม่"""
    return pd.DataFrame(
        {"Open": [r[1] for r in rows], "High": [max(r[1], r[2]) + 0.5 for r in rows],
         "Low": [min(r[1], r[2]) - 0.5 for r in rows], "Close": [r[2] for r in rows]},
        index=pd.to_datetime([r[0] for r in rows]))


ENTRY = {"scan_date": datetime.date(2026, 8, 27), "ticker": "AOT.BK",
         "earn_date": "2026-08-26", "stop": 60.0, "score": 9}
# เข้า 28 ส.ค. ที่ 62 · 31 ส.ค. ราคาลงไป 59 (ต่ำกว่า ⛔ 60)
DIP = _hist([("2026-08-28", 62.0, 62.5), ("2026-08-31", 61.0, 59.0)])


def test_simulate_does_not_stop_out_on_a_live_bar():
    """11:00 ราคาอยู่ใต้ ⛔ แต่แท่งยังไม่ปิด — กติกาคือ "ปิด" หลุด ⛔ จึงยังถือ (อาจเด้งกลับก่อนปิด)"""
    t = shadow._simulate(ENTRY, DIP, live_last=True)
    assert t["reason"] == "open"
    assert t["exit"] == 59.0 and t["exit_date"] == ""        # โชว์ราคาปัจจุบันได้ แต่ไม่ใช่จุดออก


def test_simulate_stops_out_once_the_bar_is_closed():
    t = shadow._simulate(ENTRY, DIP)
    assert (t["reason"], t["exit_date"], t["exit"]) == ("stop", "2026-08-31", 59.0)


def test_simulate_does_not_time_out_on_a_live_bar():
    """ครบ 20 วันทำการที่แท่งวันนี้ซึ่งยังไม่ปิด — ราคาออก "ครบเวลา" ต้องเป็นราคาปิดจริง ไม่ใช่ระหว่างวัน"""
    days = pd.bdate_range("2026-08-28", periods=shadow.HOLD_DAYS)
    hist = _hist([(d.date().isoformat(), 62.0, 63.0) for d in days])
    assert shadow._simulate(ENTRY, hist, live_last=True)["reason"] == "open"
    assert shadow._simulate(ENTRY, hist)["reason"] == "time"


def test_simulate_enters_at_todays_open_while_the_bar_is_live():
    """ราคาเปิดวันนี้เป็นของจริงแล้ว — ไม้เข้าได้ (และโชว์ในรายการถืออยู่) แค่ยังไม่ตัดสินจุดออก"""
    entry = {**ENTRY, "scan_date": datetime.date(2026, 8, 28)}
    t = shadow._simulate(entry, DIP, live_last=True)
    assert (t["reason"], t["entry_date"], t["entry"], t["days_held"]) == ("open", "2026-08-31", 61.0, 1)


def _write_scan_log():
    with open(shadow.SCAN_LOG_PATH, "w", encoding="utf-8-sig", newline="") as f:
        f.write("scan_date,ticker,earn_date,pre_earn_low,score\n"
                "2026-08-27,AOT.BK,2026-08-26,60.0,9\n")


def _update_at(monkeypatch, hour, minute, day=31, month=8):
    monkeypatch.setattr(shadow.stock_core, "fetch_history",
                        lambda ticker, period="1y", **kw: (ticker, DIP))
    return shadow.update_shadow(now=datetime.datetime(2026, month, day, hour, minute, tzinfo=_BKK))


def test_update_shadow_midday_keeps_trade_open_and_out_of_the_cache(monkeypatch):
    """คำสั่ง "เงา" 11:00: เดิมปิดไม้ที่ราคาระหว่างวันแล้วเขียน shadow_log.csv ถาวร (ไม่ถูกคิดใหม่อีก)"""
    _write_scan_log()
    res = _update_at(monkeypatch, 11, 0)
    assert [t["reason"] for t in res["open"]] == ["open"] and res["closed"] == []
    assert shadow.load_closed() == []


def test_update_shadow_after_close_records_the_stop(monkeypatch):
    """17:30 (รอบสแกนอัตโนมัติ) แท่งวันนี้ปิดแล้ว — ตัดสินและลง cache ตามเดิม"""
    _write_scan_log()
    res = _update_at(monkeypatch, 17, 30)
    assert [t["reason"] for t in res["closed"]] == ["stop"]
    assert [(t["exit_date"], t["exit"]) for t in shadow.load_closed()] == [("2026-08-31", 59.0)]


def test_update_shadow_next_morning_treats_yesterdays_bar_as_closed(monkeypatch):
    """เช้าวันถัดไปก่อนตลาดเปิด: แท่งสุดท้ายเป็นของเมื่อวาน = ปิดแล้ว ไม่เกี่ยวกับเวลาตอนนี้"""
    _write_scan_log()
    res = _update_at(monkeypatch, 9, 0, day=1, month=9)
    assert [t["reason"] for t in res["closed"]] == ["stop"]
