# -*- coding: utf-8 -*-
"""สรุปงบเช้า/ยืนยันรอบเช้าต้องมีข่าวเช้านี้ก่อนส่ง

เหตุ (รีวิว 25 ธ.ค. 2026): 22 ธ.ค. เครื่องเปิด 10:45 — เลยช่วงเฝ้าข่าวเช้า (07:00–09:45) แล้ว และข้อมูลข่าวอายุไม่ถึง
20 ชม. จึงไม่เข้าเงื่อนไขเก็บตก → ไม่มีใครดึงข่าวเช้านั้นเลย แต่สรุปงบเช้า 10:50 ส่งออกไปตามปกติโดยไม่มีบริษัทที่แจ้งงบเช้านั้น
ทางเดินจริงทั้งหมด แทนเฉพาะสองฟังก์ชันที่เปิดเบราว์เซอร์
"""
import asyncio
import datetime
import os
import sys
import threading
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import set_news  # noqa: E402
import telegram_bot as tb  # noqa: E402

BKK = ZoneInfo("Asia/Bangkok")
F45 = "สรุปผลการดำเนินงานของ บจ. ไตรมาสที่ 1 (F45) (สอบทานแล้ว)"
F45_PAGE = """แบบสรุปผลการดำเนินงาน (F45)
(หน่วย : พันบาท)
ไตรมาสที่ 1
สิ้นสุดวันที่\t\t\t 31 ตุลาคม
ปี       \t\t\t    2569         2568
กำไร (ขาดทุน) \t\t\t   150,000      100,000
"""


def _at(day, hhmm):
    return datetime.datetime.strptime(f"2026-12-{day} {hhmm}", "%Y-%m-%d %H:%M").replace(tzinfo=BKK)


class Morning:
    """เช้าหนึ่งวัน: ตั้งเวลา ตั้งข่าวบนเว็บ แล้วเรียก job จริง"""

    def __init__(self, monkeypatch):
        self.sent, self.fetches, self.web = [], [], []
        self.down = False
        self.during_fetch = lambda: None
        self._mp = monkeypatch
        self.ctx = SimpleNamespace(bot=SimpleNamespace(send_message=self._send))
        monkeypatch.setattr(set_news, "fetch_company_news", self._fetch)
        monkeypatch.setattr(set_news, "fetch_news_details", lambda urls, timeout_s=90: {u: F45_PAGE for u in urls})
        monkeypatch.setattr(set_news.scanner, "load_universe", lambda: [])
        monkeypatch.setattr(tb, "_load_chat_ids", lambda: [111])
        monkeypatch.setattr(tb.stock_core, "get_stock_data",
                            lambda s: {"day_change_pct": 3.0, "vol_ratio": 1.0, "gap_pct": 1.0})
        monkeypatch.setattr(tb, "_news_poll_lock", asyncio.Lock(), raising=False)
        for name, value in (("_news_fail_count", 0), ("_news_fail_alerted", False), ("_news_next_try", None),
                            ("_news_last_error", None), ("_news_recovery_sent", False)):
            monkeypatch.setattr(tb, name, value)
        tb._fail_counts.clear()
        tb._done.clear()

    async def _send(self, chat_id, text=None, **kwargs):
        self.sent.append(text)

    def _fetch(self, days_back=1):
        self.fetches.append(days_back)
        self.during_fetch()
        if self.down:
            raise set_news.SetNewsBlocked(403)
        return list(self.web)

    def now(self, when):
        class FakeDT(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return when.astimezone(tz)
        for mod in (tb, set_news):
            self._mp.setattr(mod, "datetime", SimpleNamespace(
                datetime=FakeDT, date=datetime.date, time=datetime.time, timedelta=datetime.timedelta))

    def last_fetch(self, when):
        set_news._save_seen({})
        os.utime(set_news._SEEN_PATH, (when.timestamp(), when.timestamp()))

    def files(self, symbol, when):
        """บริษัทแจ้งงบบนเว็บ SET ณ เวลา when (บอทยังไม่รู้จนกว่าจะดึง)"""
        self.web.insert(0, {"id": f"{symbol}{when}", "symbol": symbol, "headline": F45, "datetime": when,
                            "url": f"u/{symbol}"})

    def reports(self, title):
        return [t for t in self.sent if title in t.splitlines()[0]]


DIGEST, CONFIRM = "สรุปงบเช้านี้", "ยืนยันรอบเช้า"


@pytest.fixture
def morning(monkeypatch):
    m = Morning(monkeypatch)
    m.now(_at(22, "10:50"))
    m.last_fetch(_at(21, "21:42"))
    yield m
    tb._fail_counts.clear()
    tb._done.clear()


def _evening_filing(symbol="EVE"):
    """แจ้งงบเย็นวาน และบอทดึงมาแล้วตั้งแต่เย็นวาน"""
    entry = {"symbol": symbol, "datetime": _at(21, "18:05"), "f45": "Q1/2569: กำไร 150.0 ลบ. (+50% YoY)",
             "f45_data": set_news._read_f45(symbol, F45_PAGE, _at(21, "18:05"))}
    set_news._log_filing(entry["datetime"], symbol, ["F45"])
    set_news._log_f45_result(entry)


def test_late_boot_digest_has_this_mornings_filing(morning):
    morning.files("FINNO", _at(22, "08:31"))
    asyncio.run(tb.startup_digest_job(morning.ctx))
    (digest,) = morning.reports(DIGEST)
    assert "FINNO" in digest and "150.0 ลบ. (+50% YoY)" in digest
    assert "ไม่สำเร็จ" not in digest


def test_0855_digest_has_a_filing_newer_than_the_last_round(morning):
    """รอบเฝ้าข่าวล่าสุด 08:46 บริษัทแจ้งงบ 08:50 — พรุ่งนี้หน้าต่างสรุปเริ่ม 09:00 ถ้าตกวันนี้คือตกถาวร"""
    morning.now(_at(22, "08:55"))
    morning.last_fetch(_at(22, "08:46"))
    morning.files("HTECH", _at(22, "08:50"))
    asyncio.run(tb.morning_digest_job(morning.ctx))
    (digest,) = morning.reports(DIGEST)
    assert "HTECH" in digest


@pytest.mark.parametrize("job,when", [("startup_digest_job", "13:00"), ("morning_confirm_job", "10:30")])
def test_no_extra_fetch_once_the_morning_window_was_covered(morning, job, when):
    """รอบท้ายของช่วงเช้า (09:41) ดึงครบแล้ว — ไม่ต้องเปิดเบราว์เซอร์ซ้ำ"""
    _evening_filing()
    morning.now(_at(22, when))
    morning.last_fetch(_at(22, "09:41"))
    asyncio.run(getattr(tb, job)(morning.ctx))
    assert morning.fetches == []
    assert len(morning.sent) == 1 and "ไม่สำเร็จ" not in morning.sent[0]


@pytest.mark.parametrize("job,title,key", [("startup_digest_job", DIGEST, "last_sent"),
                                           ("startup_confirm_job", CONFIRM, "confirm_last_sent")])
def test_report_says_how_far_its_news_goes_when_the_site_is_down(morning, job, title, key):
    _evening_filing()
    morning.down = True
    asyncio.run(getattr(tb, job)(morning.ctx))
    (report,) = morning.reports(title)
    assert "EVE" in report
    assert "⚠️ ดึงข่าวเช้านี้จาก SET ไม่สำเร็จ — ข้อมูลถึง 21/12 21:42 น." in report.splitlines()[1]
    assert tb._load_digest_state()[key] == "2026-12-22"


def test_nothing_to_show_and_site_down_is_a_failure_that_gets_retried(morning):
    """ไม่มีข่าวเย็นวาน + ดึงเช้านี้ไม่ได้ ≠ "วันนี้ไม่มีใครแจ้งงบ" — ต้องบอกผู้ใช้ และรอบเก็บตกลองใหม่ได้"""
    morning.files("FINNO", _at(22, "08:31"))
    morning.down = True
    asyncio.run(tb.startup_digest_job(morning.ctx))
    assert morning.reports(DIGEST) == []
    assert "ดึงข่าวเช้านี้จาก SET ไม่สำเร็จ" in morning.sent[-1] and "จะลองใหม่" in morning.sent[-1]
    morning.down = False
    asyncio.run(tb.catchup_job(morning.ctx))
    (digest,) = morning.reports(DIGEST)
    assert "FINNO" in digest


def test_digest_and_confirm_at_boot_share_one_fetch(morning):
    """บูตหลัง 10:30: สรุปงบเช้า (วินาที 300) กับยืนยันรอบเช้า (วินาที 330) ต้องการข่าวพร้อมกัน"""
    morning.files("FINNO", _at(22, "08:31"))

    async def boot():
        await asyncio.gather(tb.startup_digest_job(morning.ctx), tb.startup_confirm_job(morning.ctx))

    asyncio.run(boot())
    assert len(morning.fetches) == 1
    assert "FINNO" in morning.reports(DIGEST)[0]
    assert "FINNO" in morning.reports(CONFIRM)[0]


def test_digest_waits_for_the_boot_catch_up_already_running(morning):
    """เปิดเครื่องหลังปิดนาน: เก็บตกหลายวันยังดึงไม่จบตอนสรุปงบเช้าถึงคิว"""
    morning.last_fetch(_at(18, "21:42"))
    morning.files("FINNO", _at(22, "08:31"))
    started, release = threading.Event(), threading.Event()

    def slow():
        started.set()
        release.wait(5)

    morning.during_fetch = slow

    async def boot():
        catch_up = asyncio.create_task(tb.startup_catchup_job(morning.ctx))
        await asyncio.to_thread(started.wait, 5)
        digest = asyncio.create_task(tb.startup_digest_job(morning.ctx))
        await asyncio.sleep(0.2)
        assert morning.reports(DIGEST) == []
        release.set()
        await asyncio.gather(catch_up, digest)

    asyncio.run(boot())
    assert len(morning.fetches) == 1                       # ใช้รอบเก็บตกที่กำลังดึง ไม่ดึงซ้ำ
    assert "FINNO" in morning.reports(DIGEST)[0]


def test_hung_site_delays_the_digest_only_up_to_the_limit(morning, monkeypatch):
    """เว็บค้าง: สรุปงบเช้าออกไปก่อนพร้อมคำเตือน และเมื่อรอบนั้นจบ แจ้งเตือน 📢 ของข่าวที่ได้ต้องไม่หาย"""
    monkeypatch.setattr(tb, "MORNING_NEWS_WAIT_S", 0.1, raising=False)
    _evening_filing()
    morning.files("FINNO", _at(22, "08:31"))
    release = threading.Event()
    morning.during_fetch = lambda: release.wait(5)

    async def boot():
        await tb.startup_digest_job(morning.ctx)
        (digest,) = morning.reports(DIGEST)
        assert "ข้อมูลถึง 21/12 21:42 น." in digest and "FINNO" not in digest
        release.set()
        async with tb._news_poll_lock:                     # รอรอบที่ช้าจบ
            pass

    asyncio.run(boot())
    assert any("FINNO" in t for t in morning.sent)
