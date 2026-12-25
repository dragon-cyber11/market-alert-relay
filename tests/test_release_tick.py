"""원출처 감시의 '언제 보내고 언제 안 보내는가'. 시계를 돌려 가며 확인한다."""
import datetime
import os
import tempfile
import threading
import time
import unittest

import fakes  # noqa: F401  (scripts 경로 등록)
import release_watch as r

T0 = 1_800_000_000.0      # 발표 시각


def event(title, cc="US", at=T0, **kw):
    return (datetime.datetime.fromtimestamp(at, datetime.timezone.utc),
            dict({"Title": title, "CountryCode": cc}, **kw))


class Base(unittest.TestCase):
    def setUp(self):
        r.STATE_FILE = os.path.join(tempfile.mkdtemp(), "s.json")
        for d in (r._last_poll, r._first_seen, r._doc_cache):
            d.clear()
        r._running.clear()
        r._plan = (None, [])
        self.sent, self.calls, self.now = [], [], 0
        self.reply = (True, False)
        self.real = {w["key"]: w["fetch"] for w in r.WATCHERS}

    def tearDown(self):
        for w in r.WATCHERS:
            w["fetch"] = self.real[w["key"]]

    def watch(self, key, fn):
        def fetch():
            self.calls.append(self.now)
            return fn()
        next(w for w in r.WATCHERS if w["key"] == key)["fetch"] = fetch

    def run_clock(self, events, start, stop, step=1):
        for s in range(start, stop, step):
            self.now = s
            r.tick("T", events, now=T0 + s, send=lambda tok, m: (self.sent.append((self.now, m)), self.reply)[1])

    def one(self, v):
        return {"month": "11월", "items": [r._item("mom", "전월", v)]}


class Tick(Base):
    def test_발표_뒤_바뀐_순간_한_번만(self):
        self.watch("cpi", lambda: ("old", self.one("+0.1%")) if self.now < 3 else ("new", self.one("+0.4%")))
        ev = [event("US CPI MoM", Forecast="0.3%", Previous="0.1%"), event("US CPI YoY")]
        self.run_clock(ev, -1900, 200)
        self.assertEqual(self.sent, [(3, "🚨 🇺🇸 미국 CPI (11월)\n전월 +0.4% (예상 0.3%·이전 0.1%)\n#속보")])
        # 30분 전에 기준을 한 번 잡고 발표까지 쉬다가 매초 확인, 보낸 뒤엔 멈춘다
        self.assertEqual(self.calls, [-1800, 0, 1, 2, 3])

    def test_기준이_없으면_침묵하고_재시작_뒤에도_두_번_보내지_않는다(self):
        self.watch("cpi", lambda: ("new", self.one("+0.4%")))
        ev = [event("US CPI MoM")]
        self.run_clock(ev, 5, 40)                    # 발표가 지난 뒤에야 켜진 봇
        self.assertEqual(self.sent, [])
        self.watch("cpi", lambda: ("old" if self.now < 0 else "new", self.one("+0.4%")))
        r._last_poll.clear(); r._first_seen.clear()
        self.run_clock(ev, -60, 1)
        r._last_poll.clear(); r._first_seen.clear()  # 재시작
        self.run_clock(ev, 1, 60)
        self.assertEqual(len(self.sent), 1)

    def test_기준_확보가_실패하면_다시_시도한다(self):
        def fetch():
            if self.now < -1700:
                raise OSError("down")
            return ("old" if self.now < 2 else "new", self.one("+0.4%"))
        self.watch("cpi", fetch)
        self.run_clock([event("US CPI MoM")], -1800, 10)
        self.assertEqual([s for s, _ in self.sent], [2])

    def test_원문에_발표일이_있으면_기준_없이도_보낸다(self):
        self.watch("eia", lambda: ("w", {"month": "", "items": [r._item("crude", "원유", "+0.8M")]}))
        self.run_clock([event("EIA Crude Oil Inventories")], 30, 60)
        self.assertEqual(len(self.sent), 1)

    def test_옛_파일은_보내지_않는다(self):
        self.watch("eia", lambda: ("w2" if self.now >= 0 else "w1", None))
        self.run_clock([event("EIA Crude Oil Inventories")], -30, 60)
        self.assertEqual(self.sent, [])

    def test_본문이_덜_올라왔으면_1분까지_기다린다(self):
        half = {"month": "", "partial": True, "items": [r._item("plain", "", "소득 문장")]}
        self.watch("pce", lambda: ("old", self.one("0.2%")) if self.now < 1 else
                   ("title", half) if self.now < 20 else ("new", self.one("+0.3%")))
        self.run_clock([event("US Core PCE Price Index MoM")], -30, 90)
        self.assertEqual(self.sent, [(20, "🚨 🇺🇸 미국 PCE 물가 (11월)\n전월 +0.3%\n#속보")])

    def test_끝내_본문이_없으면_있는_것이라도(self):
        link = {"month": "", "items": [r._item("plain", "", "https://x/y")]}
        self.watch("fomc", lambda: ("a", link) if self.now < 1 else ("b", link))
        self.run_clock([event("FOMC Rate Statement")], -30, 120)
        self.assertEqual([s for s, _ in self.sent], [65])    # 60초 뒤로는 5초 간격이라 65

    def test_예정시각보다_일찍_나와도_보낸다_BOJ(self):
        self.watch("boj", lambda: ("k1" if self.now < -3000 else "k2", self.one("1.5%")))
        self.run_clock([event("BoJ Rate Decision", cc="JP")], -7300, 60)
        self.assertEqual(len(self.sent), 1)
        self.assertLess(self.sent[0][0], -2990)

    def test_전송이_일시_실패하면_다시_영구_실패면_포기(self):
        self.watch("cpi", lambda: ("old" if self.now < 0 else "new", self.one("+0.4%")))
        self.reply = (False, False)
        self.run_clock([event("US CPI MoM")], -30, 3)
        self.assertEqual(len(self.sent), 3)
        self.reply = (False, True)
        self.run_clock([event("US CPI MoM")], 3, 30)
        self.assertEqual(len(self.sent), 4)

    def test_403이면_매초_두드리지_않는다(self):
        import urllib.error
        def fetch():
            if self.now >= 0:
                raise urllib.error.HTTPError("u", 403, "", {}, None)
            return "old", self.one("+0.1%")
        self.watch("cpi", fetch)
        self.run_clock([event("US CPI MoM")], -10, 60)
        self.assertLessEqual(len([c for c in self.calls if c >= 0]), 10)

    def test_같은_지표가_하루_두_번이면_각각(self):
        self.watch("eia", lambda: ("w%d" % (self.now >= 0) + str(self.now >= 7200), self.one("1")))
        self.run_clock([event("EIA Crude Oil Inventories"), event("EIA Gasoline Inventories", at=T0 + 7200)], -30, 7300)
        self.assertEqual([s for s, _ in self.sent], [0, 7200])


class Parallel(Base):
    def test_하나가_느려도_나머지는_바로_나간다(self):
        self.watch("cpi", lambda: (time.sleep(1.5), ("new", self.one("c")))[1])
        self.watch("empsit", lambda: ("new", self.one("e")))
        now = time.time()
        ev = [event("US CPI MoM", at=now), event("US Nonfarm Payrolls", at=now)]
        r.save_slot("cpi", {"baseline": "old", "baseline_for": "%.0f" % round(now)})
        r.save_slot("empsit", {"baseline": "old", "baseline_for": "%.0f" % round(now)})
        got, lock = [], threading.Lock()
        def send(tok, m):
            with lock:
                got.append((m.split("\n")[0], time.time() - now))
            return True, False
        while time.time() < now + 2.6:
            r.tick("T", ev, send=send)
            time.sleep(0.2)
        self.assertEqual([m for m, _ in got], ["🚨 🇺🇸 미국 고용 (11월)", "🚨 🇺🇸 미국 CPI (11월)"])
        self.assertLess(got[0][1], 0.7)
        self.assertLess(got[1][1], 2.6)
        st = r.load_state()
        self.assertEqual({k: v["done_for"] for k, v in st.items()}, dict.fromkeys(("cpi", "empsit"), "%.0f" % round(now)))


class Feeds(unittest.TestCase):
    def test_PCE와_GDP가_같은_RSS를_한_번만_받는다(self):
        f = fakes.Fake()
        date = "Fri, 25 Dec 2026 13:30:00 GMT"
        r._BEA_RSS = f.url + "/rss"
        r._bea.update(at=0.0, body="")
        r._doc_cache.clear()
        r._is_fresh = lambda it: True
        rss = ("<item name='a'><title>GDP (Advance Estimate), 3rd Quarter 2026</title><pubDate>%s</pubDate><description>Real GDP "
               "increased at an annual rate of 4.3 percent</description></item><item><title>Personal Income and Outlays, November 2026"
               "</title><link>%s/pce</link><pubDate>%s</pubDate><description>x</description></item>" % (date, f.url, date))
        page = ("From the preceding month, the PCE price index for November increased 0.3 percent. Excluding food and energy, "
                "the PCE price index increased 0.2 percent. From the same month one year ago, the PCE price index for November increased "
                "3.8 percent. Excluding food and energy, the PCE price index increased 3.4 percent from one year ago.")
        f.routes["/rss"] = lambda h, p, b: (time.sleep(0.1), (200, {}, rss.encode()))[1]
        f.routes["/pce"] = lambda h, p, b: (200, {}, page.encode())
        out = {}
        ts = [threading.Thread(target=lambda k=k, fn=fn: out.update({k: fn()})) for k, fn in (("p", r.fetch_pce), ("g", r.fetch_gdp))]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual({i["kind"]: i["value"] for i in out["p"][1]["items"]},
                         {"mom": "+0.3%", "core": "+0.2%", "yoy": "+3.8%", "core_yoy": "+3.4%"})
        self.assertEqual(out["g"][1]["items"][0]["value"], "+4.3%")
        self.assertEqual((f.count("/rss"), f.count("/pce")), (1, 1))
        r.fetch_pce()
        self.assertEqual(f.count("/pce"), 1)      # 본문은 링크당 한 번


if __name__ == "__main__":
    unittest.main()
