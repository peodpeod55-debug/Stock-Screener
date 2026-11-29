# -*- coding: utf-8 -*-
"""วันพีคส่งงบ: ดึงข่าว SET ไม่ทัน + ตัวเลข F45 ของข่าวที่เก็บตกทีหลังหาย (incident 12–13 พ.ย. 2026)

เหตุการณ์: poll ปกติดึง "เมื่อวาน+วันนี้" → วันพีคติดกัน รายการเกิน ~1,450 ข่าว API ของ SET ตอบช้ากว่า
RESPONSE_TIMEOUT_S (45 วิ) → ล้ม 6 รอบค่ำ 12 พ.ย. + 7 รอบค่ำ 13 พ.ย. (รอบสุดท้ายที่สำเร็จวันศุกร์ = 18:59)
เช้าจันทร์ catch-up เก็บข่าวศุกร์ค่ำลง filings_log ครบ แต่กติกา "ข่าวเก่าเกิน max_age_hours ไม่แจ้ง"
ตัดการอ่านตัวเลข F45 ทิ้งไปด้วย → 46 จาก 53 บริษัทที่ยื่นหลัง 18:59 ไม่มีแถวใน earnings_results
(ทั้งฤดู Q3/2569: 110 จาก 904) — บั๊กเดียวกันเกิดทุกคืนวันศุกร์หลัง 21:45 และหลังเครื่องปิดนาน

แก้ 3 จุด:
1. ข่าว F45 เก่าเกิน max_age_hours: ไม่แจ้งเหมือนเดิม แต่เข้าคิว f45_backlog ให้ได้ตัวเลข
2. poll_days_back: วันนี้ดึงสำเร็จไปแล้ว → รอบถัดไปดึงเฉพาะวันนี้ · รอบลองซ้ำหลัง "รอไม่ทัน" รอนานขึ้น
3. backfill_f45: เติมตัวเลขของบริษัทที่ filings_log มีแต่ earnings_results ไม่มี
"""
import csv
import datetime
import os
import sys
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import set_news  # noqa: E402

_BKK = ZoneInfo("Asia/Bangkok")
F45_HEADLINE = "สรุปผลการดำเนินงานของ บจ. ไตรมาสที่ 3 (F45) (ตรวจสอบแล้ว)"
PARSED = {"period": "Q3", "year": "2569",
          "profit_cur": 120_000_000.0, "profit_prior": 80_000_000.0}


def _now():
    return datetime.datetime.now(_BKK)


def _item(nid, sym, dt, headline=F45_HEADLINE, url=None):
    return {"id": nid, "symbol": sym, "headline": headline, "datetime": dt,
            "url": url or f"https://set/{nid}"}


def _results():
    try:
        with open(set_news._RESULTS_PATH, encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except OSError:
        return []


@pytest.fixture
def quiet(monkeypatch):
    """ตัดส่วนที่ไม่เกี่ยว: คลังวันงบ/ลิสต์ติดตาม/universe + ตัวอ่าน F45 (ทุกหน้า parse ได้ PARSED)"""
    monkeypatch.setattr(set_news.stock_core, "set_manual_earnings_date", lambda *a, **k: None)
    monkeypatch.setattr(set_news.stock_core, "get_all_watched_symbols", lambda: [])
    monkeypatch.setattr(set_news.scanner, "load_universe", lambda: [])
    monkeypatch.setattr(set_news, "parse_f45", lambda text: dict(PARSED))
    read = []

    def details(urls, timeout_s=90):
        read.extend(urls)
        return {u: "F45 เนื้อหา" for u in urls}

    monkeypatch.setattr(set_news, "fetch_news_details", details)
    return read


# ── 1. ข่าวเก่าเกิน max_age_hours: ไม่แจ้ง แต่ต้องได้ตัวเลข ─────────

def test_old_f45_news_is_not_alerted_but_its_numbers_are_recorded(quiet, monkeypatch):
    friday_night = _now() - datetime.timedelta(hours=58)      # ศุกร์ค่ำ → เก็บตกเช้าจันทร์
    monkeypatch.setattr(set_news, "fetch_company_news",
                        lambda days_back=1: [_item("n1", "CBG", friday_night)])

    out = set_news.check_new_earnings_news(14, 3)

    assert out == []                                          # ไม่สแปมย้อนหลัง (เหมือนเดิม)
    rows = _results()
    assert [r["symbol"] for r in rows] == ["CBG"]
    assert rows[0]["news_datetime"] == friday_night.strftime("%Y-%m-%d %H:%M")
    assert set_news._load_f45_backlog() == {}                 # อ่านได้แล้ว พ้นคิว


def test_old_f45_beyond_round_quota_waits_in_backlog(quiet, monkeypatch):
    old = _now() - datetime.timedelta(hours=58)
    n = set_news.F45_DETAIL_MAX + 5
    news = [_item(f"n{i}", f"S{i:02d}", old - datetime.timedelta(minutes=i)) for i in range(n)]
    monkeypatch.setattr(set_news, "fetch_company_news", lambda days_back=1: news)

    assert set_news.check_new_earnings_news(14, 3) == []

    assert len(_results()) == set_news.F45_DETAIL_MAX         # รอบนี้อ่านได้เท่าโควตา
    assert len(set_news._load_f45_backlog()) == 5             # ที่เหลือรอรอบถัดไป ไม่หาย


def test_old_non_f45_news_is_not_queued(quiet, monkeypatch):
    old = _now() - datetime.timedelta(hours=58)
    monkeypatch.setattr(set_news, "fetch_company_news", lambda days_back=1: [
        _item("n1", "CBG", old, headline="งบการเงิน ไตรมาสที่ 3/2569")])

    assert set_news.check_new_earnings_news(14, 3) == []

    assert set_news._load_f45_backlog() == {} and quiet == []


def test_fresh_f45_wins_over_older_filing_of_same_symbol(quiet, monkeypatch):
    """ฉบับใหม่ (แจ้งเตือนปกติ) ต้องเป็นฉบับที่ถูกอ่าน — ฉบับเก่าของหุ้นเดียวกันห้ามแย่งคิว"""
    fresh, old = _now() - datetime.timedelta(hours=1), _now() - datetime.timedelta(hours=58)
    monkeypatch.setattr(set_news, "fetch_company_news", lambda days_back=1: [
        _item("new", "CBG", fresh), _item("old", "CBG", old)])

    out = set_news.check_new_earnings_news(14, 3)

    assert [e["symbol"] for e in out] == ["CBG"]
    assert quiet == ["https://set/new"]
    assert set_news._load_f45_backlog() == {}


def test_old_corrected_filing_keeps_its_label(quiet, monkeypatch):
    old = _now() - datetime.timedelta(hours=58)
    monkeypatch.setattr(set_news, "fetch_company_news", lambda days_back=1: [
        _item("n1", "CBG", old, headline=F45_HEADLINE + " (แก้ไข)")])

    set_news.check_new_earnings_news(14, 3)

    assert "ฉบับแก้ไข" in _results()[0]["summary"]


# ── 2ก. poll_days_back: ดึงเฉพาะวันนี้เมื่อวันนี้ดึงสำเร็จไปแล้ว ────────

def _seen_written_at(dt):
    with open(set_news._SEEN_PATH, "w", encoding="utf-8") as f:
        f.write("{}")
    os.utime(set_news._SEEN_PATH, (dt.timestamp(), dt.timestamp()))


def _bkk(y, m, d, hh, mm=0):
    return datetime.datetime(y, m, d, hh, mm, tzinfo=_BKK)


@pytest.mark.parametrize("last, now, expected", [
    # วันนี้ดึงสำเร็จไปแล้ว → เฉพาะวันนี้ (ค่ำ 13 พ.ย.: ~700 ข่าว แทน 1,546)
    (_bkk(2026, 11, 13, 18, 59), _bkk(2026, 11, 13, 19, 8), 0),
    (_bkk(2026, 11, 13, 7, 0), _bkk(2026, 11, 13, 21, 40), 0),
    # รอบแรกของวัน → ต้องคลุมข่าวหลังรอบสุดท้ายของเมื่อวาน
    (_bkk(2026, 11, 12, 21, 40), _bkk(2026, 11, 13, 7, 0), 1),
    # ศุกร์ค่ำ → เช้าจันทร์
    (_bkk(2026, 11, 13, 18, 59), _bkk(2026, 11, 16, 7, 9), 3),
    # หายไปนาน — เพดาน 7 วัน
    (_bkk(2026, 10, 1, 9, 0), _bkk(2026, 11, 16, 7, 9), 7),
])
def test_poll_days_back(last, now, expected):
    _seen_written_at(last)
    assert set_news.poll_days_back(now) == expected


def test_poll_days_back_without_history_defaults_to_one_day():
    assert not os.path.exists(set_news._SEEN_PATH)
    assert set_news.poll_days_back(_bkk(2026, 11, 13, 7, 0)) == 1


# ── 2ข. รอบลองซ้ำหลัง "รอคำตอบไม่ทัน" ต้องรอนานขึ้น ─────────────────

class _Recorder:
    def __init__(self, *results):
        self.results, self.calls = list(results), []

    def __call__(self, days_back, timeout_s, **kw):
        self.calls.append(kw)
        r = self.results.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r


def test_retry_after_timeout_waits_longer_for_the_api():
    fetch = _Recorder(set_news.PlaywrightTimeout("Timeout 45000ms exceeded"), [])
    set_news.fetch_company_news(_fetch=fetch)
    assert fetch.calls == [{}, {"response_timeout_s": set_news.RETRY_RESPONSE_TIMEOUT_S}]
    assert set_news.RETRY_RESPONSE_TIMEOUT_S > set_news.RESPONSE_TIMEOUT_S


@pytest.mark.parametrize("err", [set_news.SetNewsBlocked(403),
                                 set_news.SetNewsChallenged("เจอหน้ากันบอท")])
def test_retry_after_block_keeps_the_short_wait(err):
    """โดนกัน ≠ เว็บช้า — รอนานขึ้นมีแต่เผาเวลา (incident 1 ก.ย. 2026)"""
    fetch = _Recorder(err, [])
    set_news.fetch_company_news(_fetch=fetch)
    assert fetch.calls == [{}, {}]


def test_fetch_can_target_a_past_day():
    fetch = _Recorder([])
    day = datetime.date(2026, 11, 13)
    set_news.fetch_company_news(days_back=0, end=day, _fetch=fetch)
    assert fetch.calls == [{"end": day}]


@pytest.mark.parametrize("days_back, end, frm, to", [
    (1, None, "12/11/2026", "13/11/2026"),
    (0, None, "13/11/2026", "13/11/2026"),
    (0, datetime.date(2026, 11, 6), "06/11/2026", "06/11/2026"),
    (2, datetime.date(2026, 11, 2), "31/10/2026", "02/11/2026"),
])
def test_date_range(days_back, end, frm, to):
    today = datetime.date(2026, 11, 13)
    assert set_news._date_range(days_back, end, today) == (frm, to)


# ── 3. backfill_f45: เติมตัวเลขที่ filings_log มีแต่ earnings_results ไม่มี ──

def _filing(dt, sym, kinds="F45"):
    assert set_news._log_filing(dt, sym, kinds.split("/"))


@pytest.fixture
def season(quiet, monkeypatch):
    """ฤดูงบจำลอง: 13 พ.ย. ยื่น AAA (มีตัวเลขแล้ว) BBB CCC (ไม่มี) · 6 พ.ย. ยื่น DDD (ไม่มี)"""
    d13, d6 = _bkk(2026, 11, 13, 19, 30), _bkk(2026, 11, 6, 17, 5)
    for dt, sym in ((d13, "AAA"), (d13, "BBB"), (d13, "CCC"), (d6, "DDD")):
        _filing(dt, sym)
    _filing(d13, "ZZZ", "MD&A")                                # ไม่ใช่ F45 — ไม่เกี่ยว
    assert set_news._log_f45_result({"symbol": "AAA", "datetime": d13,
                                     "f45": "เดิม", "f45_data": dict(PARSED)})
    lists = {
        datetime.date(2026, 11, 13): [_item("a", "AAA", d13), _item("b", "BBB", d13),
                                      _item("c", "CCC", d13, headline="งบการเงิน ไตรมาสที่ 3")],
        datetime.date(2026, 11, 6): [_item("d", "DDD", d6)],
    }
    asked = []

    def fake_news(days_back=1, end=None):
        asked.append((days_back, end))
        return lists.get(end, [])

    monkeypatch.setattr(set_news, "fetch_company_news", fake_news)
    return asked


def test_backfill_reads_only_filers_without_numbers(season, quiet):
    rep = set_news.backfill_f45(datetime.date(2026, 10, 15), log_fn=lambda *a: None)

    assert sorted(quiet) == ["https://set/b", "https://set/d"]      # AAA มีแล้ว ไม่อ่านซ้ำ
    by = {r["symbol"]: r for r in _results()}
    assert set(by) == {"AAA", "BBB", "DDD"}
    assert by["BBB"]["news_datetime"] == "2026-11-13 19:30"         # เวลาข่าวจริง ไม่ใช่เวลากู้
    assert by["DDD"]["news_datetime"] == "2026-11-06 17:05"
    assert rep["missing"] == 3 and rep["written"] == 2
    assert rep["not_in_list"] == ["CCC"]                            # หา F45 ในรายการข่าววันนั้นไม่เจอ


def test_backfill_fetches_one_day_at_a_time(season):
    """ทั้งฤดูในคำขอเดียว = หลายพันข่าว เกินทั้งเพดานเวลาและ PER_PAGE"""
    set_news.backfill_f45(datetime.date(2026, 10, 15), log_fn=lambda *a: None)
    assert sorted(season) == [(0, datetime.date(2026, 11, 6)), (0, datetime.date(2026, 11, 13))]


def test_backfill_respects_since(season, quiet):
    set_news.backfill_f45(datetime.date(2026, 11, 10), log_fn=lambda *a: None)
    assert quiet == ["https://set/b"]


def test_backfill_reports_unparsed_and_unloaded_pages(season, monkeypatch):
    monkeypatch.setattr(set_news, "fetch_news_details",
                        lambda urls, timeout_s=90: {u: "x" for u in urls if u.endswith("/b")})
    monkeypatch.setattr(set_news, "parse_f45", lambda text: None)   # เช่น กองทุน/REIT
    rep = set_news.backfill_f45(datetime.date(2026, 10, 15), log_fn=lambda *a: None)
    assert rep["unparsed"] == ["BBB"] and rep["no_page"] == ["DDD"] and rep["written"] == 0
    assert [r["symbol"] for r in _results()] == ["AAA"]


def test_backfill_is_idempotent(season, quiet):
    set_news.backfill_f45(datetime.date(2026, 10, 15), log_fn=lambda *a: None)
    n = len(_results())
    del quiet[:]
    rep = set_news.backfill_f45(datetime.date(2026, 10, 15), log_fn=lambda *a: None)
    assert len(_results()) == n and quiet == [] and rep["written"] == 0


def test_backfill_survives_a_day_whose_list_fails(season, monkeypatch, quiet):
    real = set_news.fetch_company_news

    def flaky(days_back=1, end=None):
        if end == datetime.date(2026, 11, 6):
            raise set_news.PlaywrightTimeout("Timeout")
        return real(days_back, end)

    monkeypatch.setattr(set_news, "fetch_company_news", flaky)
    rep = set_news.backfill_f45(datetime.date(2026, 10, 15), log_fn=lambda *a: None)
    assert rep["failed_days"] == ["2026-11-06"] and rep["written"] == 1


# ── 2ก (ต่อ). news_monitor_job ต้องใช้หน้าต่างจาก poll_days_back ──────

def test_news_job_polls_with_poll_days_back(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    import telegram_bot as tb

    when = _bkk(2026, 11, 13, 19, 8)                    # ศุกร์ค่ำวันพีค อยู่ในช่วง poll

    class FakeDT(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return when if tz is None else when.astimezone(tz)

    monkeypatch.setattr(tb, "datetime", SimpleNamespace(
        datetime=FakeDT, date=datetime.date, time=datetime.time, timedelta=datetime.timedelta))
    monkeypatch.setattr(tb, "_load_chat_ids", lambda: [111])
    monkeypatch.setattr(tb, "_is_market_holiday", lambda d: False)
    for name, val in (("_news_fail_count", 0), ("_news_fail_alerted", False),
                      ("_news_next_try", None), ("_news_last_error", None),
                      ("_news_recovery_sent", False)):
        monkeypatch.setattr(tb, name, val)
    # ข้อมูลข่าว "สด" ตามเกณฑ์เดิม (อายุ 9 นาที) — ของเดิมจะได้ days_back=1 เสมอ
    monkeypatch.setattr(tb.set_news, "news_data_age_hours", lambda: 0.15)
    monkeypatch.setattr(tb.set_news, "poll_days_back", lambda: 0)
    got = []
    monkeypatch.setattr(tb.set_news, "check_new_earnings_news",
                        lambda max_age_hours, days_back: got.append(days_back) or [])

    asyncio.run(tb.news_monitor_job(SimpleNamespace(bot=None)))

    assert got == [0]
