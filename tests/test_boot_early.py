# -*- coding: utf-8 -*-
"""เปิดเครื่องเช้ากว่าเวลา job: startup fallback ต้องไม่แย่งส่งก่อนเวลา + บูตตอนเน็ตยังไม่มาต้องรอ

เหตุ (รีวิว 12 พ.ย. 2026): ตั้งแต่ 28 ต.ค. เครื่องบูต ~07:00–08:45 — startup_digest_job มีแต่ขอบบน 16:30
จึงส่งสรุปงบเช้าที่ "บูต+5 นาที" (เช่น 07:00, 07:20) แล้วเขียน last_sent → job 08:55 ตัวจริงข้าม
บริษัทที่แจ้งงบหลังจากนั้นถึง 08:55 ตกจากสรุปวันนี้ และไม่อยู่ในสรุปพรุ่งนี้ด้วย (window เริ่ม 09:00)
— 19 ต.ค.–12 พ.ย. ตก 20 บริษัท (โตแรง 5) · อีกเรื่อง: PTB บูตตอนเน็ตยังไม่พร้อมแล้วยอมแพ้ทันที
(bootstrap_retries ค่าเริ่มต้น 0) → process ตาย + ERROR ใน log ทุกเช้าที่เป็นแบบนี้
"""
import asyncio
import datetime
import os
import sys
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import telegram_bot as tb  # noqa: E402

BKK = ZoneInfo("Asia/Bangkok")
THU_0720 = datetime.datetime(2026, 8, 27, 7, 20, tzinfo=BKK)    # บูตเช้า ก่อน 08:55
THU_0854 = datetime.datetime(2026, 8, 27, 8, 54, tzinfo=BKK)    # นาทีสุดท้ายก่อนเวลา job
THU_0855 = datetime.datetime(2026, 8, 27, 8, 55, tzinfo=BKK)    # ถึงเวลา job พอดี
THU_0940 = datetime.datetime(2026, 8, 27, 9, 40, tzinfo=BKK)    # บูตสาย (กรณีเดิมที่ fallback มีไว้รองรับ)


@pytest.fixture
def digest_calls(monkeypatch):
    """แทน core ของสรุปงบเช้าด้วยตัวนับ — เทสต์นี้สนแค่ว่า startup job "ตัดสินใจเรียก" เมื่อไหร่"""
    calls = []

    async def fake_core(context, label):
        calls.append(label)

    monkeypatch.setattr(tb, "_run_morning_digest", fake_core)
    monkeypatch.setattr(tb, "_load_chat_ids", lambda: [111])
    tb._fail_counts.clear()
    tb._done.clear()
    return calls


def _ctx():
    return SimpleNamespace(bot=SimpleNamespace())


def _freeze(monkeypatch, when):
    class FakeDT(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return when if tz is None else when.astimezone(tz)

    monkeypatch.setattr(tb, "datetime", SimpleNamespace(
        datetime=FakeDT, date=datetime.date, time=datetime.time, timedelta=datetime.timedelta))


@pytest.mark.parametrize("when", [THU_0720, THU_0854])
def test_startup_digest_does_not_send_before_digest_time(digest_calls, monkeypatch, when):
    """บูตก่อน 08:55 → ปล่อยให้ job 08:55 ส่ง (ข่าวช่วงเช้ายังเข้ามาไม่ครบ)"""
    _freeze(monkeypatch, when)
    asyncio.run(tb.startup_digest_job(_ctx()))
    assert digest_calls == []
    # ยังไม่ได้ทำอะไร → ห้ามจดว่าเสร็จ ไม่งั้น catchup_job จะข้ามรอบเก็บตกหลัง 08:55
    assert ("digest", when.date().isoformat()) not in tb._done


@pytest.mark.parametrize("when", [THU_0855, THU_0940])
def test_startup_digest_still_sends_from_digest_time_on(digest_calls, monkeypatch, when):
    """ถึง/เลยเวลา job แล้ว (บูตสาย หรือ catch-up หลัง job queue ข้ามรอบ) → ส่งชดเชยเหมือนเดิม"""
    _freeze(monkeypatch, when)
    asyncio.run(tb.startup_digest_job(_ctx()))
    assert digest_calls == ["startup morning digest"]


def test_main_waits_for_network_at_boot(monkeypatch):
    """run_polling ต้องได้ bootstrap_retries < 0 (ลองต่อจนเน็ตมา) — ค่าเริ่มต้น 0 = ล้มครั้งแรกแล้วตาย"""
    monkeypatch.setattr(tb, "BOT_TOKEN", "123:ABC")
    monkeypatch.setattr(tb.instance_lock, "acquire", lambda port=None: object())
    polling = []
    jq = SimpleNamespace(run_daily=lambda *a, **k: None, run_once=lambda *a, **k: None,
                         run_repeating=lambda *a, **k: None)
    app = SimpleNamespace(add_handler=lambda *a, **k: None, add_error_handler=lambda *a, **k: None,
                          job_queue=jq, run_polling=lambda **k: polling.append(k))

    class Builder:
        def token(self, *_):
            return self

        def post_init(self, *_):
            return self

        def build(self):
            return app

    monkeypatch.setattr(tb, "ApplicationBuilder", Builder)
    tb.main()
    assert len(polling) == 1
    assert polling[0].get("bootstrap_retries", 0) < 0
    assert polling[0]["drop_pending_updates"] is True        # ของเดิมต้องอยู่ครบ
