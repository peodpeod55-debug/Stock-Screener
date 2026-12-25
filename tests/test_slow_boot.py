# -*- coding: utf-8 -*-
"""เครื่องเพิ่งบูต บอทพร้อมช้า → งานชุดเปิดบอทต้องไม่ถูกทิ้ง (9, 11, 15, 17, 18 ธ.ค. 2026)

main() ลงงาน run_once(when=20) แล้ว PTB ค่อยต่อ Telegram ก่อนเริ่มตัวตั้งเวลา — เช้าที่เครื่องเพิ่งบูต
ช่วงนี้กิน 22–40 วิ งานที่เลยเวลานัดเกิน 1 วิถูก APScheduler ทิ้ง ("was missed by") และไม่มีรอบลองใหม่
"""
import asyncio
import datetime
import os
import sys

import pytest
from telegram.ext import Application

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import telegram_bot as tb  # noqa: E402

BOOT_JOBS = ["startup_catchup_job", "startup_heartbeat_job", "startup_digest_job", "startup_confirm_job",
             "startup_reminder_job", "startup_openpos_job", "startup_calendar_job", "startup_scan_job"]


@pytest.fixture
def boot(monkeypatch):
    """รัน main() จริงกับตัวตั้งเวลาจริง เสมือนต่อ Telegram ไป startup_s วิ → คืนชื่องานที่ได้รันหลังพร้อม"""
    ran = []

    def recorder(name):
        async def job(context):
            ran.append(name)
        return job

    for name in BOOT_JOBS + ["alive_job", "catchup_job", "news_monitor_job", "watchlist_monitor_job"]:
        monkeypatch.setattr(tb, name, recorder(name))
    monkeypatch.setattr(tb, "BOT_TOKEN", "123:ABC")
    monkeypatch.setattr(tb.instance_lock, "acquire", lambda port=None: object())

    def start(startup_s):
        def slow_polling(app, **kwargs):
            late = datetime.timedelta(seconds=startup_s)
            for job in app.job_queue.scheduler.get_jobs():
                for field in ("run_date", "start_date"):
                    when = getattr(job.trigger, field, None)
                    if when is not None:
                        setattr(job.trigger, field, when - late)

            async def go():
                await app.job_queue.start()
                await asyncio.sleep(0.4)
                await app.job_queue.stop(wait=False)

            asyncio.run(go())

        monkeypatch.setattr(Application, "run_polling", slow_polling)
        tb.main()
        return [n for n in ran if n in BOOT_JOBS]

    return start


def test_boot_jobs_already_due_run_once_the_bot_is_ready(boot):
    """พร้อมช้า 40 วิ (11 ธ.ค.): เก็บตกข่าว (วิที่ 20) กับ ✅ (วิที่ 25) ต้องได้รันทั้งคู่ · ที่ยังไม่ถึงเวลารอต่อ"""
    assert sorted(boot(40)) == ["startup_catchup_job", "startup_heartbeat_job"]


def test_every_boot_job_survives_a_very_slow_start(boot):
    """เน็ตมาช้า 10 นาที: ทุกงานเลยเวลานัดแล้ว ต้องได้รันครบตัวละครั้ง"""
    assert sorted(boot(600)) == sorted(BOOT_JOBS)
