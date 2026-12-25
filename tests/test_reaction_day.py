# -*- coding: utf-8 -*-
"""ปฏิกิริยาราคาต้องวัดจากวันที่ตลาดรู้งบแล้วเท่านั้น

เหตุ (รีวิว 25 ธ.ค. 2026): บอทมีเวลายื่นงบเป็นนาทีใน filings_log.csv แต่เลือก "วันตอบรับ" จากวอลุ่มที่แรงกว่าระหว่าง
วันยื่นกับวันถัดไป — ฤดู Q2 งบที่ยื่นหลังปิดตลาด 141 จาก 663 ถูกวัดจากแท่งก่อนข่าวออก และ 17 ตัวติดสแกนเพราะเหตุนี้ล้วน ๆ
ราคา KSL (ธ.ค. 2026) และ LHFG (ก.ค. 2026) ข้างล่างเป็นราคาปิด/วอลุ่มจริง · แทนเฉพาะ Yahoo ที่เหลือคือโค้ดจริงทั้งทาง
"""
import datetime
import os
import sys
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import scanner  # noqa: E402
import set_news  # noqa: E402
import stock_core  # noqa: E402
import telegram_bot as tb  # noqa: E402

BKK = ZoneInfo("Asia/Bangkok")
KSL = [("2026-12-17", 1.48, 309_000), ("2026-12-18", 1.55, 2_992_300), ("2026-12-21", 1.49, 1_900_800)]


def _bars(rows, base_volume, before=40):
    """แท่งรายวัน: before วันทำการราคานิ่งก่อนหน้า แล้วต่อด้วย rows [(วัน, ปิด, วอลุ่ม)]"""
    first = pd.Timestamp(rows[0][0])
    idx = list(pd.bdate_range(end=first - pd.Timedelta(days=1), periods=before)) + [pd.Timestamp(r[0]) for r in rows]
    close = [rows[0][1]] * before + [r[1] for r in rows]
    volume = [base_volume] * before + [r[2] for r in rows]
    return pd.DataFrame({"Open": close, "High": close, "Low": close, "Close": close, "Volume": volume}, index=idx)


class Market:
    def __init__(self, monkeypatch, tmp_path):
        self._mp, self._hist, self.asked = monkeypatch, {}, []
        self.cache = tmp_path / "TH"
        self.cache.mkdir()
        monkeypatch.setattr(scanner, "DASHBOARD_TH_CACHE", str(self.cache))
        monkeypatch.setattr(stock_core, "_EARN_STORE", {})
        monkeypatch.setattr(stock_core, "_get_name_currency", lambda stock, used: (used, "THB"))
        monkeypatch.setattr(stock_core, "_yf_ticker", self._ticker)
        stock_core._RESULT_CACHE.clear()
        set_news._save_seen({})                    # ข้อมูลข่าวสด → สแกนใช้โหมดข่าวแจ้งงบ

    def _ticker(self, name):
        self.asked.append(name)
        hist = self._hist.get(name.replace(".BK", ""), pd.DataFrame())
        return SimpleNamespace(history=lambda **k: hist, get_earnings_dates=lambda limit: None)

    def today(self, day):
        now = datetime.datetime.strptime(f"{day} 17:30", "%Y-%m-%d %H:%M").replace(tzinfo=BKK)

        class FakeDT(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz)

        class FakeDate(datetime.date):
            @classmethod
            def today(cls):
                return cls(now.year, now.month, now.day)

        fake = SimpleNamespace(datetime=FakeDT, date=FakeDate, time=datetime.time, timedelta=datetime.timedelta)
        for mod in (stock_core, scanner):
            self._mp.setattr(mod, "datetime", fake)

    def prices(self, symbol, rows, base_volume=400_000, before=40):
        self._hist[symbol] = _bars(rows, base_volume, before)

    def dashboard_file(self, symbol, rows, base_volume=400_000):
        _bars(rows, base_volume).rename(columns=str.lower).to_parquet(self.cache / f"{symbol}.parquet")

    def files(self, symbol, when, *kinds):
        """ข่าวแจ้งงบเข้ามาตามทางเดียวกับ check_new_earnings_news: จด filings_log + จดวันงบ"""
        dt = datetime.datetime.strptime(when, "%Y-%m-%d %H:%M").replace(tzinfo=BKK)
        set_news._log_filing(dt, symbol, list(kinds or ["F45"]))
        stock_core.set_manual_earnings_date(symbol, dt.date())

    def reaction(self, symbol):
        r = stock_core.get_stock_data(symbol)["earn_reaction"]
        return r and (r["date"].isoformat(), round(r["change_pct"], 1))


@pytest.fixture
def market(monkeypatch, tmp_path):
    return Market(monkeypatch, tmp_path)


# ── เลือกวันตอบรับ ───────────────────────────────────────────────

def test_filed_after_close_is_measured_on_the_next_session(market):
    """KSL ยื่น 17:17 วันที่ 18 ธ.ค.: +4.7% ของวันที่ 18 เกิดก่อนข่าว — ตลาดตอบจริงวันที่ 21 คือ −3.9%"""
    market.today("2026-12-21")
    market.prices("KSL", KSL)
    market.files("KSL", "2026-12-18 17:17", "F45")
    market.files("KSL", "2026-12-18 17:18", "งบการเงิน")
    assert market.reaction("KSL") == ("2026-12-21", -3.9)
    assert round(stock_core.get_stock_data("KSL")["since_earnings_pct"], 1) == -3.9     # ฐาน = ปิดวันที่ 18


def test_filed_before_open_is_measured_the_same_day(market):
    """ยื่นก่อนเปิดตลาด: วันถัดไปวอลุ่มแรงกว่าก็ไม่ใช่วันตอบรับ"""
    market.today("2026-12-18")
    market.prices("AAA", [("2026-12-16", 10.0, 400_000), ("2026-12-17", 10.5, 900_000), ("2026-12-18", 10.4, 2_000_000)])
    market.files("AAA", "2026-12-17 08:30")
    assert market.reaction("AAA") == ("2026-12-17", 5.0)


@pytest.mark.parametrize("filed", ["2026-12-17 12:45", None])
def test_filed_during_the_session_or_at_an_unknown_time_keeps_the_volume_rule(market, filed):
    """ยื่นช่วงพักเที่ยง หรือวันงบที่ผู้ใช้พิมพ์เอง/จาก Yahoo (ไม่มีเวลา): ใช้วันที่วอลุ่มแรงกว่าในสองวันแรกเหมือนเดิม"""
    market.today("2026-12-18")
    market.prices("AAA", [("2026-12-16", 10.0, 400_000), ("2026-12-17", 10.5, 900_000), ("2026-12-18", 10.4, 2_000_000)])
    if filed:
        market.files("AAA", filed)
    else:
        stock_core.set_manual_earnings_date("AAA", datetime.date(2026, 12, 17))
    assert market.reaction("AAA") == ("2026-12-18", -1.0)
    assert round(stock_core.get_stock_data("AAA")["since_earnings_pct"], 1) == 4.0


def test_a_follow_up_document_does_not_move_the_reaction_day(market):
    """LHFG ส่ง F45 เย็น 20 ก.ค. แล้วส่ง MD&A ซ้ำเย็น 21 ก.ค. — ตลาดรู้งบตั้งแต่เย็นวันที่ 20"""
    market.today("2026-07-22")
    market.prices("LHFG", [("2026-07-17", 1.29, 6_420_300), ("2026-07-20", 1.30, 19_125_600),
                           ("2026-07-21", 1.27, 51_250_300), ("2026-07-22", 1.23, 20_864_400)], base_volume=9_000_000)
    market.files("LHFG", "2026-07-20 17:43", "งบการเงิน")
    market.files("LHFG", "2026-07-20 17:44", "F45")
    market.files("LHFG", "2026-07-20 17:45", "MD&A")
    market.files("LHFG", "2026-07-21 17:32", "MD&A")
    assert market.reaction("LHFG") == ("2026-07-21", -2.3)


def test_last_quarters_filing_does_not_answer_for_this_quarter(market):
    """เวลายื่นต้องมาจากข่าวชุดเดียวกัน ไม่ใช่งบไตรมาสก่อนที่ยื่นก่อนเปิดตลาด"""
    market.today("2026-12-21")
    market.prices("KSL", KSL)
    market.files("KSL", "2026-09-11 08:22")
    market.files("KSL", "2026-12-18 17:17")
    assert market.reaction("KSL") == ("2026-12-21", -3.9)


def test_holiday_bar_with_no_volume_is_not_a_trading_day(market):
    """Yahoo สร้างแท่งวอลุ่ม 0 ในวันหยุด (16 ธ.ค. 2026 หยุดพิเศษ ไม่มีใน holidays.txt)"""
    market.today("2026-12-17")
    market.prices("AAA", [("2026-12-15", 10.0, 400_000), ("2026-12-16", 10.0, 0), ("2026-12-17", 10.6, 1_500_000)])
    market.files("AAA", "2026-12-15 17:30")
    assert market.reaction("AAA") == ("2026-12-17", 6.0)


# ── ยังไม่มีวันตอบรับ ────────────────────────────────────────────

def test_filed_this_evening_has_no_reaction_yet(market):
    market.today("2026-12-18")
    market.prices("KSL", KSL[:2])
    market.files("KSL", "2026-12-18 17:17")
    d = stock_core.get_stock_data("KSL")
    assert d["earn_reaction"] is None and d["since_earnings_pct"] is None
    text = tb.build_message("KSL")
    assert "งบล่าสุด   : 18/12/2026 (0 วันก่อน)" in text
    assert "รอวันซื้อขายแรกหลังแจ้งงบ" in text
    assert "+4.73%" in text                                              # ราคาวันนี้ยังโชว์ตามปกติ
    assert "วันตอบรับงบ : <b>+4.73%</b>" not in text


def test_newly_listed_stock_is_not_told_to_wait(market):
    """FINNO ยื่นงบ 22 ธ.ค. 2026 แล้วเข้าเทรดวันแรก 23 ธ.ค.: ไม่มีราคาก่อนงบให้เทียบ ไม่ใช่ยังไม่ถึงวันซื้อขาย"""
    market.today("2026-12-25")
    market.prices("FINNO", [("2026-12-23", 19.55, 29_879_200), ("2026-12-24", 19.70, 14_906_400),
                            ("2026-12-25", 19.50, 2_077_819)], before=0)
    market.files("FINNO", "2026-12-22 08:21")
    text = tb.build_message("FINNO")
    assert "งบล่าสุด   : 22/12/2026 (3 วันก่อน)" in text
    assert "วันตอบรับงบ" not in text


# ── ผลสแกน ───────────────────────────────────────────────────────

def test_scan_lists_only_stocks_that_rose_after_the_news(market):
    market.today("2026-12-21")
    market.prices("KSL", KSL)                                            # วิ่งก่อนข่าว ร่วงหลังข่าว
    market.prices("GOOD", [("2026-12-17", 10.0, 400_000), ("2026-12-18", 10.0, 400_000), ("2026-12-21", 10.6, 1_500_000)])
    for symbol in ("KSL", "GOOD"):
        market.files(symbol, "2026-12-18 17:17")
    hits, *_ = scanner.run_filings_scan()
    assert [h["ticker"] for h in hits] == ["GOOD.BK"]


def test_scan_skips_yahoo_when_the_local_file_shows_only_a_pre_news_jump(market):
    """ตัวกรองจากไฟล์ราคาในเครื่องใช้กติกาเดียวกัน: แท่งก่อนข่าวเข้าเกณฑ์ไม่นับ"""
    market.today("2026-12-22")
    rows = KSL + [("2026-12-22", 1.48, 511_000)]
    market.prices("KSL", rows)
    market.dashboard_file("KSL", KSL)
    market.files("KSL", "2026-12-18 17:17")
    hits, candidates, no_data, dropped, _ = scanner.run_filings_scan()
    assert (hits, candidates, dropped) == ([], 1, 1)
    assert market.asked == []


HOLIDAY_BAR = [("2026-12-15", 10.0, 400_000), ("2026-12-16", 10.0, 0)]


@pytest.mark.parametrize("filed,local", [
    ("17:30", HOLIDAY_BAR),                                          # แท่งหลอกวันหยุดทำให้ดูเหมือนครบ 2 วัน
    ("17:30", HOLIDAY_BAR + [("2026-12-17", 10.0, 50_000)]),         # แท่งวันนี้ยังไม่ปิด
    ("12:45", HOLIDAY_BAR),                                          # ยื่นระหว่างวัน: ต้องรอดูสองวัน เพิ่งมีวันเดียว
])
def test_scan_asks_yahoo_until_the_local_file_has_the_whole_reaction_day(market, filed, local):
    """ยื่น 15 ธ.ค. (16 หยุด) วันนี้ 17: ไฟล์ในเครื่องยังไม่มีแท่งวันตอบรับที่จบวัน — ห้ามตัดทิ้ง"""
    market.today("2026-12-17")
    market.prices("AAA", [("2026-12-15", 10.0, 400_000), ("2026-12-16", 10.0, 0), ("2026-12-17", 10.6, 1_500_000)])
    market.dashboard_file("AAA", local)
    market.files("AAA", f"2026-12-15 {filed}")
    hits, *_ = scanner.run_filings_scan()
    assert [h["ticker"] for h in hits] == ["AAA.BK"]
