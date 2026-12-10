# -*- coding: utf-8 -*-
"""set_news: API ข่าวของ SET ถูกส่งต่อ (302) ไปอีกโฮสต์ — คำตอบปลายทางต้องถูกรับ (วินิจฉัย 10 ธ.ค. 2026)

อาการ: ตั้งแต่ ~30 พ.ย. 2026 รอบดึงข่าว ~23% ล้มด้วย "Timeout 45000ms exceeded while waiting for
event "response"" ในวันปกติ (ข่าวไม่ถึง 100 รายการ) ทั้งที่หน้าเว็บโหลดครบ ไม่มีใบถูกปฏิเสธ ไม่มีหน้ากันบอท
เหตุ: `www.set.or.th/api/cms/v1/news/set?…` บางครั้งตอบ 302 → `api2.cms.set.or.th/api/v1/news/set?…`
(query ที่เราสลับ fromDate/toDate/perPage ติดไปครบ · JSON รูปเดิม · ข่าวชุดเดียวกัน) แต่ตัวรอคำตอบ
เช็ค `"/api/cms/v1/news/set" in url` — URL ปลายทางไม่มี `/cms/` จึงไม่ถูกรับ รอจนหมดเวลาทั้งที่ข้อมูล
มาถึงใน ~0.5 วิ · URL สองตัวข้างล่างคือของจริงที่จับได้วันนั้น
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import set_news  # noqa: E402
from test_set_news_retry import (  # noqa: E402  หน้าเว็บปลอมชุดเดียวกับเทสต์ incident 1 ก.ย.
    FakePage, FakeResponse, _PAYLOAD, _fake_stack)

_QUERY = ("?sourceId=company&securityTypeIds=S&fromDate=09%2F12%2F2026"
          "&toDate=10%2F12%2F2026&orderBy=date&lang=th&perPage=3000")
DIRECT = "https://www.set.or.th/api/cms/v1/news/set" + _QUERY
REDIRECTED = "https://api2.cms.set.or.th/api/v1/news/set" + _QUERY


# ── _is_news_api_url: คำตอบของ API ข่าว หน้าตาแบบไหน ────────────


@pytest.mark.parametrize("url", [
    DIRECT,
    REDIRECTED,
    "https://www.set.or.th/api/cms/v1/news/set?fromDate=09/12/2026&perPage=10",   # ใบที่ไม่ใช่ company
    "https://API2.CMS.SET.OR.TH/api/v1/news/set?sourceId=company",                # โฮสต์ไม่สนตัวพิมพ์
])
def test_news_api_url_is_recognised_on_any_set_host(url):
    assert set_news._is_news_api_url(url) is True


@pytest.mark.parametrize("url", [
    "https://www.set.or.th/th/market/news-and-alert/news?newsType=company",       # หน้าเว็บเอง
    "https://www.set.or.th/api/cms/v1/news/set/12345",                            # ปลายทางอื่นใต้ news/set
    "https://www.set.or.th/api/set/index/info/list?type=INDEX",                   # API อื่นของหน้าเดียวกัน
    "https://evil.example/api/v1/news/set?sourceId=company",                      # โฮสต์นอก set.or.th
    "https://notset.or.th/api/v1/news/set?sourceId=company",                      # ชื่อคล้าย ไม่ใช่โดเมนย่อย
    "https://www.google.com/ccm/collect?u=https://www.set.or.th/api/cms/v1/news/set",  # แค่มีข้อความใน query
    "",
    None,
])
def test_other_urls_are_not_the_news_api(url):
    assert set_news._is_news_api_url(url) is False


# ── _fetch_once: ท่าจริงที่จับได้ — 302 จากโฮสต์หลัก แล้ว 200 จากโฮสต์ปลายทาง ──


def test_fetch_once_accepts_the_answer_from_the_redirect_target(monkeypatch):
    page = FakePage(after_goto=[FakeResponse(302, url=DIRECT),
                                FakeResponse(200, _PAYLOAD, url=REDIRECTED)])
    _fake_stack(monkeypatch, page)
    out = set_news._fetch_once(1, 45)       # เดิม: PlaywrightTimeout (รอคำตอบที่มาถึงแล้ว)
    assert [(r["symbol"], r["id"]) for r in out] == [("AOT", "77")]


def test_fetch_once_reports_a_block_from_the_redirect_target(monkeypatch):
    """โฮสต์ปลายทางปฏิเสธ = โดนกัน ต้องรายงาน Blocked + สถานะจริง ไม่ใช่ Timeout เฉย ๆ"""
    page = FakePage(after_goto=[FakeResponse(302, url=DIRECT),
                                FakeResponse(403, url=REDIRECTED)])
    _fake_stack(monkeypatch, page)
    with pytest.raises(set_news.SetNewsBlocked) as ei:
        set_news._fetch_once(1, 45)
    assert ei.value.status == 403


def test_fetch_once_still_ignores_a_200_from_outside_set(monkeypatch):
    page = FakePage(after_goto=[FakeResponse(
        200, _PAYLOAD, url="https://evil.example/api/v1/news/set?sourceId=company")])
    _fake_stack(monkeypatch, page)
    with pytest.raises(set_news.PlaywrightTimeout):
        set_news._fetch_once(1, 45)


# ── fetch_news_details: แวะหน้ารายการก่อนอ่าน F45 — ใช้เงื่อนไขรอคำตอบตระกูลเดียวกัน ──


def test_news_details_warmup_accepts_the_redirect_target(monkeypatch):
    """คำขอ API ของหน้ารายการถูกส่งต่อ → เดิมรอจนหมด 90 วิแล้วโยนออก = F45 รอบนั้นไม่ได้ตัวเลข"""
    page = FakePage(during_goto=[FakeResponse(302, url=DIRECT),
                                 FakeResponse(200, _PAYLOAD, url=REDIRECTED)])
    _fake_stack(monkeypatch, page)
    set_news.fetch_news_details(["https://www.set.or.th/th/market/news-and-alert/newsdetails?id=1"])
    assert page.matched is not None and page.matched.url == REDIRECTED
