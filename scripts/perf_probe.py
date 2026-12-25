"""일회성 실측(발송 없음). 새 연결 vs 연결 재사용, 응답 크기. 비밀값은 출력하지 않는다."""
import concurrent.futures as cf, gzip, http.client, os, socket, ssl, subprocess, sys, time, urllib.parse
sys.path.insert(0, "scripts")
import financialjuice_relay as fj, release_watch as rw
CTX = ssl.create_default_context()


def timed(url, headers, n=3):
    u = urllib.parse.urlsplit(url); path = u.path + ("?" + u.query if u.query else "")
    out = []
    t0 = time.time(); s = socket.create_connection((u.hostname, 443), 15); t1 = time.time()
    s = CTX.wrap_socket(s, server_hostname=u.hostname); t2 = time.time()
    c = http.client.HTTPSConnection(u.hostname, timeout=15); c.sock = s
    res = ""
    for i in range(n):
        a = time.time()
        try:
            c.request("GET", path, headers=dict(headers, **{"Accept-Encoding": "gzip"}))
            r = c.getresponse(); b = time.time(); raw = r.read(); e = time.time()
        except Exception as x:
            out.append("재사용실패 %s" % type(x).__name__); break
        size = len(raw); enc = r.getheader("Content-Encoding") or "-"
        full = len(gzip.decompress(raw)) if enc == "gzip" else size
        out.append("%dms(첫바이트 %d)" % ((e - a) * 1000, (b - a) * 1000))
        res = "HTTP %d 전송 %.0fKB(원본 %.0fKB,%s) conn=%s etag=%s" % (r.status, size / 1024, full / 1024, enc,
              r.getheader("Connection") or "-", bool(r.getheader("ETag") or r.getheader("Last-Modified")))
        if r.will_close:
            out.append("서버가 닫음"); break
    return "TCP %dms TLS %dms | %s | %s" % ((t1 - t0) * 1000, (t2 - t1) * 1000, " / ".join(out), res)


UA = {"User-Agent": fj.UA}
FJH = dict(UA, Referer="https://www.financialjuice.com/")
WS = dict(UA, Referer="https://wallstreetcn.com/live/global", Origin="https://wallstreetcn.com")
tok = os.environ["TELEGRAM_BOT_TOKEN"]
t = time.time(); info = fj.get_info(force=True); print("FJ 홈페이지(info) %.2fs" % (time.time() - t))
q = urllib.parse.quote('"%s"' % info, safe="")
fjurl = ("https://live.financialjuice.com/FJService.asmx/Startup?info=%s&TimeOffset=0&tabID=0&oldID=0&TickerID=0"
         "&FeedCompanyID=0&strSearch=%s&extraNID=0" % (q, urllib.parse.quote('""', safe="")))
W = "https://api-one-wscn.awtmt.com/apiv1/content/lives?channel=global&accept=live&limit=%d"
now = int(time.time())
Y = "https://query1.finance.yahoo.com/v8/finance/chart/JPY=X?interval=1m&"
jobs = [("FJ 뉴스", fjurl, FJH, 4), ("FJ 일정", "https://live.financialjuice.com/FJService.asmx/GetCalendar?info=%s&TimeOffset=0" % q, FJH, 1),
        ("WSCN 20건", W % 20, WS, 4), ("WSCN 5건", W % 5, WS, 4), ("WSCN 3건", W % 3, WS, 4),
        ("Telegram getMe", "https://api.telegram.org/bot%s/getMe" % tok, UA, 4),
        ("Gemini(키 없이 연결만)", "https://generativelanguage.googleapis.com/v1beta/models", UA, 3),
        ("Yahoo 하루치", Y + "range=1d", UA, 3), ("Yahoo 40분", Y + "period1=%d&period2=%d" % (now - 2400, now), UA, 3),
        ("BLS CPI", "https://www.bls.gov/news.release/cpi.nr0.htm", {"User-Agent": rw.bls_ua() or "x"}, 3),
        ("BEA RSS", "https://apps.bea.gov/rss/rss.xml", UA, 3),
        ("Fed RSS", "https://www.federalreserve.gov/feeds/press_monetary.xml", UA, 3),
        ("DOL PDF", "https://www.dol.gov/ui/data.pdf", UA, 2),
        ("ECB RSS", "https://www.ecb.europa.eu/rss/press.html", UA, 2),
        ("BOJ RSS", "https://www.boj.or.jp/en/rss/whatsnew.xml", UA, 2)]
for name, url, h, n in jobs:
    try: print("%-24s %s" % (name, timed(url, h, n)))
    except Exception as e: print("%-24s 오류 %s" % (name, type(e).__name__))
print("-- 원출처 함수(현재 코드) 소요")
for f in (rw.fetch_cpi, rw.fetch_ppi, rw.fetch_pce, rw.fetch_gdp, rw.fetch_claims, rw.fetch_fomc, rw.fetch_eia, rw.fetch_ecb, rw.fetch_boj):
    ts = []
    for _ in range(2):
        a = time.time()
        try: r = f(); ok = "ok" if r else "None"
        except Exception as e: ok = type(e).__name__
        ts.append("%.2fs" % (time.time() - a)); time.sleep(0.5)
    print("%-14s %s %s" % (f.__name__, " ".join(ts), ok))
sh = lambda c: subprocess.run(c, shell=True, capture_output=True, text=True)
for c in ("git fetch origin main -q", "git fetch origin main -q", "python3 -c 'import sys;sys.path.insert(0,\"scripts\");import financialjuice_relay,calendar_prealert,release_watch'"):
    a = time.time(); sh(c); print("%-40s %.2fs" % (c[:40], time.time() - a))
