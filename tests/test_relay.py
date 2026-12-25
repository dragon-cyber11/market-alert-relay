"""FJ 릴레이 전체 흐름. 가짜 파이낸셜주스·텔레그램·Gemini 로 돌린다."""
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse

from fakes import Fake, Telegram, botlib, gemini
import calendar_prealert as pre
import calendar_relay as cal
import financialjuice_relay as fj
import release_watch as rw

botlib.log = lambda m: None


def iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.12")


class FJ:
    """가짜 파이낸셜주스. news 는 {번호: 글}."""

    def __init__(self, f):
        self.news, self.cal, self.fail, self.info = {}, [], 0, "tok1"
        f.routes["/home"] = lambda h, p, b: (200, {}, ("<script>var info = '%s';</script>" % self.info).encode())
        f.routes["/api/Startup"] = self.startup
        f.routes["/api/GetCalendar"] = lambda h, p, b: self.wrap(p, self.cal)
        fj.HOME_URL, fj.API_URL = f.url + "/home", f.url + "/api/"

    def wrap(self, path, data):
        if self.fail:
            return self.fail, {}, b""
        if urllib.parse.parse_qs(path.split("?")[1])["info"][0] != '"%s"' % self.info:
            if "Startup" not in path:             # 실제 동작: 일정은 500, 뉴스는 빈 목록
                return 500, {}, b"not a valid Base-64 string"
            data = {"News": []}
        body = json.dumps(data, ensure_ascii=False).replace("&", "&amp;").replace("<", "&lt;")
        return 200, {}, ('<?xml version="1.0"?><string xmlns="x">%s</string>' % body).encode()

    def startup(self, h, path, b):
        old = int(urllib.parse.parse_qs(path.split("?")[1])["oldID"][0])
        ids = [i for i in sorted(self.news, reverse=True) if not old or i < old][:20]
        return self.wrap(path, {"News": [self.news[i] for i in ids]})

    def add(self, nid, title, age=5, **kw):
        self.news[nid] = dict({"NewsID": nid, "Title": title, "DatePublished": iso(time.time() - age),
                               "Level": "", "HasE": False, "FCName": ""}, **kw)


class Relay(unittest.TestCase):
    def setUp(self):
        self.f = Fake()
        self.tg, self.fj = Telegram(self.f), FJ(self.f)
        gemini(self.f, delay=0.02)
        self.dir = tempfile.mkdtemp()
        for m, names in ((fj, ("LAST_ID_FILE", "HEARTBEAT_FILE", "HANDLED_FILE", "INFO_CACHE_FILE", "FAIL_FILE")),
                         (pre, ("STATE_FILE", "CACHE_FILE")), (cal, ("STATE_PATH",)), (rw, ("STATE_FILE",))):
            for n in names:
                setattr(m, n, os.path.join(self.dir, os.path.basename(getattr(m, n))))
        self.restart()
        self.fj.add(100, "old news")
        fj.poll_news()                 # 첫 실행: 기준만 잡고 안 보낸다
        self.assertEqual(self.tg.got, [])

    def restart(self):
        """프로세스가 새로 뜬 것과 같게 — 파일에 남은 것만 이어진다."""
        fj._handled = fj._fail = None
        fj.SEND_LOG.clear(); fj.FEED_LAG.clear()
        pre._events, pre._fetched_at, pre._next_try = [], None, 0.0
        cal._next_check = 0.0

    def heads(self):
        return [t.split("\n")[0] for t in self.tg.texts]


class News(Relay):
    def test_순서대로_한_번씩_번역해서(self):
        for i in range(1, 14):
            self.fj.add(100 + i, "headline number %d" % i, Level="active-critical" if i == 3 else "")
        fj.poll_news(); fj.poll_news()
        self.assertEqual(self.heads(), [("🚨 " if i == 3 else "") + "번역:headline number %d" % i for i in range(1, 14)])
        clock = time.strftime("%H:%M", time.gmtime(time.time() - 5 + 9 * 3600))
        self.assertEqual(self.tg.texts[0].split("\n")[1], "headline number 1 (%s)" % clock)
        q = json.loads(self.tg.got[0]["entities"])[0]
        self.assertEqual((q["type"], q["offset"]), ("blockquote", len("번역:headline number 1") + 1))
        self.assertNotIn("disable_web_page_preview", self.tg.got[0])

    def test_지표는_번역기를_거치지_않는다(self):
        self.fj.add(101, "US CPI YoY Actual 3.7% (Forecast 3.6%, Previous 3.5%)")
        n = self.f.count("/g/")
        fj.poll_news()
        self.assertEqual(self.heads(), ["미국 소비자물가(CPI) 전년 대비 실제 3.7% (예상 3.6%, 이전 3.5%)"])
        self.assertEqual(self.f.count("/g/"), n)

    def test_거르기와_중복(self):
        self.fj.add(101, "National Early Warning System alert test")
        self.fj.add(102, "FX Session Morning Juice: US")
        self.fj.add(103, "Some own post", HasE=True)
        self.fj.add(104, "CNBC article", HasE=True, FCName="CNBC")
        self.fj.add(105, "real  News")
        self.fj.add(106, "Real news")                       # 띄어쓰기·대소문자만 다른 같은 글
        self.fj.add(107, "two hours old", age=7200)
        fj.poll_news()
        self.assertEqual(self.heads(), ["번역:CNBC article", "번역:real  News"])
        self.fj.add(108, "real news")
        self.restart(); fj.poll_news()                      # 재시작해도 24시간 안 같은 제목은 안 보낸다
        self.assertEqual(len(self.tg.got), 2)

    def test_20건_넘게_밀리면_과거_페이지까지(self):
        for i in range(1, 46):
            self.fj.add(100 + i, "n%d" % i)
        for _ in range(3):
            fj.poll_news()
        self.assertEqual(self.heads(), ["번역:n%d" % i for i in range(1, 46)])

    def test_번호는_작은데_나중에_올라온_글(self):
        """2026-12-23 22:30: 119번까지 본 뒤에 108~110번(GDP 확정치)이 올라왔고, 봇이 버렸다."""
        for i in (107, 111, 119):
            self.fj.add(i, "n%d" % i)
        fj.poll_news()
        self.fj.add(108, "US GDP QoQ Final 4.3%", age=0)
        self.fj.add(110, "US Core PCE Prices Final 2.6%", age=0)
        self.restart()                                      # 그 사이 새로 떠도
        fj.poll_news(); fj.poll_news()
        self.assertEqual(self.heads()[3:], ["번역:US GDP QoQ Final 4.3%", "번역:US Core PCE Prices Final 2.6%"])

    def test_보낸_글의_제목이_고쳐져도_다시_보내지_않는다(self):
        self.fj.add(101, "Fed's Walller speaks")
        fj.poll_news()
        self.fj.add(101, "Fed's Waller speaks")
        self.restart(); fj.poll_news()
        self.assertEqual(len(self.tg.got), 1)

    def test_옛_형식에서_넘어와도_겹치거나_빠지지_않는다(self):
        for i in (101, 102, 103):
            self.fj.add(i, "n%d" % i)
        os.remove(fj.HANDLED_FILE)                          # 옛 봇: 마지막 번호와 제목만 적어 뒀다
        fj.atomic_write(fj.LAST_ID_FILE, "102")
        fj.atomic_write(fj.HANDLED_FILE, json.dumps({"n102": int(time.time())}))
        self.restart(); fj.poll_news(); fj.poll_news()
        self.assertEqual(self.heads(), ["번역:n103"])

    def test_주말처럼_오래_조용해도_다음_글을_보낸다(self):
        old = {k: t - 3 * 86400 for k, t in json.load(open(fj.HANDLED_FILE)).items()}
        fj.atomic_write(fj.HANDLED_FILE, json.dumps(old))
        self.fj.add(101, "monday news")
        self.restart(); fj.poll_news()
        self.assertEqual(self.heads(), ["번역:monday news"])

    def test_응답_없는_글은_다시_보내지_않고_나머지는_이어간다(self):
        for i in (1, 2, 3):
            self.fj.add(100 + i, "n%d" % i)
        self.tg.script = ["ok", "drop", "ok"]
        fj.poll_news(); fj.poll_news()
        self.assertEqual(self.heads(), ["번역:n1", "번역:n2", "번역:n3"])

    def test_확실히_안_간_글은_다음에_그_자리부터(self):
        for i in (1, 2, 3):
            self.fj.add(100 + i, "n%d" % i)
        self.tg.script = ["ok", (403, "bot was kicked")]
        fj.poll_news()
        self.assertEqual(self.heads(), ["번역:n1"])
        self.restart(); fj.poll_news()
        self.assertEqual(self.heads(), ["번역:n1", "번역:n2", "번역:n3"])

    def test_거부된_글_하나가_뒤를_막지_않는다(self):
        for i in (1, 2, 3):
            self.fj.add(100 + i, "n%d" % i)
        self.tg.script = ["ok", (400, "bad"), (400, "message is too long"), "ok"]
        fj.poll_news()
        self.assertEqual(self.heads(), ["번역:n1", "번역:n3"])

    def test_인증값이_만료되면_새로_받는다(self):
        self.fj.info = "tok2"
        self.fj.add(101, "n1")
        fj.poll_news()
        self.assertEqual(self.heads(), ["번역:n1"])

    def test_오래_못_가져오면_한_번만_알리고_복구도_알린다(self):
        self.fj.fail = 500
        for ago in (0, 100, 301, 400):
            fj._fail = dict(fj._fail or {}, since=int(time.time()) - ago) if ago else fj._fail
            with self.assertRaises(Exception) as c:
                fj.poll_news()
            fj.note_result(c.exception)
        self.assertEqual([h for h in self.heads()], ["⚠️ 뉴스 릴레이 오류"])
        self.restart(); self.fj.fail = 0                    # 그 사이 재시작해도 이어진다
        fj.poll_news(); fj.note_result(); fj.note_result()
        self.assertEqual(self.heads()[1:], ["✅ 뉴스 릴레이 정상화"])

    def test_오래_멎었다가_돌아오면_한_번_알린다(self):
        def beat(ago):
            fj.atomic_write(fj.HEARTBEAT_FILE, iso(time.time() - ago)[:19] + "Z latest_newsid=1 count=20\n")
        fj.note_gap("T")                       # 처음이라 기록이 없으면 조용히
        beat(600)
        fj.note_gap("T")
        self.assertEqual(self.tg.texts, [])
        beat(3000)
        fj.note_gap("T")
        fj.note_gap("T")
        self.assertEqual(self.tg.texts, ["⚠️ 뉴스 릴레이가 50분 동안 멎었다가 다시 시작했습니다."])

    def test_하트비트(self):
        self.fj.add(101, "n1", age=12)
        self.tg.script = ["drop"]
        fj.poll_news()
        hb = open(fj.HEARTBEAT_FILE).read()
        self.assertRegex(hb, r"^\d{4}-\d\d-\d\dT[\d:]+Z latest_newsid=101 count=2 send=0건성공 실패=unknown1 lag최근1건=1[23]~1[23]초")


class Calendar(Relay):
    def ev(self, title, at, cc="US", imp="1", **kw):
        self.fj.cal.append(dict({"ID": "%s%s" % (title, at), "Title": title, "RealDate": iso(at), "CountryCode": cc,
                                 "ImpID": imp, "Active": True}, **kw))

    def test_5분_전_한_통으로_묶어서_한_번만(self):
        now = time.time()
        self.ev("US CPI MoM", now + 300, Forecast="0.3%", Previous="0.2%")
        self.ev("US CPI YoY", now + 300, Forecast="3.7%", Previous="-")
        self.ev("Some Speech", now + 300, Speaker="Powell")
        self.ev("Low importance", now + 300, imp="3")
        self.ev("US PPI MoM", now + 4000, imp="2")
        for t in (0, 1, 2, 60):
            pre.tick("T", now + t)
        self.restart(); pre.tick("T", now + 90)
        hhmm = time.strftime("%H:%M", time.gmtime(now + 300 + 9 * 3600))
        self.assertEqual(self.tg.texts, ["⏰ 5분 후 지표 발표 (%s)\n\n🇺🇸 번역:Some Speech\n   Powell\n\n🇺🇸 미국 소비자물가(CPI) 전월 대비"
                                         "\n   예상 0.3%% / 이전 0.2%%\n\n🇺🇸 미국 소비자물가(CPI) 전년 대비\n   예상 3.7%% / 이전 -" % hhmm])
        self.assertEqual(self.f.count("/api/GetCalendar"), 1)      # 재시작해도 다시 받지 않는다

    def test_발표가_지났으면_안_보낸다(self):
        self.ev("US CPI MoM", time.time() - 1)
        pre.tick("T")
        self.assertEqual(self.tg.got, [])
        self.assertEqual(len(pre.events()), 1)                     # 원출처 감시는 계속 볼 수 있다

    def test_일정이_없어도_매초_다시_받지_않는다(self):
        now = time.time()
        for t in range(0, 1700, 5):
            pre.tick("T", now + t)
        self.assertEqual(self.f.count("/api/GetCalendar"), 1)
        self.fj.fail = 429
        for t in range(1800, 2400, 5):
            pre.tick("T", now + t)
        self.assertEqual(self.f.count("/api/GetCalendar"), 1 + 2)  # 실패하면 5분 뒤에

    def test_아침_일정은_하루_한_번(self):
        base = datetime.datetime(2026, 12, 28, 21, 26, tzinfo=datetime.timezone.utc)      # 화 06:26 KST
        self.ev("US CPI MoM", base.timestamp() + 7200, Forecast="0.3%")
        self.ev("JP Holiday", base.timestamp() + 7200, imp="3")
        real, cal.datetime = cal.datetime, type("D", (datetime.datetime,), {"now": classmethod(lambda c, tz=None: base)})
        try:
            for _ in range(3):
                cal._next_check = 0; cal.tick("T")
            self.restart(); cal.tick("T")
        finally:
            cal.datetime = real
        self.assertEqual(self.tg.texts, ["📈 주요 경제일정 (한국시간)\n\n── 12월 29일 (화)\n08:26 🇺🇸 미국 소비자물가(CPI) 전월 대비\n      예상 0.3%"])

    def test_인증값이_만료되면_새로_받는다(self):
        fj.get_info(); self.fj.info = "tok2"
        self.ev("US CPI MoM", time.time() + 900)
        self.assertEqual(len(cal.fetch_calendar()), 1)


class Process(Relay):
    """실제로 별도 프로세스로 띄워 본다(워크플로와 같은 방식)."""

    def test_뉴스가_몰려도_지표_원출처는_제때(self):
        rel = int(time.time()) + 6
        self.fj.cal = [{"ID": "1", "Title": "US CPI MoM", "RealDate": iso(rel), "CountryCode": "US", "ImpID": "1",
                        "Active": True, "Forecast": "0.3%", "Previous": "0.1%"}]
        page = ("The Consumer Price Index for All Urban Consumers (CPI-U) %s on a seasonally adjusted basis in %s, reported. "
                "The index for all items less food and energy rose 0.2 percent.")
        self.f.routes["/cpi"] = lambda h, p, b: (200, {}, (page % (
            ("rose 0.4 percent", "December") if time.time() >= rel + 0.3 else ("rose 0.1 percent", "November"))).encode())
        self.tg.delay = 0.15
        for i in range(1, 13):                              # 발표 2초 전에 12건이 몰린다
            self.fj.news[100 + i] = None
        real = self.fj.startup
        def startup(h, path, b):
            if time.time() < rel - 2:
                return self.fj.wrap(path, {"News": [self.fj.news[100]]})
            for i in range(1, 13):
                if self.fj.news[100 + i] is None:
                    self.fj.add(100 + i, "burst %d" % i, age=0)
            return real(h, path, b)
        self.f.routes["/api/Startup"] = startup
        boot = ("import sys,runpy; sys.path[:0]=[%r,%r]; import fakes,botlib; botlib.TELEGRAM_API=%r; botlib.GEMINI_BASE=%r; "
                "import financialjuice_relay as m; m.HOME_URL=%r; m.API_URL=%r; import release_watch as r; "
                "g=r.http_get; r.http_get=lambda u,ua,timeout=8: g(%r,ua,timeout); m.NEWS_POLL_SECONDS=1; m.run_loop(9)")
        scripts = os.path.dirname(os.path.abspath(fj.__file__))
        code = boot % (scripts, os.path.dirname(os.path.abspath(__file__)), self.f.url, self.f.url + "/g",
                       self.f.url + "/home", self.f.url + "/api/", self.f.url + "/cpi")
        env = dict(os.environ, STATE_DIR=self.dir, CONTACT_EMAIL="a@example.com")
        out = subprocess.run([sys.executable, "-u", "-c", code], env=env, cwd=self.dir, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, timeout=40)
        at = {q["text"].split("\n")[0]: i for i, q in enumerate(self.tg.got)}
        cpi = next((h for h in self.f.hits if h[1].endswith("sendMessage") and "미국 CPI" in urllib.parse.unquote_plus(h[2].decode())), None)
        self.assertIsNotNone(cpi, out.stdout)
        self.assertLess(cpi[3] - rel, 2.0, out.stdout)       # 예전 구조라면 뉴스가 다 나간 뒤
        self.assertGreater(len(self.tg.got) - at["🚨 🇺🇸 미국 CPI (12월)"], 3)   # 뉴스보다 먼저 끼어들었다
        self.assertEqual([h for h in self.heads() if h.startswith("번역:burst")], ["번역:burst %d" % i for i in range(1, 13)])
        self.assertIn("전월 +0.4% (예상 0.3%·이전 0.1%)", "\n".join(self.tg.texts))
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertNotIn("오류", out.stdout)
        self.assertNotIn("a@example.com", out.stdout)      # 연락처는 로그에 남지 않는다

    def test_지표_쪽이_통째로_고장나도_뉴스는_나간다(self):
        self.fj.add(101, "n1")
        broken = tempfile.mkdtemp()
        for m in ("release_watch", "calendar_relay"):
            open(os.path.join(broken, m + ".py"), "w").write("raise RuntimeError('broken module')")
        code = ("import sys; sys.path[:0]=[%r,%r]; import botlib; botlib.TELEGRAM_API=%r; botlib.GEMINI_BASE=%r; "
                "import financialjuice_relay as m; m.HOME_URL=%r; m.API_URL=%r; m.run_loop(3)") % (
            broken, os.path.dirname(os.path.abspath(fj.__file__)), self.f.url, self.f.url + "/g",
            self.f.url + "/home", self.f.url + "/api/")
        out = subprocess.run([sys.executable, "-c", code], env=dict(os.environ, STATE_DIR=self.dir), cwd=self.dir,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=40)
        self.assertEqual((out.returncode, self.heads()), (0, ["번역:n1"]), out.stdout)
        self.assertIn("broken module", out.stdout)


if __name__ == "__main__":
    unittest.main()
