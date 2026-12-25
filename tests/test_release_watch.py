"""원문 표현 회귀 테스트. 실제로 나온 문장들 — 새 표현을 만나면 여기에 추가한다.
실행: python3 tests/test_release_watch.py"""
import email.utils, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import release_watch as r

r.bls_ua = lambda: "test"


def page(text):
    """어느 주소를 받든 이 내용이 온 것으로 친다."""
    r.http_get = lambda url, ua=None, timeout=8: text
    r._bea["at"] = 0           # BEA RSS 를 잠깐 기억해 둔 것도 지운다


vals = lambda d: {i["kind"]: i["value"] for i in d["items"]}
bad = 0


def eq(name, got, want):
    global bad
    ok = got == want
    bad += not ok
    print("OK " if ok else "BAD", name, got if ok else "%r != %r" % (got, want))


CPI = ("The Consumer Price Index for All Urban Consumers (CPI-U) %s on a seasonally adjusted basis in "
       "November, the U.S. Bureau of Labor Statistics reported today. Over the last 12 months, the all items "
       "index increased 3.7 percent before seasonal adjustment. The index for all items less food and energy "
       "%s in November. The all items index rose 3.7 percent for the 12 months ending November. "
       "The Consumer Price Index for All Urban Consumers (CPI-U) increased 3.7 percent over the last 12 months.")
for lead, core, w in (("decreased 0.1 percent", "rose 0.2 percent", ("-0.1%", "+0.2%")),   # 12/10 실제
                      ("rose 0.4 percent", "decreased 0.1 percent", ("+0.4%", "-0.1%")),
                      ("was unchanged", "was unchanged", ("0.0%", "0.0%"))):
    page(CPI % (lead, core))
    d = r.fetch_cpi()[1]
    eq("CPI " + lead, (d["month"], vals(d)), ("11월", {"mom": w[0], "core": w[1], "yoy": "+3.7%"}))
page(CPI % ("did something new", "rose 0.2 percent"))
eq("CPI 모르는 표현이면 전월 생략", "mom" in vals(r.fetch_cpi()[1]), False)

for lead, w in (("employment was essentially unchanged in November (-6,000)", "-6,000"),   # 12/4 실제
                ("employment rose by 254,000 in September", "+254,000"),
                ("employment decreased by 92,000 in May", "-92,000"),
                ("employment (-23,000) and the unemployment rate (4.0 percent) changed little in August", "-23,000")):
    page("Total nonfarm payroll %s, and the unemployment rate changed little at 4.0 percent." % lead)
    eq("고용 " + w, vals(r.fetch_empsit()[1]), {"nfp": w, "unemp": "4.0%"})

page("The Producer Price Index for final demand decreased 0.1 percent in November. Prices for final demand less "
     "foods, energy, and trade services advanced 0.4 percent. The index for final demand rose 5.7 percent for the 12 months ended in November.")
eq("PPI", vals(r.fetch_ppi()[1]), {"mom": "-0.1%", "core": "+0.4%", "yoy": "+5.7%"})

rss = lambda title, days, pct: ("<item><title>%s</title><pubDate>%s</pubDate><description>Real gross domestic product (GDP) "
    "increased at an annual rate of %s percent in the quarter</description></item>" % (title, email.utils.formatdate(time.time() - days * 86400), pct))
old = rss("GDP (Advance Estimate), 4th Quarter and Year 2025", 300, "1.4")
page(rss("GDP, (Third Estimate), Industries, Corporate Profits, 3rd Quarter 2026", 0, "4.3") + old)
d = r.fetch_gdp()[1]
eq("GDP 쉼표 제목", (d["month"], vals(d)), ("3분기 확정", {"gdp": "+4.3%"}))
page(old)
eq("GDP 옛 발표는 안 보냄", r.fetch_gdp()[1], None)

eia = ("Release_Date,Date,Description,Sourcekey,Frequency,Value,Units,Suppression_Flag\n" + "".join(
    "%s,2026-12-18,x,%s,%s,%s,thousand barrels,\n" % (time.strftime("%Y-%m-%d", time.gmtime(time.time() - 5 * 3600)), k, f, v)
    for k, v in (("WCESTUS1", 827.0), ("WGTSTUS1", 877.0), ("WDISTUS1", 1661.0))
    for f, v in (("Weekly", 1.0), ("Change from Prior Week", v))))
page(eia)
eq("EIA", vals(r.fetch_eia()[1]), {"crude": "+0.8M", "gasoline": "+0.9M", "distillate": "+1.7M"})
page(eia.replace(eia.split("\n")[1][:10], "2026-01-02"))
eq("EIA 옛 파일은 안 보냄", r.fetch_eia()[1], None)

for text, w in (("federal funds rate at 3-3/4 to 4 percent", "3.75~4.00%"),
                ("federal funds rate by 1/4 percentage point to 4 to 4-1/4 percent", "4.00~4.25%")):
    eq("FOMC", r._fomc_range(text), w)
print("실패 %d건" % bad)
sys.exit(bool(bad))
