# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## โปรเจกต์นี้คืออะไร

ระบบเทรดหุ้นไทย (SET) แนว "ปฏิกิริยาราคาหลังประกาศงบ" — Telegram bot ที่สแกนหาหุ้นตอบรับงบดี ให้คะแนนสัญญาณ เฝ้า watchlist ช่วงตลาดเปิด และดึงข่าวแจ้งงบจากเว็บ SET อัตโนมัติ รันบน Windows เครื่องเดียว ไม่มี server

ภาษาในโค้ด: comment และข้อความ UI เป็นภาษาไทย — เขียนโค้ดใหม่ให้เป็นสไตล์เดียวกัน

## คำสั่งที่ใช้บ่อย

```
python -m pip install -r requirements.txt   # ติดตั้ง dependencies
python -m playwright install chromium       # จำเป็นสำหรับดึงข่าว SET (ครั้งแรกครั้งเดียว)

python telegram_bot.py        # รันบอท (entry point หลัก) — ต้องมี BOT_TOKEN ใน .env
python stock_lookup.py AOT    # ดูหุ้นรายตัวผ่าน CLI (ไม่ต้องมีบอท)
python scanner.py             # สแกนหาหุ้นตอบรับงบดีด้วยมือ
python set_news.py            # ดึงข่าวแจ้งงบจากเว็บ SET (ทดสอบ Playwright)
python stats.py               # สถิติย้อนหลังจาก scan_log.csv (คะแนนทำนายได้จริงไหม)
python shadow.py              # ไม้เงา — จำลองเทรดทุกตัวที่ติดสแกนตามกติกา ⛔/20 วัน
python backtest.py            # backtest ระบบคะแนนกับข้อมูล ~2 ปี (ใช้เวลา 5-10 นาที)
```

- `เริ่ม Bot.bat` — รันบอทแบบเห็นหน้าต่าง พร้อม auto-restart ใน 15 วินาทีถ้า crash (Ctrl+C = ปิดปกติ ไม่วนกลับ) · exit code 3 = มีบอทอีก instance ถือ lock อยู่ → ไม่วน restart
- `run_bot.bat` + `start_bot_hidden.vbs` — loop เดียวกันแบบไม่มีหน้าต่าง (โครงเดียวกับบอท HK/US) ใช้กับ autostart
- `ติดตั้งเปิดเองตอนบูต.bat` — สร้าง `StockLookupBot.lnk` ใน Startup → `wscript start_bot_hidden.vbs` (ลบ .bat ตัวติดตั้งเก่าที่เปิดหน้าต่างให้ด้วย)
- กันรันซ้อน: `instance_lock.py` จอง TCP port **48952** บน localhost ตลอดอายุ process (US 48962 / HK 48972 — รันคู่กันได้) · รันซ้อน = `SystemExit(3)` ก่อนแตะ Telegram
- `python -m pytest` — เทสต์ใน `tests/` · `tests/conftest.py` **บล็อกเน็ตทุกทาง** (urllib / curl_cffi·yfinance / requests / httpx / playwright → `NetworkBlocked` ซึ่งเป็น BaseException ทะลุ `except Exception` ของโค้ดจริง) และ **redirect ไฟล์ state** (chat_ids / watchlist / digest_state / .yf_cache ฯลฯ) ไป tmp — เทสต์ที่ลืม stub ล้มทันที ไม่แตะของจริง · CI: `.github/workflows/ci.yml` รันชุดนี้บน push/PR (Python 3.12 + 3.14) · ครอบคลุมเฉพาะส่วน "วิเคราะห์"/PHASE 0 (`ta_prompt`, `dashboard_feed`, `next_earnings_date`, ปุ่ม/handler ใหม่) + เมนู "/" (`test_commands_menu.py`) — โมดูลเก่ายังไม่มีเทสต์ ตรวจด้วยการรันสคริปต์นั้นตรงๆ (ทุกโมดูลรันเดี่ยวได้) · `tests/test_ta_prompt_matches_dashboard.py` รัน `taPrompt()` ตัวจริงจาก `market_dashboard.js` ใน Node มาเทียบ (skip ถ้าไม่มี node/ไฟล์ dashboard)

## สถาปัตยกรรม

```
telegram_bot.py   ← entry point: handler + scheduled jobs ทั้งหมด
  ├── stock_core.py   ← โมดูลกลาง: ดึงข้อมูล Yahoo, คำนวณสัญญาณ, คะแนน, watchlist, คลังวันงบ
  ├── instance_lock.py ← กันรันซ้อน: จอง TCP port 48952 (port จากบอท US)
  ├── bot_status.py   ← คำสั่ง "สถานะ" / /status: สุขภาพบอทจากไฟล์+memory ไม่ยิง API (port แนวคิดจากบอท US bot/status.py)
  ├── scanner.py      ← สแกนหุ้นตอบรับงบ (เกณฑ์: ตอบรับ ≥2%, วอลุ่ม ≥1.5 เท่า)
  ├── set_news.py     ← ดึงข่าวแจ้งงบจากเว็บ SET ผ่าน Playwright
  ├── stats.py        ← สถิติจาก scan_log.csv (+สรุปไม้เงาจาก cache)
  ├── shadow.py       ← ไม้เงา: replay ทุกแถวใน scan_log เป็นเทรดจำลอง
  ├── ta_prompt.py    ← ข้อความ PHASE 0 สำหรับ Gem เทคนิค (port ตัวต่อตัวจาก taPrompt() ของ dashboard)
  └── dashboard_feed.py ← อ่าน payload ของ Trading_Dashboard (site/data ในเครื่อง → HTTPS) คืนหุ้นทีละตัว
stock_lookup.py       ← CLI ดูหุ้นรายตัว (ใช้ stock_core เหมือนบอท)
backtest.py           ← จำลองระบบคะแนนกับวันงบเก่าจาก Yahoo
tests/                ← pytest (ดู "คำสั่งที่ใช้บ่อย")
```

### ta_prompt.py + dashboard_feed.py — คำสั่ง "วิเคราะห์" (ปุ่ม 📐)

- โปรเจกต์ `Trading_Dashboard` (โฟลเดอร์ข้างเคียง / deploy ที่ `DASHBOARD_URL`) เป็น**แหล่งอ่านอย่างเดียว** — ห้ามแก้ไฟล์ของมันจากที่นี่ · โครง payload: `site/data/manifest.json` (`schema_version` 1, `build_id` hex) → `data/<build_id>/core.json` (`asof`, `markets.TH.{asof,indexName,intraday,bench.close}`) + `stocks-TH.json` (`{"stocks":[…]}` ~882 ตัว)
- `dashboard_feed.load_stock(sym, "TH", site_dir=…, url=…, max_age_days=…)` → `(stock | None, market_meta)` — ลำดับ: `DASHBOARD_SITE_DIR` ในเครื่อง → ถ้าไม่มี/เก่ากว่า `scanner.LOCAL_MAX_AGE_DAYS` (5 วัน) → HTTPS `DASHBOARD_URL` (ต้องส่ง User-Agent แบบเบราว์เซอร์ — Cloudflare error 1010 บล็อก `Python-urllib`) → HTTPS ล้มแต่ในเครื่องมีของเก่า → ใช้ของเก่าพร้อม `meta["stale"]=True` → ไม่มีอะไรเลย → โยน `DashboardUnavailable` (exception ชนิดเดียวที่ handler จับ) · `schema_version` ≠ 1 หรือ `build_id` ไม่ใช่ `^[a-f0-9]{8,64}$` → ปฏิเสธทันที ไม่ลองทางอื่น (กัน path traversal) · cache core+stocks ตาม `(source, build_id)` เก็บ build เดียว, manifest อ่านใหม่ทุกครั้ง · stdlib ล้วน ไม่อ่าน env เอง (telegram_bot ส่งค่ามาให้)
- `ta_prompt.build_ta_prompt(stock, meta, next_earn)` = `taPrompt()` ของ `market_dashboard.js` **ทุกบรรทัด ยกเว้น ข.8** (วันงบ — payload TH ไม่มี `ed` จึงใช้ `stock_core.next_earnings_date()` อ่านคลังวันงบในเครื่อง manual ชนะ auto ไม่ยิง Yahoo) — จุดที่ JS กับ Python ต่างจนพลาดได้: `f()` ต้องเท่ากับ `toLocaleString('en-US',{maximumFractionDigits:d})` (Decimal + ROUND_HALF_UP, คอมมา, ตัดศูนย์ท้าย) · `vmax3` เช็ค `is not None` ไม่ใช่ truthiness · `rs`/`bis` = 0 ต้องโชว์ 0 · ทุกค่า None → "ไม่มีข้อมูล" ห้ามใส่ 0/เว้นว่าง · **แก้เทมเพลตฝั่ง dashboard เมื่อไหร่ต้องแก้ที่นี่ให้ตรง** (drift test จะแดง)
- ฝั่งบอท: `_ta_reply(message, sym)` ใช้ร่วมระหว่างคำสั่ง `วิเคราะห์`/`ta` และ callback `ta:SYM` — ส่ง `<pre>` (html.escape แล้ว) ให้กดคัดลอกทั้งก้อน + ปุ่ม URL `GEM_TA_URL` · **ส่งด้วย `reply_text` ตรง ไม่ผ่าน `_reply_long`** (ตัดตามบรรทัดจะผ่ากลาง `<pre>`) — ยาว ≈1,400 ตัวอักษร มีเทสต์ขอบบน · ไม่มีหุ้นใน payload → บอกตรงๆ ไม่ fallback ไปคำนวณเอง · ข้อมูลเก่า → ส่งให้พร้อม ⚠️ ไม่ปฏิเสธ · บอทไม่วิเคราะห์เอง ไม่เรียก Gemini API — ผู้ใช้เอาบล็อกไปวางใน Gem พร้อมรูป Weekly+Daily
- env: `DASHBOARD_SITE_DIR` (โฟลเดอร์ `site` ของ Trading_Dashboard; ว่าง = ใช้เว็บ), `DASHBOARD_URL` (default `https://sakura.peodbot.com`), `GEM_TA_URL` (Gem ผูกบัญชี Google รายคน — **ห้าม hardcode ลงโค้ด/เอกสาร** อยู่ใน `.env` เท่านั้น; ว่าง = หน้ารายการ Gems) — อ่านผ่าน `scanner._env_value` · คำสั่ง `คำอธิบายงบ`/`mda XXX` แค่ประกอบลิงก์ `https://earningsradar.pages.dev/company/XXX/` ไม่ยิงเว็บ

### stock_core.py — หัวใจของระบบ

- **ทุก request ไป Yahoo ต้องผ่าน `_FETCH_LOCK` เดียว** (บอทรันหลาย job พร้อมกัน — lock กันทั้ง race และ rate limit) ใช้ session `curl_cffi` ปลอมเป็น Chrome + `_retry()` exponential backoff
- Ticker ไทยไม่ต้องใส่ `.BK` — ระบบลอง `.BK` ก่อนแล้วค่อยลองตรงๆ (รองรับหุ้น US ด้วย)
- ดึงราคา 1 ปีใน request เดียว แล้วคำนวณทุกอย่างจากชุดนั้น (5 วัน / 3 เดือน / 52 สัปดาห์ / สัญญาณหลังงบ) — ปรัชญาของระบบ: ตัวเลข "คำนวณย้อนหลังได้เสมอ" ปิดบอทไปนานแค่ไหนกลับมาก็ถูกต้อง
- Cache 3 ชั้น: ชื่อบริษัท (ถาวร ใน `.yf_cache/ticker_names.json`), วันงบ (refresh วันละครั้ง ใน `.yf_cache/earnings_dates.json`), ผลลัพธ์ทั้งชุด (TTL 60 วิ ช่วงตลาดเปิด / 180 วินอกเวลา)
- **วันงบที่บันทึกเอง (manual) ชนะวันจาก Yahoo เสมอ** — `set_manual_earnings_date()` คือช่องทางที่ set_news.py ป้อนวันงบแม่นๆ เข้าระบบ
- **วันตอบรับงบเลือกแท่งตามเวลายื่น** (`reaction_bars`, 25 ธ.ค. 2026): ยื่นหลังปิดตลาด → วันซื้อขายแรกหลังวันยื่น · ก่อนเปิด → วันนั้น · ระหว่างวัน/ไม่รู้เวลา → สองวันซื้อขายแรก เลือกวันที่วอลุ่มพุ่งกว่า (กติกาเดิมของทุกกรณี — หยิบแท่งก่อนข่าวมาเป็นวันตอบรับราว 1 ใน 5 ของงบที่ยื่นหลังปิด) · เวลายื่นจาก `set_news.results_filed_at()` = ฉบับแรกของชุดเอกสาร (ห่างกันไม่เกิน `FILING_BATCH_DAYS` วัน) · ข้ามแท่งวอลุ่ม 0 (แท่งหลอกวันหยุดของ Yahoo) · ยังไม่มีแท่งหลังข่าว = None และการ์ดหุ้นขึ้นว่ารอ · `since_earnings_pct` เริ่มจากราคาปิดก่อนแท่งแรกชุดเดียวกัน · `_post_earnings_signals` ยังนับจากวันยื่นตามสูตรคะแนนเดิม · `backtest.py` ไม่มีเวลายื่น จึงยังเป็นกติกาสองวันแรก
- `signal_score()` ให้คะแนน 0-15 (`SCORE_MAX`) — **น้ำหนักมากสุดคือความต่อเนื่องของการปรับขึ้น (6 คะแนน)** ซึ่งต้องพิสูจน์ด้วยเวลา: วันแรกหลังงบได้สูงสุด 11, ⭐⭐⭐ (13+) เป็นไปได้เฉพาะหุ้นที่ทะลุไฮ 3 เดือนและทำไฮต่อเนื่องจริง — ถ้าจะแก้สูตรคะแนน ต้องปรับ `stats.py` / `backtest.py` (BANDS) และเอกสารให้ตรงกัน

### telegram_bot.py — jobs ตามเวลา (ทั้งหมด Asia/Bangkok)

| เวลา | job |
|---|---|
| 07:00-09:45 และ 17:00-21:45 ทุก 10 นาที | poll ข่าวแจ้งงบจากเว็บ SET |
| 08:30 | heartbeat "✅ บอททำงานปกติ" — ครั้งเดียวต่อวัน (key `alive_last_sent`) + startup fallback (หน่วง 25 วิ): เครื่องบูตสาย/รีสตาร์ทก็ยังได้ ✅ ของวันนั้น |
| 08:45 | เตือนหุ้นใน watchlist ที่งบออกวันนี้/พรุ่งนี้ — มี startup fallback (หน่วง 360 วิ, ก่อน 16:30) แบบเดียวกับสรุปงบเช้า |
| 08:55 | สรุปงบเช้า — รวบหุ้นแจ้งงบตั้งแต่เย็นวาน+เช้านี้เป็นข้อความเดียว · ดึงข่าวให้ครบก่อนส่งเสมอ (`_ensure_morning_news`) |
| 10:30 | ยืนยันรอบเช้า — หุ้นงบโตแรงเมื่อคืน แบ่ง ✅ ตลาดยืนยัน / 😐 / ❌ ตัดทิ้ง ตาม %วันนี้+วอลุ่มสะสม (ไม่มีตัวโตแรง = ไม่ส่ง) · ดึงข่าวก่อนส่งถ้ายังไม่มีข่าวเช้านี้ |
| 10:00-17:00 ทุก 15 นาที | เช็ค watchlist — เด้งเฉพาะตอนสถานะเปลี่ยน (🔥 ทะลุไฮ 3 ด. / 📈 ไฮใหม่ / ⛔ หลุด Low ก่อนงบ) |
| 17:30 | สแกนอัตโนมัติหลังปิดตลาด — จบแล้วอัปเดต cache ไม้เงา (`shadow.update_shadow`) ต่อท้าย — ครั้งเดียวต่อวัน (key `scan_last_run`) + startup fallback (หน่วง 450 วิ, เฉพาะหลัง 17:30): เปิดคอมค่ำก็ไม่เกิดรูใน scan_log/ไม้เงา |
| 17:45 | รายงานไม้เปิด (เฉพาะ chat ที่มีไม้จริงเปิด): R ปัจจุบัน / % ถึงเส้น ⛔ / วันเงียบ + ⚠️ ตามกติกา workflow — มี startup fallback (หน่วง 390 วิ, เฉพาะหลัง 17:45) |
| อาทิตย์ 19:00 (job รายวัน) | ปฏิทินงบ 14 วันข้างหน้า จาก `stock_core.upcoming_earnings()` — กันซ้ำรายสัปดาห์ด้วย anchor "วันอาทิตย์ล่าสุด" (key `calendar_last_sent`) จึงลงเป็น job รายวัน + startup fallback (หน่วง 420 วิ): คอมปิดวันอาทิตย์ก็ส่งชดเชยครั้งแรกที่เปิดในสัปดาห์นั้น |
| ตอนเปิดบอท | startup catch-up: ดูจากอายุข้อมูลข่าว (mtime ของ `news_seen.json` — ห้ามใช้ `last_alive.json` เพราะโดน alive_job เขียนทับก่อน catch-up อ่าน) ถ้าเก่าเกิน 20 ชม. ดึงข่าวย้อนหลัง (สูงสุด 7 วัน) มาเก็บตกวันงบ |
| ตอนเปิดบอท (หน่วง 300 วิ) | startup digest: ส่งสรุปงบเช้าถ้าวันนี้ยังไม่ได้ส่ง **และเลย 08:55 แล้ว** (รองรับผู้ใช้เปิดคอมสาย ~09:30 เกินเวลา job 08:55 · บูตก่อน 08:55 ไม่ส่ง รอ job ตามเวลา — ส่งตอนบูตเช้าจะทำให้ข่าวงบช่วงเช้าตกสรุปทั้งวันนี้และพรุ่งนี้) — ยืนยันรอบเช้าก็มี fallback แบบเดียวกัน (หน่วง 330 วิ, เฉพาะช่วง 10:30-12:00) |
| ทุก 30 นาที (รอบแรกวินาที 600) | `catchup_job`: เรียก `startup_*_job` ของรายงานรายวันซ้ำ (heartbeat / digest / confirm / reminder / openpos / calendar / scan) — เก็บรอบที่พลาดเพราะเครื่องหลับ และรอบที่ล้ม · ข้าม job ที่ `_done` วันนี้แล้วและไม่เคยล้ม (ไม่ build ซ้ำเปล่า ๆ) · ไม่รวมเก็บตกข่าว · log INFO `catch-up: retrying failed job <name>` เฉพาะ job ที่เคยล้มวันนี้ (`key in _fail_counts`) — job ที่แค่ยังไม่ถึงเวลา (เช่น heartbeat ทุกรอบ, scan/openpos ก่อน 17:30/17:45) เงียบ กันสแปม ~55 บรรทัด/วัน |

- **งานชุดเปิดบอท (`startup_*`) ต้องลงด้วย `job_kwargs=BOOT_JOB`** (`misfire_grace_time=None`): PTB ลงงานก่อนต่อ Telegram แล้วจึงเริ่มตัวตั้งเวลา — เช้าที่เพิ่งบูตเครื่องใช้ 22–40 วิ งานที่นัดวินาทีที่ 20/25 จึงสาย และค่าเริ่มต้นของ APScheduler ทิ้งงานที่สายเกิน 1 วิโดยไม่ลองใหม่ (5 เช้าใน ธ.ค. 2026) · เทสต์ `tests/test_slow_boot.py`
- **รายงานเช้าต้องมีข่าวเช้านั้นก่อนส่ง** (`_ensure_morning_news` — เหตุ 15 และ 22 ธ.ค. 2026: เปิดเครื่องหลัง 09:45 สรุปเช้าออกไปโดยไม่มีบริษัทที่แจ้งเช้านั้น): สรุปงบเช้า/ยืนยันรอบเช้าดึงข่าวเองเมื่อยังไม่มีรอบที่เก็บครบหลังเวลาส่ง (สายกว่าช่วงเฝ้าข่าว = นับรอบท้ายช่วง ตั้งแต่ 09:35) รอไม่เกิน `MORNING_NEWS_WAIT_S` (360 วิ) · ดึงไม่สำเร็จแต่มีข้อมูล = ส่งพร้อม ⚠️ ใต้หัวเรื่อง · ดึงไม่สำเร็จและไม่มีอะไรจะส่ง = raise ให้ catch-up ลองใหม่ (ไม่รู้ ≠ ไม่มี) · การดึงข่าวทุกทาง (เก็บตก/เฝ้าข่าว/ก่อนรายงานเช้า) เข้าคิวผ่าน `_news_poll_lock` ตัวเดียว และต้องถือคิวก่อนเช็คเวลา เพราะ mtime ของ `news_seen.json` ขยับก่อนอ่านตัวเลข F45 เสร็จ
- **job รายวันล้มต้องไม่เงียบ** (`_run_guarded`, port แนวคิดจาก HK/US): `X_job` / `startup_X_job` ทั้ง 12 ตัวเรียก core ผ่านตัวห่อนี้ — exception จากขั้น build หลุดออกมา (ไม่กลืนเงียบแล้ว) → นับใน `_fail_counts[(job, วัน)]` + broadcast "⚠️ <job> ล้มเหลว: … จะลองใหม่ ~30 นาที (n/3)" → `catchup_job` ลองใหม่ · ครบ `JOB_MAX_TRIES = 3` → แจ้งว่าหยุดลองวันนี้ · key รายวันใน `digest_state` ยังเขียนเฉพาะเมื่อส่งถึงเหมือนเดิม (= claim) · **ส่งล้มทุก chat ก็นับว่าล้ม** (ทุกรายงาน: มีของจะส่งแต่ไม่ถึงสักแชท = raise ให้ catch-up ลองใหม่ — ได้บางแชท = log พอ ไม่ส่งซ้ำ) · reminder/openpos build ต่อ chat: build ล้มทุก chat และไม่มีใครได้ก็นับว่าล้มเช่นกัน · นับใน memory — restart เริ่มใหม่
- **ดึงข่าว SET ล้ม: รู้สาเหตุ ล้มเร็ว เว้นระยะ แล้วไม่ลืมแจ้ง ✅** (incident 1 ก.ย. 2026 — ล้ม 16 รอบติด 17:05-19:35 รอบละ 90 วิ ทุกอาการหน้าตาเหมือนกันใน log แล้วรีบูตเช้าถัดมา รอบที่สำเร็จเงียบสนิท) · `set_news`: ดัก `page.on("response")` ก่อน `goto` — API ตอบไม่ใช่ 200 → `SetNewsBlocked(status)`, ได้หน้ากันบอท (`_is_challenge_html`) → `SetNewsChallenged` โยนทันทีที่ `goto` จบ ไม่รอ `expect_response` จนหมด `RESPONSE_TIMEOUT_S` (45 วิ — เป็นค่า default ของ `goto` ด้วย ไม่งั้นมี retry แล้วค้างได้ 3 นาที) · แต่ SPA มักยิง XHR ข่าว **หลัง** domcontentloaded (สรุปจาก incident 1 ก.ย. — หลักฐานที่มีคือ "ไม่มี 200 มาก่อนหมดเวลา") ใบที่ถูกปฏิเสธจึงมักมาตอนกำลังรอ → `_timeout_reason` แปลง timeout เป็น `SetNewsBlocked` ถ้าระหว่างรอมีใบ != 200 (ไม่งั้น log บอก 403 แต่ธง/สถานะบอก Timeout) · `_Incapsula_Resource` **ไม่ใช่** สัญญาณบล็อก (Imperva แทรกในหน้าปกติด้วย — นับเป็นบล็อกเมื่อไหร่ข่าวหยุดทั้งระบบ) (ยืนยันจาก log จริง 3 ก.ย. 2026 ว่าหน้าปกติมีสคริปต์นี้ — ไม่ log แล้ว) · ลองใหม่ `FETCH_RETRIES` (1) ครั้งด้วย context ใหม่เฉพาะสามอาการที่ "เปิดใหม่แล้วอาจผ่าน" (Blocked / Challenged / Timeout) อาการอื่นโยนออกทันที
- ล้มติดกัน ≥3 รอบ (~30 นาที) → ⚠️ เตือนครั้งเดียวต่อการล่มหนึ่งช่วง + เว้นระยะ poll ตาม `_news_backoff_minutes` (3-4 รอบ = 20 น. / 5-6 = 40 / ≥7 = 60 เก็บใน `_news_next_try` — ไม่เคยหยุดถาวร และ `startup_catchup_job` ไม่ติด backoff) · ธง `news_outage` (`since`/`fails`/`reason`) ลง `digest_state.json` ด้วย → ✅ "กลับมาปกติ" รอดข้ามรีสตาร์ท (เดิมตัวนับอยู่ใน memory ล้วน) ล้มซ้ำระหว่างล่มแค่อัปเดตธง ไม่ ⚠️ ซ้ำ และรับ `fails` จากธงมานับต่อ (ไม่งั้นรีสตาร์ทแล้ว backoff หล่นกลับเป็น 0) · ตอนหาย: ล้างธงลงดิสก์ให้จบ **ก่อน** `await` ส่งข้อความ (ถือ `digest_state` ข้าม await = กลืน key ของ job อื่น) และ `_news_recovery_sent` กัน ✅ ซ้ำถ้าเขียนดิสก์ไม่ผ่าน
- คำสั่ง `สถานะ` ต่อท้ายบรรทัดข่าว SET ว่า `· ล่าสุด: <อาการ> @HH:MM` (เมื่อล้ม ≥1 รอบ) และ `· backoff ถึง HH:MM` (ระหว่างเว้นระยะ) — ค่ามาจาก `_news_last_error`/`_news_next_try` ฉีดผ่าน `build_status_report` เหมือนค่า memory ตัวอื่น · รีสตาร์ทกลางช่วงล่ม (ตัวนับ `fails` ใน memory เริ่มที่ 0) ยังต่อท้าย `· ⚠️ ธงล่มค้างตั้งแต่ HH:MM (ล้ม n รอบ: เหตุผล) — รอ poll ถัดไปยืนยัน` ได้จากธง `news_outage` ที่ดิสก์ (เมื่อ `fails > 0` ไม่ต่อซ้ำ — memory สะท้อนอยู่แล้ว)
- คำสั่งผู้ใช้เป็น**ข้อความภาษาไทยธรรมดา** (สแกน / ติดตาม XXX / ลิสต์ / สถิติ / สถานะ / เงา / งบ XXX วันที่ / ปฏิทิน / ข่าวงบ / สรุปงบ N / ยืนยัน / พอร์ต N / ไม้ XXX / ซื้อ-ขาย XXX ราคา / เทรด / วิเคราะห์ XXX / คำอธิบายงบ XXX) ผ่าน `handle_text()` → `_dispatch_text()` และทุกคำสั่งมี alias อังกฤษ (scan/watch/unwatch/list/stats/status/shadow/earn/calendar/news/digest/confirm/port/size/buy/sell/trades/ta/mda) เช็คแบบ case-insensitive
- เมนู "/" ใน Telegram (port จากบอท HK): `BOT_COMMANDS` ลงทะเบียนผ่าน `register_commands` (post_init — ล้มแค่ log ไม่ให้บอทตาย) และ slash ทุกตัวเป็นแค่ alias ผ่าน `cmd_alias` → ประกอบข้อความแล้วส่งเข้า `_dispatch_text` เดิม ไม่มี logic ซ้ำ (`SLASH_ALIASES` ชื่อ slash = alias อังกฤษ ยกเว้น `/price XXX` ตัดคำสั่งทิ้งเหลือ ticker เข้าโหมดดูหุ้นรายตัว) — **เพิ่มคำสั่งใหม่ต้องมี alias อังกฤษ + รายการใน `BOT_COMMANDS` ด้วย** (เทสต์ `tests/test_commands_menu.py` บังคับให้เมนูกับ alias ตรงกัน)
- **`สถานะ` / `/status`** (`bot_status.py`, port แนวคิดจากบอท US `bot/status.py`): PID/uptime · commit ที่รันอยู่ (จด `.git/HEAD` ตอน import) เทียบ HEAD ปัจจุบัน → "⚠️ HEAD ใหม่กว่า — restart" · job ทุก slot วันนี้จาก `digest_state` + `_done`/`_fail_counts` ใน memory (✅ ส่งแล้ว / ✅ ทำแล้วไม่มีอะไรส่ง / ⚠️ ล้ม n/3 / ⛔ หยุดลอง / ❌ ถึงเวลายังไม่รัน / ⏳ / — วันหยุด — heartbeat/เตือนวันงบ หยุดแค่เสาร์-อาทิตย์ ที่เหลือหยุดวันหยุด SET ด้วย ตาม core จริง) · ลิสต์ของ chat นั้น · อายุข่าว SET + ล้มติดกัน · สแกนล่าสุดจาก `scan_log.csv` · WARNING/ERROR วันนี้ใน `bot_log.txt` — **ไม่ยิง API** อ่านไฟล์/memory ล้วน ตอบทันที · โมดูล**ไม่ import `telegram_bot`** (กัน import วน) ค่าใน memory ฉีดผ่าน `build_status_report` ใน telegram_bot · log ของ apscheduler ตั้งเป็น WARNING (เดิม 97% ของ `bot_log.txt` คือ "Running job…" — ไฟล์ 1 MB ×3 เก็บได้นานขึ้น ~40 เท่า)
- position sizing (`ไม้ XXX`): เสี่ยง `RISK_PCT_PER_TRADE` (1%) ของพอร์ตต่อไม้ ÷ ระยะราคาเข้า→เส้น ⛔ (pre_earn_low) ปัดลง lot ละ 100 — ขนาดพอร์ตเก็บต่อ chat ใน `port_settings.json`
- trade journal (`ซื้อ/ขาย/เทรด`): เก็บลง `trades_log.csv` แบบ append-only ผ่าน `stock_core.log_trade` — แถวซื้อเก็บบริบท ณ ตอนเข้า (วันงบ/เส้น ⛔/คะแนน) เพราะย้อนหลังไม่ได้ ส่วนกำไร/R คำนวณตอนอ่านจาก `pair_trades` (หนึ่งไม้เปิดต่อหุ้นต่อ chat) — `stats.build_stats_report(html, chat_id)` ต่อท้ายส่วน "ไม้เงา" (จาก cache) และ "ผลไม้จริง" เทียบตามช่วงคะแนน
- ไม้เงา (`เงา` / shadow.py): ทุกแถวใน `scan_log.csv` = ไม้จำลอง (ครั้งแรกต่อ ticker+วันงบ) เข้า open วันถัดจากวันสแกน / ตัดปิดหลุด `pre_earn_low` / ครบ 20 วันทำการ — replay จากราคาย้อนหลังตามปรัชญา "คำนวณย้อนหลังได้เสมอ" **ด้วยราคาจริงไม่ adjust** (`fetch_history(..., auto_adjust=False)` — สเกลเดียวกับเส้น ⛔ ที่จดไว้ ณ วันสแกน หุ้น SET ขึ้น XD หลังงบบ่อย; stats/backtest ยังใช้ adjusted ซึ่งถูกสำหรับวัด drift) ไม่มี job เฝ้า ไม้ปิดแล้ว cache ลง `shadow_log.csv` เรียกซ้ำยิง Yahoo เฉพาะไม้ที่ยังเปิด · **แท่งวันนี้ที่ยังไม่ปิด (ก่อน `BAR_CLOSED_AFTER` 17:00) ไม่ใช้ตัดสินจุดออก** — พิมพ์ `เงา` ระหว่างตลาดเปิดได้ราคาเปิดเข้าไม้/โชว์ราคาปัจจุบัน แต่ ⛔/ครบเวลาตัดสินจากราคาปิดจริงเท่านั้น (เดิมปิดไม้ที่ราคาระหว่างวันแล้ว cache ถาวร) — BANDS ใช้ของ stats (lazy import ใน `_bands()` กัน import วนกับ stats ที่เรียก shadow)
- ข้อความ Telegram เป็น HTML, จำกัด 3900 ตัวอักษร/ข้อความ — ส่งข้อความยาวต้องใช้ `_reply_long` / `_send_long`
- แนวคิดสามคำสั่งหลัก: **สแกนหา → ติดตามเฝ้า → ลิสต์ดู** — เฉพาะ "ติดตาม" เท่านั้นที่ทำให้บอทเฝ้าและเด้งเตือน
- สุขอนามัยลิสต์: `build_watchlist_summary` คืน `(text, stale)` — ตัวที่โดน ⛔ / งบเกิน 60 วัน / ไม่รู้วันงบ ติดป้าย 🗑 พร้อมปุ่มลบ (callback `unwatch:SYM`) ยกเว้นตัวที่งบรอบใหม่ ≤14 วัน (ติดตามรองบ) — คีย์บอร์ดใต้ลิสต์ = แถว 🗑 ของตัวหมดสภาพ ต่อด้วยแถว 📐 (callback `ta:SYM`) ของทุกตัวในลิสต์ 15 ตัวแรก (`_list_buttons`)
- ปุ่มใต้ผลสแกน / สรุปงบ / ยืนยัน (`_watch_buttons`, เรียก 6 จุด): **หุ้นละแถว** `[➕ SYM watch:SYM] [📐 SYM ta:SYM] [📅 SYM url Earnings Radar]` — เพิ่มปุ่มต่อหุ้นให้แก้ที่ `_stock_row` จุดเดียว · ปุ่ม ➕ กับคำสั่ง "ติดตาม" ใช้ validate กลางตัวเดียวกัน (`_validated_watch_add`: regex + ลองดึงข้อมูลจริง — no-data ปฏิเสธ, Yahoo ล่มรับไว้ก่อน)

### set_news.py — จุดเปราะบางที่สุดของระบบ

เว็บ SET มีระบบกันบอท (Incapsula) — ต้องเปิด Chromium จริงผ่าน Playwright แล้ว**ดัก request ของ SPA เองมา rewrite query** (fromDate/toDate/perPage) เพราะยิง API ตรงๆ โดน 401 ถ้าเว็บ SET เปลี่ยนโครงสร้าง โมดูลนี้คือที่แรกที่พัง ข้อผิดพลาดต้องไม่ทำให้บอทหลักล้ม (โยน exception ให้ผู้เรียกจัดการ)

- **คำตอบของ API ข่าวมาจากโฮสต์อื่นได้** (วินิจฉัย 10 ธ.ค. 2026 — ตั้งแต่ ~30 พ.ย. รอบดึงข่าว ~23% ล้มด้วย `Timeout 45000ms exceeded while waiting for event "response"` ในวันปกติ): คำขอ `www.set.or.th/api/cms/v1/news/set` บางรอบถูกตอบ **302 → `api2.cms.set.or.th/api/v1/news/set`** (query ที่สลับไว้ติดไปครบ · JSON รูปเดิม · ข่าวชุดเดียวกัน) — ตัวรอคำตอบจึงเช็คด้วย `_is_news_api_url()` (path ลงท้าย `/news/set` + โฮสต์ใต้ `set.or.th`) ทั้ง `expect_response`, ตัวจับสถานะถูกปฏิเสธ (`_watch`) และ `fetch_news_details` · `_API_PATH` เหลือหน้าที่เดียวคือดัก "คำขอต้นทาง" เพื่อสลับ query (**ห้ามเอากลับไปเช็คคำตอบ**) · อาการ timeout ทั้งที่หน้าเว็บโหลดครบและไม่มีใบถูกปฏิเสธ = สงสัย URL คำตอบเปลี่ยนก่อนสงสัยว่าเว็บช้า (จดเหตุการณ์ `page.on("response")` ของทุกใบที่มี `/api/` ดู) · เทสต์ `tests/test_set_news_redirect.py`

- `check_new_earnings_news()` นอกจากบันทึกวันงบ/ตัวเลข F45 แล้ว ยังต่อท้าย `filings_log.csv` (ทุกข่าวงบที่ยังไม่เคยเห็น — ดิบกว่า `earnings_results.csv` เพราะเก็บแม้ตัวที่อ่านตัวเลขไม่ได้) ใช้เป็นแหล่งข้อมูลของ "สรุปงบเช้า" · **mark seen เฉพาะเมื่อเขียน `filings_log` สำเร็จ** — เขียนล้ม (เช่น Excel เปิดไฟล์ค้าง) = log.warning + ข้ามแจ้งรอบนี้ ให้รอบถัดไป retry ทั้งข่าว (แจ้งช้าแทนแถวหายถาวร) · รอบที่มีแถวเขียนไม่สำเร็จ `_save_seen(complete=False)` ยังบันทึกแถวที่เขียนได้ แต่**คงเวลาไฟล์ `news_seen.json` เดิม** — mtime ของไฟล์นี้ = "เก็บครบล่าสุดเมื่อไหร่" ไม่ใช่ "ดึงสำเร็จล่าสุด": ถ้าขยับ `poll_days_back()` จะคืน 0 แล้วข่าวของเมื่อวานที่เขียนไม่ได้ไม่ถูกดึงมาลองใหม่อีก (ผลข้างเคียงที่ตั้งใจ: ระหว่างไฟล์ถูกล็อก อายุข่าวใน `สถานะ` ไม่ขยับ และเกิน 36 ชม. สแกนโหมดข่าวถอยไปโหมดสำรอง) และตัวเลขที่เขียน `earnings_results` ล้มจะคงอยู่ในคิว `f45_backlog` ลองเขียนใหม่รอบหน้า (ไม่นับ tries)
- บริษัทยื่นแก้ไขงบได้ (headline มี "(แก้ไข") — `_log_f45_result` กันซ้ำด้วย (หุ้น, งวด, ปี) แบบเทียบตัวเลข/summary กับแถวล่าสุดของงวดนั้น: เหมือนเดิม = skip (อ่านฉบับเดิมซ้ำ), ต่าง = append แถวใหม่ (ไฟล์ยัง append-only) แล้วฝั่งอ่าน (digest/ยืนยันรอบเช้า) หยิบแถว news_datetime ล่าสุดต่อ symbol เอง — ป้าย " (📝 ฉบับแก้ไข)" ฝังใน summary (ไม่เพิ่มคอลัมน์ CSV) และ flag `corrected` ติดไปกับคิว `f45_backlog.json` ด้วย
- **งบปี/ครึ่งปีมีแต่เลขสะสม → 🔥 ตัดสินจากไตรมาสล่าสุดเท่านั้น** (25 ธ.ค. 2026 — เดิม FPT ทั้งปี +38% ติด 🔥 ทั้งที่ไตรมาส 4 ขาดทุน): F45 รายไตรมาสมีคอลัมน์สะสมอยู่แล้ว `_log_cumulative` เก็บลง `f45_cumulative.csv` แล้ว `_read_f45` หักให้: Q4 = 12 เดือน − 9 เดือน ทั้งปีนี้และปีก่อน · จับคู่ด้วยเดือนสิ้นงวด (`_period_end` เช่น "2026-09") ไม่ใช่ปีบนแบบฟอร์ม เพราะบริษัทรอบบัญชีเหลื่อมกรอกไม่เหมือนกัน · ไม่มีงวดก่อนให้หัก = `quarter` เป็น None → ไม่ติด 🔥 และข้อความบอกว่าแยกไม่ได้ · `earnings_results.csv` ยังเป็นเลขบนแบบฟอร์ม (งบปี = ทั้งปี) คอลัมน์เดิม เพราะ `tools/season_report.py` อ่านตามนิยามที่ล็อกไว้ — ฝั่งอ่านใช้ `strong` / `quarter_mb` / `quarter_yoy` จาก `load_results_since` · เลข 9 เดือนของปี 2569 ที่ยื่นก่อนมีไฟล์นี้ นำเข้าครั้งเดียวจากโปรเจกต์ Fundamental analyze (834 บริษัท) · ข้อจำกัด: บริษัทที่ปรับเลขย้อนหลังระหว่างปี Q4 ที่หักได้จะคลาดเคลื่อน
- ตัวเลขอ่านจากข่าวที่หัวข้อมี "(F45)" เท่านั้น (`_is_f45_form`) — PTT/KBANK ลงเอกสาร "สรุปผลการดำเนินงาน…" อีกฉบับในนาทีเดียวกัน เดิมเปิดฉบับนั้นแล้วไม่ได้ตัวเลข
- อ่านรายละเอียด F45 ได้สูงสุด `F45_DETAIL_MAX` (15) ฉบับต่อรอบ — ตัวที่เกินโควตา/โหลดหน้าไม่สำเร็จเข้าคิว `f45_backlog.json` แล้วทยอยอ่านด้วยโควตาที่เหลือของรอบถัดๆ ไปจนหมด (ตัวเลขจากคิวลง `earnings_results.csv` อย่างเดียว ไม่แจ้งเตือนซ้ำ — คิวเก็บ 7 วัน ลองซ้ำได้ 3 ครั้ง)
- **วันพีคส่งงบ** (incident 12–13 พ.ย. 2026 — poll ล้ม 13 รอบ + ตัวเลข F45 หาย 46 บริษัท): เวลาตอบของ API โตตามจำนวนข่าว (~7 วิ + ~25 ms/ข่าว) · `poll_days_back()` นับวันปฏิทินจากรอบล่าสุดที่เก็บครบ (ดึงสำเร็จ + เขียน `filings_log` ครบทุกแถว) — **วันนี้เก็บครบไปแล้ว = 0 (เฉพาะข่าววันนี้)**, รอบแรกของวัน = 1, ศุกร์→จันทร์ = 3, สูงสุด 7 (เดิมดึง "เมื่อวาน+วันนี้" ทุกรอบ วันพีคติดกันเกิน ~1,450 ข่าวชน 45 วิ) · รอบลองซ้ำหลัง `PlaywrightTimeout` (เว็บช้า ไม่มีใบถูกปฏิเสธ) รอ `RETRY_RESPONSE_TIMEOUT_S` (90 วิ) — โดนบล็อก/เจอหน้ากันบอทยัง 45 วิ · **ข่าว F45 ที่เก่าเกิน `max_age_hours` ไม่แจ้งเตือนเหมือนเดิม แต่เข้าคิว `f45_backlog` (`_queue_late_f45`)** — เดิม `continue` ทิ้งทั้งการอ่านตัวเลข: F45 ที่เก็บตกทีหลัง (ศุกร์หลัง 21:45 → เช้าจันทร์ / หลังเครื่องปิดนาน) ไม่เคยได้ตัวเลข
- `python set_news.py --backfill 2026-10-15 [ถึงวัน]` (`backfill_f45`) — เติมตัวเลข F45 ของบริษัทที่ `filings_log` มีแต่ `earnings_results` ไม่มี: ดึงรายการข่าว**ทีละวัน** (`fetch_company_news(days_back=0, end=วัน)`) แล้วอ่านหน้า F45 รอบละ 15 ฉบับ เขียนผ่าน `_log_f45_result` ตัวเดิมด้วยเวลาข่าวจริง (รันซ้ำได้ ไม่แจ้งเตือน ไม่แตะ `news_seen`/คิว) · รันตอนบอทไม่ได้ poll ข่าว · ใช้ก่อนรันรายงานผลฤดูงบ
- `load_results_since(dt)` / `load_filings_since(dt)` อ่านย้อนหลังจาก CSV ล้วนๆ (ไม่ยิง Playwright) ให้ `build_morning_digest` ใน telegram_bot.py — ไฟล์ไม่มี/แถวเสียต้องคืนค่าว่าง ห้ามโยน exception

### scanner.py — สามโหมด (เลือกอัตโนมัติผ่าน `run_best_scan` ใน telegram_bot)

1. **โหมดข่าวแจ้งงบ (`run_filings_scan` — โหมดหลัก ตั้งแต่ 2026-07-12):** candidate = บริษัทที่แจ้งงบใน 7 วัน จาก `filings_log.csv` + `stock_core.symbols_with_recent_earnings()` (คลังวันงบ รวมที่ผู้ใช้บันทึกเองผ่านคำสั่ง "งบ") แล้วยืนยันทุกตัวด้วยข้อมูลสดจาก Yahoo ตามเกณฑ์เดิม — ครอบคลุมทุกบริษัทที่แจ้งงบจริง ไม่พึ่งความสดของ parquet และประหยัด request มหาศาล (แนวเดิมไล่หาราคาพุ่งทั้งตลาดแล้วยิง Yahoo พิสูจน์ว่า "ไม่เกี่ยวกับงบ" ทีละตัว ~83% ของ candidate ช่วงนอกฤดูงบ) ถ้ามี parquet จะใช้ `_parquet_prefilter` ช่วยคัดหยาบ — กติกาความปลอดภัย: ตัด candidate ได้เฉพาะเมื่อ parquet มี**แท่งที่ใช้ตัดสินวันตอบรับครบ** (`stock_core.reaction_bars` — กติกาเดียวกับขั้นยืนยัน) และแท่งสุดท้ายในนั้นไม่ใช่ของวันนี้ และใช้เช็คแบบ superset เท่านั้น **ใช้ได้เมื่อข้อมูลข่าวสด** (`set_news.news_data_age_hours()` ≤ 36 ชม.) ไม่สด = คืน None ให้ถอยโหมดถัดไป (fail open — เว็บ SET ล่มต้องยังสแกนได้)
2. โหมดทั้งตลาด (`run_full_scan` — สำรอง): คัดหยาบจาก parquet cache ของโปรเจกต์ Trading_Dashboard (~883 ตัว ไม่ยิง Yahoo) แล้วยืนยันเฉพาะตัวที่เข้าเกณฑ์ด้วยข้อมูลสด — ข้อมูล dashboard เก่าเกิน 5 วันจะ fallback ต่อ path ของ cache ตั้งผ่าน env var `DASHBOARD_TH_CACHE` ใน `.env` (เว้นว่าง = ข้ามโหมดนี้)
3. โหมด universe (`run_scan` — สำรองสุดท้าย): รายชื่อใน `scan_universe.txt` (~94 ตัว) ยิง Yahoo ทีละตัว

ทุกโหมดเขียน `scan_log.csv` schema เดียวกัน — เทียบสถิติก่อน/หลังเปลี่ยนวิธีได้จากคอลัมน์ `scan_date` (จุดตัด 2026-07-12) ฝั่ง `news_monitor_job` มี self-healing: คำนวณ `days_back` จากอายุข้อมูลข่าว เพื่อไม่ให้ `filings_log.csv` มีรูช่วงเว็บล่มข้ามวันขณะบอทเปิดอยู่ (สแกนโหมดหลักพึ่งความครบของไฟล์นี้)

ทุกโหมดดึงข้อมูลผ่าน `_fetch_all`: โดน Yahoo rate limit กลางคันพักครั้งเดียว (`RATE_LIMIT_PAUSE_S`) แล้วไล่ต่อจากตัวเดิม — โดนซ้ำถือว่าโควตาหมด ตัวที่เหลือคืนเป็น `rate_limited` แสดงแยกท้ายรายงาน (ไม่ปนกับ "ไม่มีข้อมูล" และไม่หายเงียบ)

## ไฟล์ข้อมูล/สถานะ (gitignore ทั้งหมด — อย่า commit)

`.env` (BOT_TOKEN, DASHBOARD_TH_CACHE, DASHBOARD_SITE_DIR, DASHBOARD_URL, GEM_TA_URL) — อ่านผ่าน python-dotenv (`utf-8-sig`) — .env มี BOM ได้, `watchlist.json`, `chat_ids.json`, `news_seen.json`, `last_alive.json`, `watch_state.json`, `scan_log.csv`, `lookup_log.csv`, `backtest_results.csv`, `bot_log.txt`, `.yf_cache/`, `filings_log.csv` (ใครแจ้งงบเมื่อไหร่ — ดิบกว่า earnings_results.csv รวมตัวที่อ่านตัวเลขไม่ได้ด้วย), `digest_state.json` (กันส่งรายงานอัตโนมัติซ้ำ — key รายวัน `last_sent` / `confirm_last_sent` / `remind_last_sent` / `openpos_last_sent` / `alive_last_sent` / `scan_last_run` + รายสัปดาห์ `calendar_last_sent` เก็บ anchor วันอาทิตย์ล่าสุด + ธง `news_outage` ตอนดึงข่าว SET ล่ม), `port_settings.json` (ขนาดพอร์ตต่อ chat สำหรับคำนวณขนาดไม้), `trades_log.csv` (บันทึกไม้จริง — append-only เหมือน scan_log), `shadow_log.csv` (ไม้เงาที่ปิดแล้ว — cache สร้างใหม่ได้เสมอจาก scan_log), `f45_backlog.json` (คิว F45 ที่ยังไม่ได้อ่านตัวเลข — วันพีคเกินโควตาต่อรอบ), `f45_cumulative.csv` (กำไรสะสม 3/6/9/12 เดือนจาก F45 ไว้แยกไตรมาส 4 — หายแล้วแยกของปีนั้นไม่ได้ จึงอยู่ในรายการสำรองของ `tools/backup_state.py`)

ไฟล์ log แบบ append (scan_log, lookup_log) คือข้อมูลสะสมที่ใช้วิเคราะห์ย้อนหลัง — เปลี่ยน schema คอลัมน์ต้องระวังไฟล์เก่าที่มีอยู่

ไฟล์สถานะ JSON ทุกไฟล์เขียนผ่าน `stock_core.save_json_atomic` (เขียน .tmp แล้ว os.replace — ไฟดับกลางคันไฟล์เดิมยังอยู่) และไฟล์สำคัญ (chat_ids, watchlist, คลังวันงบ) อ่านผ่าน `stock_core.load_json_or_backup` (ไฟล์เสียถูกเก็บเป็น `.bak` ไว้กู้ ไม่ทับทิ้งเงียบๆ) — เขียนโค้ดใหม่ที่แตะไฟล์สถานะให้ใช้คู่นี้เสมอ

## เอกสารประกอบ (ต้องอัปเดตให้ตรงเมื่อแก้พฤติกรรมระบบ)

- `คู่มือการใช้งาน.txt` — คู่มือผู้ใช้ฉบับเต็ม
- `วงจรระบบ.txt` — อะไรทำงานเมื่อไหร่ บอทต้องเปิดตอนไหน ข้อมูลประเภทไหนหายได้/ไม่หาย
- `workflow เทรดหลังงบ.txt` — กติกาการตัดสินใจเทรด (จุดเข้า/จุดตัดขาดทุน) ที่ระบบนี้ออกแบบมารองรับ
