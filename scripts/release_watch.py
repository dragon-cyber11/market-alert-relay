# 주요 지표 원 출처 직접 감시 (CPI / 고용 / PCE / FOMC)
#
# [왜 만들었나]
#   파이낸셜주스 헤드라인을 거치면 발표부터 텔레그램까지 약 12초가 걸린다.
#   그런데 이 네 지표는 발표 시각이 초 단위로 정해져 있어서, 원 출처를 직접
#   때리면 1초 안에 잡을 수 있다. 남이 가공해 주기를 기다리는 구조가 아니기
#   때문에 헤드라인 지연이 통째로 빠진다.
#
# [출처와 확인된 사실]
#   CPI  : https://www.bls.gov/news.release/cpi.nr0.htm      (08:30 ET)
#   고용 : https://www.bls.gov/news.release/empsit.nr0.htm   (08:30 ET)
#   PCE  : https://apps.bea.gov/rss/rss.xml                  (08:30 ET)
#   FOMC : https://www.federalreserve.gov/feeds/press_monetary.xml (14:00 ET)
#   실업수당 : https://www.dol.gov/ui/data.pdf                  (목 08:30 ET, PDF)
#   ECB  : https://www.ecb.europa.eu/rss/press.html           (14:15 CET)
#   BOJ  : https://www.boj.or.jp/en/rss/whatsnew.xml          (시각 미정, 결정문 PDF)
#
#   * BLS 는 User-Agent 에 이메일이 있어야 통과한다. 브라우저 UA 도, URL 이
#     들어간 UA 도 403 으로 막힌다(실측). 봇을 식별 가능하게 하라는 정책이라
#     CONTACT_EMAIL 환경변수로 받는다. 없으면 BLS 두 건은 그냥 건너뛴다
#     (저장소에 개인 이메일을 박아두지 않기 위함).
#   * BEA RSS 는 <item name="..."> 형태이고 수치가 구조화돼 있다.
#     <title> 에 대상 월이 들어가서 새 발표 판정에 그대로 쓸 수 있다.
#   * Fed 통화정책 RSS 에서 FOMC 결정문은 제목이 정확히
#     "Federal Reserve issues FOMC statement" 이다. 같은 피드에 의사록·할인율
#     같은 다른 발표도 섞여 있어서 제목으로 걸러야 한다.
#
# [판정 방식]
#   발표 시각 전에 '지금 올라와 있는 내용'의 지문을 떠 두고(baseline),
#   발표 시각 이후 지문이 바뀌면 새 발표로 본다. 지난달 내용을 새 발표로
#   오인하지 않으려면 이 방식이 필요하다.
#
# [속도를 위해 번역하지 않는다]
#   숫자를 고정된 한글 이름표에 끼워 넣기만 한다.
#
# [동시에 확인한다]
#   08:30 ET 처럼 여러 지표가 같은 초에 나오면 지표마다 따로(스레드) 확인한다. 하나가
#   느려도 나머지가 기다리지 않는다.
import csv
import email.utils
import html as html_mod
import io
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

import botlib
import calendar_relay as cal
import financialjuice_relay as fj

STATE_FILE = os.path.join(botlib.STATE_DIR, "release_watch.json")

# 발표 몇 초 전부터 baseline(발표 전 원문 지문)을 떠 둘지.
# [중요] 넉넉히 잡아야 한다. 예전 120초는 너무 좁아서, 발표 순간 뉴스가 몰려
# 한 주기(main 의 뉴스 배치 + 429 대기)가 그 2분 창을 통째로 가로지르면 감시가
# 창 안에서 한 번도 안 돌아 baseline 을 못 잡고 조용히 유실됐다(실제 EIA 에서 발생).
# baseline 은 처음 무장 때 한 번만 받아오고(그 뒤 발표까지 재요청 안 함) 커밋돼
# 재시작에도 살아남으므로, 창을 크게 잡아도 요청은 발표당 1회뿐이다.
ARM_BEFORE_SECONDS = 1800     # 발표 30분 전부터 baseline 확보 시도
ARM_AFTER_SECONDS = 300       # 발표 후 몇 초까지 기다릴지
FAST_POLL_SECONDS = 1         # 발표 직후 이 간격으로 확인
SLOW_POLL_SECONDS = 5         # FAST_WINDOW 이후에는 이 간격으로 늦춤
FAST_WINDOW_SECONDS = 60
PRE_POLL_SECONDS = 20         # 발표 전 baseline 재시도 간격
HTTP_TIMEOUT = 8              # 느린 응답에 붙들리면 감시 자체가 늦어짐

BROWSER_UA = botlib.UA


def bls_ua():
    """BLS 는 이메일이 든 UA 만 통과시킨다. 없으면 None -> 해당 감시 비활성.
    연락처는 일부라도 로그에 남기지 않는다(공개 저장소라 누구나 본다)."""
    email_addr = (os.environ.get("CONTACT_EMAIL") or "").strip()
    if "@" in email_addr:
        return "market-alert-relay/1.0 (%s)" % email_addr
    _once("CONTACT_EMAIL 시크릿이 없어 CPI/고용/PPI 감시 꺼짐")


_noted = set()


def _once(msg):
    if msg not in _noted:
        _noted.add(msg)
        print("[지표감시] " + msg)


def http_get(url, ua, timeout=HTTP_TIMEOUT):
    return botlib.http_request(url, headers={"User-Agent": ua}, timeout=timeout).text


def http_get_bytes(url, ua, timeout=HTTP_TIMEOUT, method="GET"):
    r = botlib.http_request(url, method=method, timeout=timeout, headers={
        "User-Agent": ua, "Cache-Control": "no-cache"})
    return r.data, r.headers


def to_text(body):
    body = re.sub(r"<script.*?</script>|<style.*?</style>", " ", body, flags=re.S | re.I)
    return html_mod.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body))).strip()


# 소수점에서 끊기지 않는 문장 분리. '0.1 percent' 의 마침표를 문장 끝으로
# 보면 헤드라인이 "increased 0." 에서 잘린다(실제로 겪음).
_SENTENCE_END = r"(?<![0-9])\.(?=\s+[A-Z(]|\s*$)"


def first_sentences(text, start_pattern, count=2):
    m = re.search(start_pattern, text, re.I)
    if not m:
        return None
    seg = text[m.start():m.start() + 1200]
    parts = [p.strip() for p in re.split(_SENTENCE_END, seg) if p.strip()]
    if not parts:
        return None
    return ". ".join(parts[:count]) + "."


def _rss_items(body):
    """<item> 과 <item name="..."> 을 모두 잡는다. BEA 는 속성이 붙어 있어서
    태그를 정확히 매칭하면 한 건도 안 잡힌다(실측)."""
    return re.findall(r"<item\b[^>]*>(.*?)</item>", body, re.S)


def _tag(chunk, name):
    m = re.search(r"<%s\b[^>]*>(.*?)</%s>" % (name, name), chunk, re.S)
    if not m:
        return ""
    v = re.sub(r"<!\[CDATA\[|\]\]>", "", m.group(1))
    return html_mod.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", v))).strip()


# ---------------------------------------------------------------- 숫자 다듬기
#
# 원문 문단을 그대로 던지면 영어라 보기 불편하다. 지표는 4개로 고정이고
# 예상/이전치는 캘린더에 이미 있으므로, 원문에서 '실제 숫자'만 뽑아
# 한글 라벨과 조립한다. 숫자는 언어와 무관하니 번역을 거치지 않는다.

_EN_MONTH = {"january": "1월", "february": "2월", "march": "3월", "april": "4월",
             "may": "5월", "june": "6월", "july": "7월", "august": "8월",
             "september": "9월", "october": "10월", "november": "11월", "december": "12월"}

# 오르면 +, 내리면 -. 문장의 동사로 방향을 판단한다.
_DOWN_RE = re.compile(r"declin|decreas|fell|fall|drop|down|lower", re.I)


# 원문이 쓰는 증감 동사. 한 곳에 모은다 — 지표마다 따로 적어 뒀다가 CPI 에만
# 'decreased' 가 빠져, 12/10 에 전월 -0.1% 대신 뒤 문장의 전년 3.7% 를 전월로 보냈다.
_VERB = (r"(increased|decreased|declined|rose|fell|advanced|climbed|dropped|"
         r"edged up|edged down|moved up|moved down|ticked up|ticked down|"
         r"was unchanged|was little changed|changed little)")
_VERB_PCT = _VERB + r"(?:\s+(?:by\s+)?([\d.]+)\s+percent)?"


def _pct(m):
    """_VERB_PCT 매치 -> '+0.3%'. 숫자가 없으면 '무변동' 표현일 때만 0.0%."""
    if not m:
        return None
    if m.group(2):
        return _signed(m.group(1), m.group(2))
    return "0.0%" if re.search(r"unchanged|little", m.group(1), re.I) else None


FRESH_SECONDS = 2 * 86400


def _is_fresh(item):
    """RSS 항목이 최근 이틀 안에 나온 것인지. 새 발표 제목이 바뀌거나 피드에서
    빠지면 그 아래 몇 달 전 항목이 잡힌다(11/25 GDP 를 2025년 4분기 값으로 보냄)."""
    try:
        t = email.utils.parsedate_to_datetime(_tag(item, "pubDate")).timestamp()
    except Exception:
        return False
    return time.time() - t < FRESH_SECONDS


def _signed(direction, num):
    sign = "-" if _DOWN_RE.search(direction or "") else "+"
    return "%s%s%%" % (sign, num)


def _signed_num(direction, num):
    """부호 없는 숫자에 방향(동사) 기준 부호를 붙인다. % 는 안 붙임."""
    sign = "-" if _DOWN_RE.search(direction or "") else "+"
    return "%s%s" % (sign, num)


def _month_ko(text, after=""):
    """'in July' 같은 표현에서 월을 뽑아 '7월' 로. after 로 검색 시작 위치를 좁힘."""
    m = re.search(r"\bin\s+([A-Z][a-z]+)", text[text.find(after):] if after else text)
    return _EN_MONTH.get(m.group(1).lower(), "") if m else ""


def _fomc_range(text):
    """'3-1/2 to 3-3/4 percent' -> '3.50~3.75%'. 분수를 소수로 바꾼다."""
    def frac(s):
        m = re.match(r"(\d+)(?:-(\d+)/(\d+))?", s.strip())
        if not m:
            return None
        v = int(m.group(1))
        if m.group(2):
            v += int(m.group(2)) / int(m.group(3))
        return v
    # 동결: "federal funds rate at 3-3/4 to 4 percent"
    # 변경: "federal funds rate by 1/4 percentage point to 3-3/4 to 4 percent" (9/16 실제)
    m = re.search(r"federal funds rate (?:at|by [\d/]+ percentage points? to)\s+"
                  r"([\d\-/]+)\s+to\s+([\d\-/]+)\s+percent", text, re.I)
    if not m:
        return ""
    lo, hi = frac(m.group(1)), frac(m.group(2))
    if lo is None or hi is None:
        return ""
    return "%.2f~%.2f%%" % (lo, hi)


# ---------------------------------------------------------------- 출처별 수집
#
# 각 수집기는 (지문, detail) 을 돌려준다.
#   지문   : 새 발표 판정용. 발표 전(지난달 값)과 후(이번달 값)가 달라야 함
#   detail : {"month": "7월", "items": [{"kind","label","value"}, ...]}
#     kind 는 캘린더 하위 항목과 짝짓기 위한 종류표.
#       mom  = 헤드라인 전월,  core = 근원 전월,  yoy = 헤드라인 전년
#       nfp  = 비농업 고용,    unemp = 실업률,    plain = 짝지을 것 없음
# 파싱에 실패하면 원문 첫 문장을 plain 항목으로 담아 그대로라도 내보낸다.

def _item(kind, label, value):
    return {"kind": kind, "label": label, "value": value}


def _fp(month, items):
    return "%s|%s" % (month, "".join(i["value"] for i in items))


def fetch_cpi():
    ua = bls_ua()
    if not ua:
        return None
    t = to_text(http_get("https://www.bls.gov/news.release/cpi.nr0.htm", ua))
    items = []
    # 전월은 반드시 첫 문장(...All Urban Consumers (CPI-U) <동사>)에서만 읽는다. 뒤쪽의
    # CPI-U 는 전년 수치라, 못 읽었을 때 거기로 흘러가면 틀린 숫자가 나간다.
    lead = re.search(r"All Urban Consumers\s*\(CPI-U\)\s+", t, re.I)
    mom = re.match(_VERB_PCT, t[lead.end():], re.I) if lead else None
    month = _month_ko(t, "All Urban Consumers")
    if _pct(mom):
        items.append(_item("mom", "전월", _pct(mom)))
    else:
        print("[지표감시] CPI 전월 문장을 못 읽음 — 전월 없이 보냄")
    core = re.search(r"less food and energy " + _VERB_PCT, t, re.I)
    if _pct(core):
        items.append(_item("core", "근원", _pct(core)))
    yoy = re.search(r"all items index " + _VERB + r"\s+([\d.]+)\s+percent[^.]*?12 months", t, re.I) \
        or re.search(r"last 12 months, the all items index " + _VERB + r"\s+([\d.]+)\s+percent", t, re.I)
    if yoy:
        items.append(_item("yoy", "전년", _signed(yoy.group(1), yoy.group(2))))
    if not items:
        s = first_sentences(t, r"The Consumer Price Index for All Urban Consumers")
        if not s:
            return None
        return s, {"month": "", "items": [_item("plain", "", s)]}
    return _fp(month, items), {"month": month, "items": items}


def fetch_empsit():
    ua = bls_ua()
    if not ua:
        return None
    t = to_text(http_get("https://www.bls.gov/news.release/empsit.nr0.htm", ua))
    items = []
    # NFP 는 달마다 표현이 갈린다:
    #   "employment (-23,000) and the unemployment rate ..."             (괄호가 바로 뒤)
    #   "employment rose by 254,000 in September"                        (동사+by, 부호는 동사로)
    #   "employment was essentially unchanged in November (-6,000)"      (괄호가 문장 뒤쪽, 12/4 실제)
    # 같은 문장(소수점 아닌 마침표 전) 안의 첫 부호 달린 괄호 숫자를 쓴다.
    m = re.search(r"nonfarm payroll employment\b", t, re.I)
    nfp_val = ""
    if m:
        seg = re.split(_SENTENCE_END, t[m.end():m.end() + 160])[0]
        paren = re.search(r"\(([+\-][\d,]+)\)", seg)
        if paren:
            nfp_val = paren.group(1)
        else:
            by = re.search(_VERB + r"\s+by\s+([\d,]+)", seg, re.I)
            if by:
                nfp_val = _signed_num(by.group(1), by.group(2))
    month = _month_ko(t, "nonfarm payroll") if nfp_val else ""
    if nfp_val:
        items.append(_item("nfp", "비농업", nfp_val))
    # 실업률: "rate (4.1 percent)" / "rate held at 4.2 percent" / "rate rose to 4.3 percent"
    # 등 사이에 단어가 낀다. 마침표를 넘지 않는 40자 안에서 첫 숫자를 잡는다.
    unemp = re.search(r"unemployment rate[^.]{0,40}?([\d.]+)\s+percent", t, re.I)
    if unemp:
        items.append(_item("unemp", "실업률", "%s%%" % unemp.group(1)))
    if not items:
        p = first_sentences(t, r"Total nonfarm payroll employment", 1)
        if not p:
            return None
        return p, {"month": "", "items": [_item("plain", "", p)]}
    return _fp(month, items), {"month": month, "items": items}


_BEA_RSS = "https://apps.bea.gov/rss/rss.xml"
_bea = {"at": 0.0, "body": ""}
_bea_lock = threading.Lock()


def _bea_items():
    """PCE 와 GDP 는 같은 RSS(94KB)를 본다. 같은 날 나오면 한 번 받아 나눠 쓴다."""
    with _bea_lock:
        now = time.time()
        if now - _bea["at"] > 0.8:
            _bea["body"], _bea["at"] = http_get(_BEA_RSS, BROWSER_UA), now
        return _rss_items(_bea["body"])


_PCE_NUM = _VERB + r"\s+([\d.]+)\s+percent"


def _parse_pce(link):
    page = to_text(http_get(link, BROWSER_UA))
    items = []

    def add(kind, label, m):
        if m:
            items.append(_item(kind, label, _signed(m.group(1), m.group(2))))
    core = r"[Ee]xcluding food and energy,? the PCE price index " + _PCE_NUM
    add("mom", "전월", re.search(r"preceding month, the PCE price index[^.]*?" + _PCE_NUM, page, re.I))
    add("core", "근원", re.search(core, page, re.I))
    yoy = re.search(r"one year ago, the PCE price index[^.]*?" + _PCE_NUM, page, re.I)
    add("yoy", "전년", yoy)
    if yoy:       # 근원 전년은 전년 문장 바로 뒤의 "Excluding food and energy ..."
        add("core_yoy", "근원 전년", re.search(core, page[yoy.end():], re.I))
    return {"items": items, "partial": not items}


def fetch_pce():
    # RSS 설명에는 '지출'만 있고 시장이 보는 '물가지수'는 링크된 본문에 있다.
    for it in _bea_items():
        title = _tag(it, "title")
        if "Personal Income and Outlays" not in title:
            continue
        mm = re.search(r"Personal Income and Outlays,\s*([A-Z][a-z]+)", title)
        month = _EN_MONTH.get(mm.group(1).lower(), "") if mm else ""
        try:
            items = _cached_doc(_tag(it, "link"), _parse_pce)["items"]
        except Exception as e:
            print("[지표감시] PCE 본문 실패:", repr(e)[:120])
            items = []
        if items:
            fp, d = _fp(month, items), {"month": month, "items": items}
        else:
            # 발표 직후엔 본문이 아직 404 일 수 있다(11/25 실제). 1분까지 다시 읽고(partial),
            # 그래도 안 되면 RSS 설명(소득·지출 문장)이라도 보낸다.
            desc = re.split(r"<!--|Full Text", _tag(it, "description"))[0].strip()
            fp, d = title, {"month": month, "partial": True,
                            "items": [_item("plain", "", desc[:500] or title)]}
        return fp, d if _is_fresh(it) else None
    return None


_FOMC_ACTION = [(r"maintain", "동결"), (r"lower", "인하"), (r"raise", "인상")]


def _parse_fomc(link):
    t = to_text(http_get(link, BROWSER_UA))
    rng = _fomc_range(t)
    m = re.search(r"decided to (maintain|lower|raise)", t, re.I)
    action = next((ko for pat, ko in _FOMC_ACTION if m and re.match(pat, m.group(1), re.I)), "")
    value = " · ".join(x for x in (action, "목표범위 %s" % rng if rng else "") if x)
    return {"month": "", "items": [_item("plain", "", value or link)]}


def fetch_fomc():
    body = http_get("https://www.federalreserve.gov/feeds/press_monetary.xml", BROWSER_UA)
    for it in _rss_items(body):
        if _tag(it, "title") != "Federal Reserve issues FOMC statement":
            continue
        link = _tag(it, "link")          # 성명 주소는 회의마다 달라 지문으로 쓴다
        try:
            return link, _cached_doc(link, _parse_fomc)
        except Exception as e:
            print("[지표감시] FOMC 본문 실패:", repr(e)[:120])
            return link, {"month": "", "items": [_item("plain", "", link)]}
    return None


# EIA 주간 석유재고(WPSR). 2026-12-09 개편으로 옛 table1.csv/table1.pdf 가 폐지돼 12/9~23
# 세 번을 놓쳤다. 새 표1(psw01.2.csv)은 'Change from Prior Week' 행에 주간 변화(천 배럴)가
# 바로 들어 있다. 12/18 주간 값이 FJ 실제치와 셋 다 일치(0.828/0.877/1.661M).
#   열: Release_Date, Date, Description, Sourcekey, Frequency, Value, Units, Suppression_Flag
# EIA 정책: 연락처 없는 봇·초당 여러 번 요청은 차단. 그래서 브라우저 UA 대신 저장소 주소를
# 밝히고 3초 간격(fast_poll)으로만 읽는다.
_EIA_URL = "https://ir.eia.gov/wpsr/psw01.2.csv"
_EIA_UA = "market-alert-relay/1.0 (+https://github.com/dragon-cyber11/market-alert-relay)"
_EIA_ROWS = [("WCESTUS1", "crude", "원유"), ("WGTSTUS1", "gasoline", "휘발유"),
             ("WDISTUS1", "distillate", "증류유")]


def _mb(diff):
    """주간 변화(백만 배럴)를 부호 붙여 표기. +는 재고 증가(약세), -는 감소(강세).
    반올림해서 0 이면 부호 없이 0.0M (−0.0M 같은 표기 방지)."""
    r = round(diff, 1)
    if r == 0:
        return "0.0M"
    return "%s%.1fM" % ("+" if r > 0 else "-", abs(r))


def _eia_result(week, diffs):
    """week 는 'M/D/YY'. 지문 형식을 바꾸면 저장된 기준과 달라져 새 발표로 오판한다."""
    items = [_item(kind, ko, _mb(diffs[kind]))
             for _label, kind, ko in _EIA_ROWS if kind in diffs]
    if not items:
        return None
    # 이번주 날짜가 릴리스마다 바뀌므로 지문에 넣으면 새 발표 판정이 확실해진다
    fingerprint = "%s|%s" % (week, "".join(i["value"] for i in items))
    week_label = week.rsplit("/", 1)[0] if "/" in week else week   # 8/7/26 -> 8/7
    return fingerprint, {"month": "%s 주간" % week_label if week_label else "", "items": items}


def fetch_eia():
    keys = {key: kind for key, kind, _ko in _EIA_ROWS}
    diffs, week, released = {}, "", ""
    for row in csv.DictReader(io.StringIO(http_get(_EIA_URL, _EIA_UA))):
        kind = keys.get(row.get("Sourcekey"))
        if kind and row.get("Frequency") == "Change from Prior Week" and row.get("Value"):
            diffs[kind] = float(row["Value"]) / 1000.0
            week, released = row["Date"], row["Release_Date"]
    if not diffs:
        return None
    y, m, d = week.split("-")
    got = _eia_result("%d/%d/%s" % (int(m), int(d), y[2:]), diffs)
    today = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    # 파일에 발표일이 적혀 있다. 오늘 것이 아니면 기준으로만 쓰고 보내지 않는다.
    return got if released == today or not got else (got[0], None)


def fetch_ppi():
    # CPI 와 같은 BLS 인프라. 문장 구조만 다르다("for final demand ...").
    ua = bls_ua()
    if not ua:
        return None
    t = to_text(http_get("https://www.bls.gov/news.release/ppi.nr0.htm", ua))
    items = []
    mom = re.search(r"Producer Price Index for final demand\s+" + _VERB_PCT, t, re.I)
    month = _month_ko(t, "Producer Price Index for final demand")
    if _pct(mom):
        items.append(_item("mom", "전월", _pct(mom)))
    core = re.search(r"final demand less foods,? energy,? and trade services\s+" + _VERB_PCT, t, re.I)
    if _pct(core):
        items.append(_item("core", "근원", _pct(core)))
    yoy = re.search(r"final demand " + _VERB + r"\s+([\d.]+)\s+percent[^.]{0,40}?12[ -]month", t, re.I)
    if yoy:
        items.append(_item("yoy", "전년", _signed(yoy.group(1), yoy.group(2))))
    if not items:
        s = first_sentences(t, r"The Producer Price Index for final demand")
        if not s:
            return None
        return s, {"month": "", "items": [_item("plain", "", s)]}
    return _fp(month, items), {"month": month, "items": items}


# GDP 는 BEA RSS(PCE 와 같은 피드)에서. 단 RSS 엔 지역별 GDP(주/카운티/속령)가
# 잔뜩 섞여 있어, 전국 분기 GDP 발표만 골라야 한다("GDP (Advance/Second/Third
# Estimate), Nth Quarter" 형식 + 'at an annual rate' 문구).
_GDP_EST = [("advance", "속보"), ("second", "잠정"), ("third", "확정")]


def fetch_gdp():
    for it in _bea_items():
        title = _tag(it, "title")
        # 전국 분기 GDP 만. 쉼표가 붙기도 한다: "GDP, (Third Estimate), Industries, ..." (12/23 실제)
        if not re.match(r"GDP,?\s*\([^)]*Estimate\)", title, re.I):
            continue
        desc = _tag(it, "description")
        m = re.search(_VERB + r"\s+at an annual rate of\s+([\d.]+)\s+percent",
                      desc, re.I)
        if not m:
            continue
        q = re.search(r"(\d)(?:st|nd|rd|th)\s+Quarter", title, re.I)
        est = next((ko for k, ko in _GDP_EST if k in title.lower()), "")
        label = " ".join(x for x in ["%s분기" % q.group(1) if q else "", est] if x)
        if not _is_fresh(it):
            return "%s|%s" % (title, m.group(2)), None      # 기준용. 옛 발표는 보내지 않는다
        return "%s|%s" % (title, m.group(2)), {
            "month": label, "items": [_item("gdp", "성장률(연율)", _signed(m.group(1), m.group(2)))]}
    return None


# ---------------------------------------------------------------- PDF 원문 (실업수당 / BOJ)
#
# DOL 실업수당과 BOJ 성명은 PDF 로만 나온다. BOJ 는 글자를 폰트 코드표로 감싸 둬서
# 직접 풀기엔 손이 많이 가므로 순수 파이썬 라이브러리 pypdf 를 쓴다(워크플로에서 설치).
# 없으면 이 두 감시만 꺼지고 나머지는 그대로 돈다.
def pdf_text(raw):
    try:
        import pypdf
    except ImportError:
        _once("pypdf 가 없어 실업수당/BOJ 감시 꺼짐")
        return None
    reader = pypdf.PdfReader(io.BytesIO(raw))
    return re.sub(r"\s+", " ", " ".join(p.extract_text() or "" for p in reader.pages[:2]))


def _bust(url):
    """DOL 은 아카마이 캐시(max-age 약 7분)를 거친다. 발표 직후 옛 파일을 받지 않도록
    쿼리를 붙여 캐시를 비켜 간다."""
    return "%s?_=%d" % (url, int(time.time()))


# 실업수당: 파일이 0.5MB 라 매초 받기엔 무겁다. 헤더(HEAD)의 Last-Modified 만 매번
# 확인하고(발표 시각 12:30:00 GMT 로 정확히 찍힘, 실측), 바뀌었을 때만 본문을 받는다.
# DOL 은 브라우저 UA 와 연락처 없는 봇 UA 를 403 으로 막는다. BLS 처럼 이메일이 든 UA,
# 또는 파이썬 기본 UA 는 통과한다(실측). CONTACT_EMAIL 이 있으면 그걸 쓴다.
_DOL_URL = "https://www.dol.gov/ui/data.pdf"


_claims_cache = {}      # Last-Modified -> (지문, detail)


def _k(n):
    """197,000 -> '197K', 1,716,000 -> '1.716M' (캘린더 표기 198k / 1.72M 와 같은 꼴)"""
    v = int(n.replace(",", ""))
    return "%.3fM" % (v / 1e6) if v >= 1000000 else "%dK" % (v // 1000)


def fetch_claims():
    ua = bls_ua() or "Python-urllib/3"
    _, hdr = http_get_bytes(_bust(_DOL_URL), ua, method="HEAD")
    lm = hdr.get("Last-Modified") or ""
    if lm and lm in _claims_cache:
        return _claims_cache[lm]
    raw, _ = http_get_bytes(_bust(_DOL_URL), ua, timeout=15)
    t = pdf_text(raw)
    if not t:
        return None
    items = []
    init = re.search(r"seasonally adjusted initial claims was ([\d,]+)", t, re.I)
    if init:
        items.append(_item("claims_init", "신규", _k(init.group(1))))
    cont = re.search(r"insured unemployment during the week ending [A-Z][a-z]+ \d+ was ([\d,]+)", t, re.I)
    if cont:
        items.append(_item("claims_cont", "연속", _k(cont.group(1))))
    if not items:
        return None
    wk = re.search(r"week ending ([A-Z][a-z]+) (\d+)", t)
    week = ""
    if wk and wk.group(1).lower() in _EN_MONTH:
        week = "%s/%s 주간" % (_EN_MONTH[wk.group(1).lower()][:-1], wk.group(2))
    got = ("%s|%s" % (week, "".join(i["value"] for i in items)), {"month": week, "items": items})
    if lm:
        _claims_cache.clear()
        _claims_cache[lm] = got
    return got


# 중앙은행은 RSS 에 새 결정문 링크가 뜨는 것으로 감지하고, 본문은 링크당 한 번만 받는다.
# RSS 에는 최근 15건 정도만 있어서 지난 회의 결정문이 이미 밀려나 있을 수 있다.
# 그럴 땐 "없음" 자체를 기준으로 삼는다(NO_DOC). 그래야 새 결정문이 뜨는 순간 바뀐 것으로 잡힌다.
NO_DOC = "<none>"
_doc_cache = {}         # 결정문·본문 링크 -> detail


def _cached_doc(link, parse):
    """본문은 링크당 한 번만 받는다. 발표 직후 몇 초는 문서가 덜 올라와 실패하는데,
    그런 결과를 기억하면 다음 시도도 똑같이 실패하므로 제대로 읽은 것만 기억한다."""
    d = _doc_cache.get(link)
    if d is None:
        d = parse(link)
        if not _incomplete(d):
            _doc_cache[link] = d
    return d


def _incomplete(detail):
    return bool(detail.get("partial")) or _link_only(detail)


def _link_only(detail):
    items = (detail or {}).get("items") or []
    return bool(items) and all(i.get("kind") == "plain" and
                               str(i.get("value", "")).startswith("http") for i in items)


# 새 발표를 봤지만 본문을 못 읽었을 때, 이 시간까지는 보내지 않고 다시 읽는다.
INCOMPLETE_GRACE_SECONDS = 60


_ECB_ACTION = {"raise": "인상", "increase": "인상", "lower": "인하", "reduce": "인하",
               "cut": "인하", "keep": "동결", "leave": "동결", "maintain": "동결"}


def _parse_ecb(link):
    t = to_text(http_get(link, BROWSER_UA))
    head = ""
    m = re.search(r"decided to (raise|increase|lower|reduce|cut|keep|leave|maintain) "
                  r"the three key ECB interest rates(?: by (\d+)\s+basis points)?", t, re.I)   # 숫자 뒤가 nbsp 인 경우 있음(실측)
    if m:
        act = _ECB_ACTION[m.group(1).lower()]
        head = "%sbp %s" % (m.group(2), act) if m.group(2) else act
    items = []
    rates = re.search(r"deposit facility, the main refinancing operations and the marginal "
                      r"lending facility[^.]*?(-?[\d.]+)%,\s*(-?[\d.]+)%", t, re.I)
    if rates:
        items.append(dict(_item("deposit", "예금금리", rates.group(1) + "%"), num=float(rates.group(1))))
        items.append(dict(_item("refi", "기준금리(MRO)", rates.group(2) + "%"), num=float(rates.group(2))))
    if not items:
        items = [_item("plain", "", head or link)]
        head = ""
    return {"month": head, "items": items}


def fetch_ecb():
    body = http_get("https://www.ecb.europa.eu/rss/press.html", BROWSER_UA)
    for it in _rss_items(body):
        link = _tag(it, "link")
        if _tag(it, "title") == "Monetary policy decisions" or re.search(r"/ecb\.mp\d{6}", link):
            return link, _cached_doc(link, _parse_ecb)
    return NO_DOC, None


def _parse_boj(link):
    raw, _ = http_get_bytes(link, BROWSER_UA, timeout=15)
    t = pdf_text(raw) or ""
    # "by a unanimous vote" 또는 "(an 8-1 majority vote)" (10/30 실제)
    vote = re.search(r"(?:by|\()\s*(?:an? )?(unanimous|\d+-\d+ majority) vote", t, re.I)
    head = ""
    if vote:
        head = "만장일치" if vote.group(1).lower() == "unanimous" \
            else "%s 다수결" % vote.group(1).split()[0]
    rate = re.search(r"call rate to remain at around ([\d.]+)\s*percent", t, re.I)
    if rate:
        # 인상/인하/동결은 캘린더 이전치와 비교해 build_message 에서 붙인다(auto_action)
        items = [dict(_item("rate", "정책금리", rate.group(1) + "%"),
                      num=float(rate.group(1)), auto_action=True)]
    else:
        items = [_item("plain", "", link)]
    return {"month": head, "items": items}


def fetch_boj():
    body = http_get("https://www.boj.or.jp/en/rss/whatsnew.xml", BROWSER_UA)
    for it in _rss_items(body):
        link = _tag(it, "link").replace("http://", "https://", 1)
        # 결정문은 제목이 회의마다 달라서(동결/변경) 주소 형식으로 고른다: .../mpr_2026/k260918a.pdf
        # 12/18 엔 참고자료(k261218b)만 남고 결정문(…a)은 목록에서 사라졌다. 같은 날짜의
        # 어느 문서든 보이면 결정문 주소(…a)로 바꿔 읽는다. 아직 없으면 404 -> 다시 시도.
        if re.search(r"/mopo/mpmdeci/mpr_\d{4}/k\d{6}[a-z]\.pdf$", link):
            link = re.sub(r"[a-z]\.pdf$", "a.pdf", link)
            return link, _cached_doc(link, _parse_boj)
    return NO_DOC, None


# 캘린더 하위 항목 제목 -> 종류표. 추출 항목의 kind 와 짝지어 예상/이전치를 붙인다.
def calendar_kind(title):
    t = (title or "").lower()
    # 실업수당 / 중앙은행 금리. 아래 일반 규칙보다 먼저 걸러야 mom 으로 새지 않는다.
    if "claim" in t:
        if "continu" in t:
            return "claims_cont"
        return "claims_avg" if ("average" in t or "4-week" in t) else "claims_init"
    if "deposit" in t:
        return "deposit"
    if "refinanc" in t:
        return "refi"
    if "rate decision" in t or "interest rate" in t or "policy rate" in t:
        return "rate"
    # PCE 와 같은 시각에 뜨는 다른 항목들. 따로 떼지 않으면 'mom' 으로 분류돼서
    # PCE 전월 옆에 분기 PCE(연율)나 소득/소비 예상치가 붙는다(10/29 실제 발생).
    if "deflator" in t:
        return "deflator"
    if "advance" in t and "price" in t and "gdp" not in t:
        return "quarterly"          # US (Core) PCE Prices Advance: 분기 연율
    if "income" in t:
        return "income"
    if "consumption" in t or "spending" in t:
        return "spending"
    # EIA 석유재고 (원유/휘발유/증류유). core/yoy 판정보다 먼저 걸러야 오분류가 없다.
    if "cushing" in t:
        return "cushing"
    if "gasoline" in t:
        return "gasoline"
    if "distillate" in t:
        return "distillate"
    if "crude" in t and ("invent" in t or "stock" in t):
        return "crude"
    # GDP 성장률(가격지수 GDP Price Index 는 제외 -> mom/yoy 로 흐르게)
    if ("gdp" in t or "gross domestic" in t) and "price" not in t:
        return "gdp"
    if "unemployment" in t:
        return "unemp"
    if "payroll" in t or "nonfarm" in t or "non-farm" in t:
        return "nfp"
    core = ("core" in t or "ex food" in t or "excluding" in t or "less food" in t)
    yoy = any(k in t for k in ("yoy", "y/y", "year over year", "year-over-year",
                               "annual", "12-month", "12 month"))
    if core:
        return "core_yoy" if yoy else "core"
    return "yoy" if yoy else "mom"


WATCHERS = [
    {"key": "cpi",    "label": "🇺🇸 미국 CPI",
     "cc": "US", "pattern": r"\bCPI\b|consumer price", "fetch": fetch_cpi},
    {"key": "empsit", "label": "🇺🇸 미국 고용",
     "cc": "US", "pattern": r"non.?farm|payroll|employment situation|unemployment",
     # ADP 민간고용(수요일)도 'nonfarm' 에 걸려 BLS 페이지를 헛되이 두드리게 된다
     "exclude": r"\bADP\b", "fetch": fetch_empsit},
    {"key": "pce",    "label": "🇺🇸 미국 PCE 물가",
     "cc": "US", "pattern": r"\bPCE\b|personal (income|consumption|spending)", "fetch": fetch_pce},
    {"key": "fomc",   "label": "🇺🇸 FOMC 금리결정",
     "cc": "US", "pattern": r"FOMC (rate|statement|interest)|fed(eral)? funds rate decision",
     "fetch": fetch_fomc},
    {"key": "eia",    "label": "🛢️ EIA 석유재고",
     "cc": "US", "pattern": r"EIA (Crude|Gasoline|Distillate)[^,]*Invent",
     "fetch": fetch_eia, "dated": True, "fast_poll": 3},
    {"key": "ppi",    "label": "🇺🇸 미국 PPI",
     "cc": "US", "pattern": r"\bPPI\b|producer price", "fetch": fetch_ppi},
    {"key": "gdp",    "label": "🇺🇸 미국 GDP",
     "cc": "US", "pattern": r"\bGDP\b|gross domestic", "fetch": fetch_gdp},
    {"key": "claims", "label": "🇺🇸 미국 실업수당 청구",
     "cc": "US", "pattern": r"jobless claims", "exclude": r"average|4-week",
     "fetch": fetch_claims},
    {"key": "ecb",    "label": "🇪🇺 ECB 금리결정",
     "cc": "EU", "pattern": r"\bECB\b.*(rate|deposit|refinanc)|deposit facility|refinancing rate",
     "exclude": r"speaks|press conference|accounts|minutes", "fetch": fetch_ecb},
    # BOJ 는 발표 시각이 정해져 있지 않다(캘린더 시각은 자리표시, 실제는 11:30~13:00 JST
    # 무렵 회의가 끝나는 대로). 그래서 2시간 전부터 기준을 잡고, 캘린더 시각 전이라도
    # 바뀌면 바로 보내며(early), 캘린더 시각 후 3시간까지 3초 간격으로 지켜본다.
    {"key": "boj",    "label": "🇯🇵 BOJ 금리결정",
     "cc": "JP", "pattern": r"\bBoJ\b.*(rate|policy)",
     "exclude": r"speaks|press conference|minutes|summary|outlook|statement",
     "fetch": fetch_boj, "arm_before": 7200, "arm_after": 3 * 3600,
     "early": True, "slow_poll": 3},
]

_pool = ThreadPoolExecutor(8, thread_name_prefix="지표")
_lock = threading.Lock()     # 상태 파일은 여러 감시가 함께 쓴다
_running = set()             # 확인 중인 감시. 끝나기 전에 또 시작하지 않는다
_last_poll = {}              # key -> 마지막 확인 시각
_first_seen = {}             # (key, 지문) -> 새 발표를 처음 본 시각
_plan = (None, [])           # (일정 목록, [(감시, 발표시각, [일정, ...]), ...])


def load_state():
    return botlib.load_json(STATE_FILE)


def save_slot(key, slot):
    with _lock:
        state = load_state()
        state[key] = slot
        botlib.atomic_write(STATE_FILE, json.dumps(state, ensure_ascii=False))


def plan(cal_events):
    """일정을 감시별·발표 시각별로 묶는다. 같은 지표의 하위 항목(CPI 전월/근원/전년)은
    같은 시각에 여러 건 온다. 일정 목록이 새로 바뀔 때만 다시 계산한다."""
    global _plan
    if _plan[0] is not cal_events:
        bls_ua()                 # 연락처 시크릿이 없으면 발표 때가 아니라 지금 로그로 알린다
        rows = []
        for w in WATCHERS:
            groups = {}
            for t, e in cal_events:
                title = e.get("Title") or ""
                if ((e.get("CountryCode") or "") == w["cc"] and re.search(w["pattern"], title, re.I)
                        and not (w.get("exclude") and re.search(w["exclude"], title, re.I))):
                    groups.setdefault(round(t.timestamp()), []).append(e)
            rows += [(w, t, groups[t]) for t in sorted(groups)]
        _plan = (cal_events, rows)
    return _plan[1]


def _due(w, t_release, now):
    """이 감시를 지금 확인할 차례인지."""
    slot = load_state().get(w["key"]) or {}
    event_id = "%.0f" % t_release
    if slot.get("done_for") == event_id:
        return False                                   # 이미 보냈다
    since = now - t_release
    if since < 0:
        has_base = slot.get("baseline_for") == event_id
        # 기준을 잡았으면 발표 시각까지 쉰다. 발표 직전에 원문을 두드리면 정작 필요한
        # 순간에 막힐 수 있다. 시각이 정해지지 않은 감시(early, BOJ)만 계속 본다.
        if has_base and not w.get("early"):
            return False
        gap = w.get("slow_poll", SLOW_POLL_SECONDS) if has_base else PRE_POLL_SECONDS
    elif since <= FAST_WINDOW_SECONDS:
        gap = w.get("fast_poll", FAST_POLL_SECONDS)
    else:
        gap = w.get("slow_poll", SLOW_POLL_SECONDS)
    # 매초 정각에 불리므로 간격이 0.999초로 재어질 수 있다. 조금 여유를 둔다
    return now - _last_poll.get(w["key"], 0) >= gap - 0.2


def busy():
    """발표 직전·직후라 아직 못 보낸 지표가 있는지. 릴레이가 이때는 재시작을 미룬다."""
    now, state = time.time(), load_state()
    return any(not w.get("early") and -15 <= now - t <= 75
               and (state.get(w["key"]) or {}).get("done_for") != "%.0f" % t
               for w, t, _ in _plan[1])


def _num(s):
    m = re.search(r"-?\d+(?:\.\d+)?", str(s or "").replace(",", ""))
    return float(m.group(0)) if m else None


def _thousands(s):
    """캘린더 실업수당 표기 통일: '200' -> '200K', '1700' -> '1.700M', '198k' -> '198K'"""
    if s and s.isdigit():
        n = int(s)
        return "%.3fM" % (n / 1000) if n >= 1000 else "%dK" % n
    return s[:-1] + "K" if s and s.endswith("k") else s


def build_message(label, detail, events):
    """한글 라벨 + 실제 숫자 + 항목별 예상/이전(캘린더) 조립. 번역 없음.

    events 는 같은 시각의 캘린더 하위 항목들. 추출한 각 숫자(kind)를 제목으로
    분류한 캘린더 항목과 짝지어, 그 항목의 예상/이전치를 옆에 붙인다.
    짝이 없으면 숫자만 보여준다."""
    by_kind = {}
    for e in events or []:
        by_kind.setdefault(calendar_kind(e.get("Title")), e)

    items = detail.get("items", [])
    # 캘린더가 'ECB Rate Decision' 처럼 금리 하나만 주는데 결정문엔 금리가 둘(예금/MRO)
    # 이면, 그 예상치(없으면 이전치)에 값이 가장 가까운 쪽에만 붙인다.
    rate_e, rate_target = by_kind.get("rate"), None
    cands = [it for it in items if it.get("num") is not None and it["kind"] not in by_kind]
    if rate_e is not None and cands:
        ref = _num(rate_e.get("Forecast")) if _num(rate_e.get("Forecast")) is not None \
            else _num(rate_e.get("Previous"))
        rate_target = cands[0] if ref is None else min(cands, key=lambda it: abs(it["num"] - ref))

    month = detail.get("month") or ""
    out = ["🚨 %s%s" % (label, " (%s)" % month if month else "")]
    for it in items:
        line = ("%s %s" % (it["label"], it["value"])).strip()
        # kind 를 정확히 맞는 캘린더 항목하고만 짝짓는다. core(전월)에 core_yoy(전년)를
        # 붙이면 월간 값 옆에 연간 예상치가 붙어 오히려 오해를 준다.
        e = by_kind.get(it["kind"]) or (rate_e if it is rate_target else None)
        if e is not None:
            fc = cal.val(e.get("Forecast"))
            pv = cal.val(e.get("Previous"))
            # 실업수당은 캘린더가 천 단위 숫자만 준다("200") -> 우리 표기("197K")에 맞춤
            if it["kind"].startswith("claims_"):
                fc, pv = _thousands(fc), _thousands(pv)
            # BOJ 결정문은 인상/인하를 글로 안 쓰고 새 금리만 적는다 -> 이전치와 비교
            prev = _num(pv)
            if it.get("auto_action") and prev is not None:
                d = round(it["num"] - prev, 4)
                line += " %s" % ("인상" if d > 0 else "인하" if d < 0 else "동결")
            if fc or pv:
                line += " (예상 %s·이전 %s)" % (fc or "-", pv or "-")
        out.append(line)
    out.append("#속보")
    return "\n".join(out)


def tick(token, cal_events, now=None, send=None):
    """매초 불린다. 확인할 차례인 감시마다 따로 원문을 확인한다.

    now 를 주면(테스트) 그 시각으로 보고 이 자리에서 차례로 확인한다."""
    clock = time.time() if now is None else now
    started = set()
    for w, t_release, events in plan(cal_events):
        key = w["key"]
        if key in started or not (t_release - w.get("arm_before", ARM_BEFORE_SECONDS) <= clock
                                  <= t_release + w.get("arm_after", ARM_AFTER_SECONDS)):
            continue
        started.add(key)               # 같은 지표의 발표가 겹치면 이른 것부터
        if key in _running or not _due(w, t_release, clock):
            continue
        _running.add(key)
        _last_poll[key] = clock
        job = (w, t_release, events, token, send or _send, now)
        if now is None:
            _pool.submit(_check, *job)
        else:
            _check(*job)


def _check(w, t_release, events, token, send, now=None):
    key = w["key"]
    try:
        _check_once(w, t_release, events, token, send, now)
    except Exception as e:
        print("[지표감시] %s 확인 실패: %s" % (key, repr(e)[:120]))
        if getattr(e, "code", None) == 403:
            _last_poll[key] += 5       # 거절한 곳을 1초마다 두드리지 않는다
    finally:
        _running.discard(key)


def _check_once(w, t_release, events, token, send, now):
    key, event_id = w["key"], "%.0f" % t_release
    got = w["fetch"]()
    if not got:
        return
    fingerprint, detail = got
    clock = time.time() if now is None else now
    slot = load_state().get(key) or {}

    if slot.get("baseline_for") != event_id:
        # 발표 전이면 지금 올라와 있는 내용을 기준으로 잡는다. 지난달 것을 새 발표로
        # 착각하지 않기 위함이다.
        if clock < t_release:
            save_slot(key, {"baseline": fingerprint, "baseline_for": event_id})
            print("[지표감시] %s 기준 확보 (발표 %.0f초 전)" % (key, t_release - clock))
            return
        # 기준 없이 발표 시각을 넘겼으면(봇이 그 사이 죽어 있었음) 새 것인지 알 수 없다.
        # 잘못 보내느니 침묵한다. dated 는 원문에 발표일이 적혀 있어 기준이 없어도 된다.
        if not w.get("dated"):
            return
    if fingerprint == slot.get("baseline") or detail is None:
        return
    first = _first_seen.setdefault((key, fingerprint), clock)
    if _incomplete(detail) and clock - first < INCOMPLETE_GRACE_SECONDS:
        return
    ok, permanent = send(token, build_message(w["label"], detail, events))
    if ok or permanent:
        save_slot(key, dict(slot, done_for=event_id))
        print("[지표감시] %s 발송 (발표 %+.1f초)" % (
            key, (time.time() if now is None else now) - t_release))


def _send(token, msg):
    return fj.send_telegram(token, fj.CHAT_ID, msg, urgent=True)
