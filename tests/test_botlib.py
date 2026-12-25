import gzip
import json
import os
import socket
import tempfile
import threading
import time
import unittest
import urllib.error

from fakes import Fake, Telegram, botlib, gemini

botlib.log = lambda m: None


class Http(unittest.TestCase):
    def setUp(self):
        self.f = Fake()
        self.f.routes["/a"] = lambda h, p, b: (200, {}, b"hi")

    def test_연결을_재사용한다(self):
        for _ in range(5):
            self.assertEqual(botlib.http_request(self.f.url + "/a").text, "hi")
        self.assertEqual(self.f.connections, 1)

    def test_여러_스레드가_연결을_나눠_쓴다(self):
        for _ in range(3):                       # 번역처럼 부를 때마다 새 스레드가 뜨는 경우
            t = threading.Thread(target=botlib.http_request, args=(self.f.url + "/a",))
            t.start(); t.join()
        self.assertEqual(self.f.connections, 1)

    def test_동시에_불러도_응답이_섞이지_않는다(self):
        self.f.routes["/n/"] = lambda h, p, b: (time.sleep(0.02), (200, {}, p.encode()))[1]
        out = {}
        def go(i):
            for j in range(5):
                out[i, j] = botlib.http_request("%s/n/%d-%d" % (self.f.url, i, j)).text
        ts = [threading.Thread(target=go, args=(i,)) for i in range(8)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(out, {(i, j): "/n/%d-%d" % (i, j) for i in range(8) for j in range(5)})
        self.assertLessEqual(self.f.connections, 8)

    def test_미리_연결(self):
        botlib.preconnect(self.f.url); botlib.preconnect(self.f.url)
        self.assertEqual(botlib.http_request(self.f.url + "/a").text, "hi")
        self.assertEqual(self.f.connections, 1)
        botlib.preconnect("http://127.0.0.1:9")    # 실패해도 조용히 넘어간다

    def test_HEAD는_본문_없이_헤더만(self):
        self.f.routes["/h"] = lambda h, p, b: (200, {"Last-Modified": "x"}, b"12345")
        r = botlib.http_request(self.f.url + "/h", method="HEAD")
        self.assertEqual((r.data, r.headers.get("Last-Modified")), (b"", "x"))
        self.assertEqual(botlib.http_request(self.f.url + "/a").text, "hi")
        self.assertEqual(self.f.connections, 1)

    def test_서버가_닫은_연결은_새로_연다(self):
        self.f.routes["/bye"] = lambda h, p, b: (setattr(h, "close_connection", True), (200, {}, b"x"))[1]
        botlib.http_request(self.f.url + "/bye")       # Connection: close 를 말하지 않고 닫는 서버
        time.sleep(0.05)
        self.assertEqual(botlib.http_request(self.f.url + "/a", data=b"p").text, "hi")
        self.assertEqual([h[1] for h in self.f.hits], ["/bye", "/a"])

    def test_gzip과_오류코드(self):
        self.f.routes["/z"] = lambda h, p, b: (200, {"Content-Encoding": "gzip"}, gzip.compress("가".encode()))
        self.f.routes["/e"] = lambda h, p, b: (503, {}, b"down")
        self.assertEqual(botlib.http_request(self.f.url + "/z").text, "가")
        with self.assertRaises(urllib.error.HTTPError) as c:
            botlib.http_request(self.f.url + "/e")
        self.assertEqual((c.exception.code, c.exception.read()), (503, b"down"))

    def test_주소이동(self):
        self.f.routes["/r"] = lambda h, p, b: (302, {"Location": "/a"}, b"")
        self.assertEqual(botlib.http_request(self.f.url + "/r").text, "hi")

    def test_연결_실패는_NotSent(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        with self.assertRaises(botlib.NotSent):
            botlib.http_request("http://127.0.0.1:%d/" % port)

    def test_답이_늦으면_기다리지_않고_한_번_더_묻는다(self):
        n = []
        self.f.routes["/stuck"] = lambda h, p, b: (                 # 첫 요청만 멎고, 다음은 0.4초 만에 답한다
            n.append(1), time.sleep(3 if len(n) == 1 else 0.4), (200, {}, b"ok"))[2]
        t = time.time()
        self.assertEqual(botlib.http_request(self.f.url + "/stuck", timeout=5, stall=0.2).text, "ok")
        self.assertLess(time.time() - t, 1.5)
        self.assertEqual(len(n), 2)
        with self.assertRaises(TimeoutError):                       # stall 이 없으면 정한 시간까지 기다리고 끝
            botlib.http_request(self.f.url + "/stuck", timeout=0.2)
        self.assertEqual(len(n), 3)

    def test_끊긴_조회는_새_연결로_다시(self):
        n = []
        self.f.routes["/flaky"] = lambda h, p, b: n.append(1) or (None if len(n) == 1 else (200, {}, b"ok"))
        botlib.http_request(self.f.url + "/a")
        self.assertEqual(botlib.http_request(self.f.url + "/flaky").text, "ok")


class Send(unittest.TestCase):
    def setUp(self):
        self.f = Fake(); self.t = Telegram(self.f)

    def send(self, text="본문\n인용", quote=3, **kw):
        return botlib.send_message("T", "@c", text, quote, **kw)[0]

    def test_정상(self):
        self.assertEqual(self.send(), "ok")
        self.assertIn('"offset": 3', self.t.got[0]["entities"])
        self.assertEqual(self.t.got[0]["disable_web_page_preview"], "true")

    def test_응답이_없으면_다시_보내지_않는다(self):
        self.t.script = ["drop"]
        self.assertEqual(self.send(), "unknown")
        self.assertEqual(len(self.t.got), 1)

    def test_재사용한_연결이_끊겨도_다시_보내지_않는다(self):
        self.send(); self.t.script = ["drop"]
        self.assertEqual(self.send(), "unknown")
        self.assertEqual(len(self.t.got), 2)

    def test_속도제한이면_쉬었다_보낸다(self):
        self.t.script = [(429, "Too Many Requests", {"retry_after": 0.5})]
        t = time.time()
        self.assertEqual(self.send(), "ok")
        self.assertGreater(time.time() - t, 1.0)
        self.assertEqual(len(self.t.got), 1)

    def test_서식이_거부되면_서식_없이(self):
        self.t.script = [(400, "can't parse entities")]
        self.assertEqual(self.send(), "ok")
        self.assertNotIn("entities", self.t.got[0])

    def test_글_문제와_설정_문제를_구분(self):
        self.t.script = [(400, "bad"), (400, "message is too long")]
        self.assertEqual(self.send(), "message")
        self.t.script = [(400, "Bad Request: chat not found")]
        self.assertEqual(self.send(), "config")
        self.t.script = [(403, "bot was kicked")]
        self.assertEqual(self.send(), "config")

    def test_서버_오류는_확실히_미전송(self):
        self.t.script = [500, 502]
        self.assertEqual(self.send(tries=2), "not_sent")
        self.assertEqual(self.t.got, [])

    def test_연결이_안_되면_미전송(self):
        botlib.TELEGRAM_API = "http://127.0.0.1:9"
        self.assertEqual(self.send(tries=1), "not_sent")


class Limit(unittest.TestCase):
    def test_몰림은_간격대로_한도는_60초_창으로(self):
        L = botlib.Limiter(per_min=5, gap=0.02, reserve=2)
        t = time.time()
        for _ in range(3): L.wait()
        self.assertLess(time.time() - t, 0.2)
        done = []
        threading.Thread(target=lambda: (L.wait(), done.append("news")), daemon=True).start()
        time.sleep(0.1)
        self.assertEqual(done, [])               # 뉴스는 두 자리를 남기고 기다린다
        t = time.time(); L.wait(urgent=True); L.wait(urgent=True)       # 급한 글은 바로
        self.assertLess(time.time() - t, 0.2)
        for i in range(len(L.sent)): L.sent[i] -= 59.8    # 60초가 거의 지났다고 치면 풀린다
        time.sleep(0.45)
        L.wait()

    def test_급한_글은_줄_선_뉴스보다_먼저(self):
        L, order = botlib.Limiter(gap=0.4), []
        def news():
            for i in range(4):
                L.wait(); order.append("뉴스%d" % i)
        t = threading.Thread(target=news); t.start()
        time.sleep(0.5)                          # 뉴스1 까지 나간 직후
        t0 = time.time(); L.wait(urgent=True); order.append("속보")
        self.assertLess(time.time() - t0, 0.35)
        t.join()
        self.assertEqual(order, ["뉴스0", "뉴스1", "속보", "뉴스2", "뉴스3"])
        self.assertEqual(L.waiting, 0)

    def test_분당_한도를_절대_넘지_않는다(self):
        """가상 시계로 100건을 몰아넣고, 어떤 60초 구간에도 18건을 넘지 않는지."""
        L, now, stamps = botlib.Limiter(reserve=2), [1000.0], []
        real = botlib.time
        class T:
            time = staticmethod(lambda: now[0])
            sleep = staticmethod(lambda s: now.__setitem__(0, now[0] + s + 1e-6))
        botlib.time = T
        try:
            for i in range(100):
                L.wait(urgent=i % 10 == 0)
                stamps.append(now[0])
        finally:
            botlib.time = real
        for i, a in enumerate(stamps):
            self.assertLessEqual(sum(1 for b in stamps[i:] if b < a + 60), 18)
        self.assertLess(stamps[15] - stamps[0], 20)       # 처음 16건은 20초 안에


class Translate(unittest.TestCase):
    def setUp(self):
        self.f = Fake()
        botlib.MODEL_FILE = os.path.join(tempfile.mkdtemp(), "m.json")

    def test_모델_목록은_한_번만_받는다(self):
        gemini(self.f, models=("models/gemini-3.8-flash", "models/gemini-3.5-flash-lite", "models/gemini-3.9-flash-lite-preview", "models/gemini-2.5-flash-lite"))
        self.assertEqual(botlib.to_korean("a"), "번역:a")
        botlib._gem["model"] = None               # 새 프로세스가 뜬 것과 같다
        botlib.to_korean("b")
        self.assertEqual(self.f.count("/g/models?"), 1)
        self.assertIn("gemini-3.5-flash-lite:generateContent", self.f.hits[-1][1])

    def test_느리면_구글이_이긴다(self):
        gemini(self.f, delay=1.0); botlib.GEMINI_PATIENCE = 0.1
        t = time.time()
        self.assertEqual(botlib.to_korean("a"), "구글:a")
        self.assertLess(time.time() - t, 0.6)
        self.assertEqual(botlib._gem["off_until"], 0)     # 한 번 느렸다고 쉬지 않는다
        ts = [threading.Thread(target=botlib.to_korean, args=(x,)) for x in "xyz"]
        time.sleep(0.1); [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(botlib._gem["slow"], 2)          # 동시에 느린 세 건은 한 번으로 친다
        time.sleep(0.1); botlib.to_korean("c")
        self.assertGreater(botlib._gem["off_until"], time.time() + 60)   # 연달아 세 번이면 쉰다
        botlib.GEMINI_PATIENCE = 2.5

    def test_한도초과면_알려준_만큼_쉰다(self):
        gemini(self.f, lambda t: (429, {"error": {"status": "RESOURCE_EXHAUSTED", "details": [{"retryDelay": "37s"}]}}))
        self.assertEqual(botlib.to_korean("a"), "구글:a")
        self.assertAlmostEqual(botlib._gem["off_until"] - time.time(), 38, delta=1)
        n = len(self.f.hits); botlib.to_korean("b")
        self.assertEqual([h[1][:4] for h in self.f.hits[n:]], ["/web"])

    def test_문장_하나_거절은_쉬지_않는다(self):
        gemini(self.f, lambda t: (400, {"error": {"status": "INVALID_ARGUMENT"}}))
        self.assertEqual(botlib.to_korean("a"), "구글:a")
        self.assertEqual(botlib._gem["off_until"], 0)

    def test_모델이_내려가면_다시_고른다(self):
        gemini(self.f, lambda t: (404, {}))
        botlib.to_korean("a")
        self.assertIsNone(botlib._gem["model"])
        self.assertFalse(os.path.exists(botlib.MODEL_FILE))

    def test_한자가_섞이면_다시_시키고_따옴표를_벗긴다(self):
        gemini(self.f, lambda t: '"고쳐 쓴 번역"' if "Rewrite" in t else "중국産 번역")
        self.assertEqual(botlib.to_korean("a", "Chinese"), "고쳐 쓴 번역")

    def test_자주_틀리는_이름은_글에_나올_때만_알려_준다(self):
        gemini(self.f)
        asked = lambda: json.loads(self.f.hits[-1][2])["contents"][0]["parts"][0]["text"]
        names = [("央行", "인민은행")]
        botlib.to_korean("央行降息", "Chinese", names)
        self.assertIn("- Translate 央行 as 인민은행.\n- Output only", asked())
        botlib.to_korean("股市上涨", "Chinese", names)
        self.assertNotIn("- Translate 央行", asked())

    def test_전부_실패하면_None(self):
        gemini(self.f, lambda t: (500, {})); self.f.routes["/web"] = lambda h, p, b: (429, {}, b"")
        self.assertIsNone(botlib.to_korean("a"))


if __name__ == "__main__":
    unittest.main()
