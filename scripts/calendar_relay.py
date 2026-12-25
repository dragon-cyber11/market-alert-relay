# 경제일정 알림 — 파이낸셜주스 GetCalendar
#
# 보내는 시각 (릴레이가 매초 tick() 을 부르고, 슬롯별 하루 한 번은 .state/cal_sent.json 이 지킨다)
#   한국시간   매일 06:25   앞으로 24시간
#   미국동부   매일 06:25   앞으로 24시간 (서머타임 자동)
#   한국시간   월요일 06:00  앞으로 7일
#
# [API 에서 확인한 사실]
#   RealDate 는 UTC. (일본 서비스PPI 23:50 = JST 08:50, FOMC 18:00 = ET 14:00 로 대조)
#   ImpID 는 1=높음 2=중간 3=낮음. 숫자가 거꾸로다. 인베스팅 별 3개 = ImpID 1.
#
# 손으로 돌리기 (.github/workflows/calendar.yml)
#   python3 scripts/calendar_relay.py dry | test | weekly-dry | weekly-test | normal
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import botlib
import financialjuice_relay as fj
import indicators_ko

STATE_PATH = os.path.join(fj.STATE_DIR, "cal_sent.json")
HEADER_DAY = "📈 주요 경제일정 (한국시간)"
HEADER_WEEK = "📈 이번주 주요 경제일정 (한국시간)"
LATE_LIMIT_HOUR = 11      # 이 시각을 넘기면 그 날은 포기
MAX_EVENTS = {"weekly": 120}    # 나머지 슬롯은 40
TG_LIMIT = 3800           # 텔레그램 한 통 한계(4096)보다 여유 있게

# (키, 시간대, (시,분), 요일제한(0=월, None=매일), 커버시간)
SLOTS = [
    ("weekly", "Asia/Seoul", (6, 0), 0, 24 * 7),
    ("kst", "Asia/Seoul", (6, 25), None, 24),
    ("us", "America/New_York", (6, 25), None, 24),
]

KST = ZoneInfo("Asia/Seoul")
WEEKDAY_KO = "월화수목금토일"
FLAG = {
    "US": "🇺🇸", "EU": "🇪🇺", "CN": "🇨🇳", "JP": "🇯🇵", "GB": "🇬🇧",
    "KR": "🇰🇷", "DE": "🇩🇪", "FR": "🇫🇷", "IT": "🇮🇹", "ES": "🇪🇸",
    "CA": "🇨🇦", "AU": "🇦🇺", "NZ": "🇳🇿", "CH": "🇨🇭", "SE": "🇸🇪",
    "NO": "🇳🇴", "NL": "🇳🇱", "SG": "🇸🇬", "HK": "🇭🇰", "IN": "🇮🇳",
    "RU": "🇷🇺", "TR": "🇹🇷",
}


# ---------------------------------------------------------------- 일정 받기

def fetch_calendar():
    try:
        data = fj.call_api("GetCalendar", fj.get_info())
    except Exception as e:
        if getattr(e, "code", None) == 429:
            raise
        data = None
    if not isinstance(data, list):       # 인증값이 만료되면 500 이 온다. 새로 받아 한 번 더
        data = fj.call_api("GetCalendar", fj.get_info(force=True))
    if not isinstance(data, list):
        raise RuntimeError("일정 응답이 배열이 아님: %s" % type(data))
    return data


# 최고중요도(ImpID 1)는 아니지만 선물을 크게 움직여서 5분 전 알림·원출처 감시에는 꼭 넣는 것.
# 연속 실업수당은 빠지면 원출처 알림에 예상/이전치가 안 붙는다. (일간·주간 일정에는 영향 없음)
ALWAYS_INCLUDE = re.compile(
    r"EIA (Crude|Gasoline|Distillate)[^,]*Invent|producer price|\bPPI\b|"
    r"\bGDP\b|gross domestic product|continued jobless claims", re.I)


def pick_events(rows, start_utc, end_utc, include_extra=False):
    out = []
    for e in rows:
        if not isinstance(e, dict) or e.get("Active") is False:
            continue
        if str(e.get("ImpID")) != "1" and not (
                include_extra and ALWAYS_INCLUDE.search(e.get("Title") or "")):
            continue
        t = fj.parse_utc(e.get("RealDate"))
        if t and start_utc <= t <= end_utc:
            out.append((t, e))
    return sorted(out, key=lambda x: (x[0], x[1].get("Title") or ""))


# ---------------------------------------------------------------- 제목 번역

# 번역기를 거친 제목에 영어로 남는 말
_LEFTOVER = [(re.compile(p, re.I), ko) for p, ko in (
    (r"\bMoM\b", "전월 대비"), (r"\bYoY\b", "전년 대비"), (r"\bQoQ\b", "전분기 대비"),
    (r"\bPrelim\.?", "잠정"), (r"\bFlash\b", "속보치"), (r"\bRev\.?\b", "수정"),
    (r"\bNSA\b", "비조정"), (r"\bSA\b", "계절조정"))]
_translated = {}          # 제목 -> 한글. 실패하면 원문을 넣어 다시 시도하지 않는다
_pool = ThreadPoolExecutor(4, thread_name_prefix="일정번역")


def warm_translations(titles):
    """번역기가 필요한 제목만 한꺼번에(동시에 4개씩) 번역해 둔다. 대부분은 필요 없다."""
    todo = [t for t in dict.fromkeys((t or "").strip() for t in titles)
            if t and t not in _translated and not indicators_ko.name(t)]
    for t, ko in zip(todo, _pool.map(botlib.to_korean, todo)):
        _translated[t] = ko or t


def to_korean(title):
    raw = (title or "").strip()
    known = indicators_ko.name(raw)
    if known or not raw:
        return known or ""
    if raw not in _translated:
        warm_translations([raw])
    ko = _translated[raw]
    for pat, rep in _LEFTOVER:
        ko = pat.sub(rep, ko)
    return re.sub(r"\s+", " ", ko).strip()


# ---------------------------------------------------------------- 메시지

def val(x):
    s = str(x or "").strip()
    return "" if s in ("", "-", "N/A") else s


def flag_of(e):
    return FLAG.get((e.get("CountryCode") or "").upper()) or (
        "💼" if (e.get("Company") or {}).get("Name") else "")


def day_line(d):
    return "\n── %d월 %d일 (%s)" % (d.month, d.day, WEEKDAY_KO[d.weekday()])


def squeeze(s):
    return re.sub(r"\s+", " ", s).strip()


def pack(header, blocks):
    """텔레그램 길이 제한에 맞춰 필요하면 여러 통으로 나눈다."""
    msgs, cur = [], header
    for b in blocks:
        if len(cur) + len(b) + 1 > TG_LIMIT:
            msgs.append(cur)
            cur = header + " (이어서)"
        cur += "\n" + b
    return msgs + [cur]


def build_daily(events, more):
    """하루치. 예상치·이전치까지 붙인다."""
    if not events:
        return ["%s\n\n앞으로 24시간 안에 예정된 일정이 없습니다." % HEADER_DAY]
    blocks, day = [], None
    for t, e in events:
        k = t.astimezone(KST)
        if k.date() != day:
            day = k.date()
            blocks.append(day_line(day))
        speaker = val(e.get("Speaker"))
        blocks.append(squeeze("%s %s %s%s" % (
            k.strftime("%H:%M"), flag_of(e), to_korean(e.get("Title")),
            " — " + speaker if speaker else "")))
        bits = [name + v for name, v in (("예상 ", val(e.get("Forecast"))),
                                         ("이전 ", val(e.get("Previous")))) if v]
        if bits:
            blocks.append("      " + " · ".join(bits))
    return pack(HEADER_DAY, blocks + more)


def build_weekly(events, more, start_utc):
    """7일치. 예상치는 빼고, 같은 시각·같은 나라 지표는 한 줄로 묶는다(호주 CPI 계열
    5개가 전부 같은 시각에 나오는 식이다)."""
    a, b = start_utc.astimezone(KST), (start_utc + timedelta(days=7)).astimezone(KST)
    head = "%s\n%d월 %d일(%s) ~ %d월 %d일(%s)" % (
        HEADER_WEEK, a.month, a.day, WEEKDAY_KO[a.weekday()],
        b.month, b.day, WEEKDAY_KO[b.weekday()])
    if not events:
        return ["%s\n\n이번주 예정된 일정이 없습니다." % head]
    groups = {}
    for t, e in events:
        k = t.astimezone(KST)
        groups.setdefault((k.date(), k.strftime("%H:%M"), e.get("CountryCode") or "", flag_of(e)),
                          []).append(to_korean(e.get("Title")))
    blocks, today = [], None
    for (day, hhmm, _cc, flag), titles in groups.items():
        if day != today:
            today = day
            blocks.append(day_line(day))
        text = " / ".join(titles[:3])
        if len(titles) > 3:
            text += " 외 %d건" % (len(titles) - 3)
        blocks.append(squeeze("%s %s %s" % (hhmm, flag, text)))
    return pack(head, blocks + more)


# ---------------------------------------------------------------- 슬롯 판단·발송

def due_slot(now_utc, state):
    """지금 보내야 할 (슬롯, 현지 날짜). 없으면 (None, None)."""
    for slot in SLOTS:
        key, tz, at, dow, _hours = slot
        local = now_utc.astimezone(ZoneInfo(tz))
        today = local.strftime("%Y-%m-%d")
        if (dow in (None, local.weekday()) and (local.hour, local.minute) >= at
                and local.hour < LATE_LIMIT_HOUR and state.get(key) != today):
            return slot, today
    return None, None


def send_slot(token, slot, today, now_utc, dry=False):
    key, _tz, _at, _dow, hours = slot
    events = pick_events(fetch_calendar(), now_utc, now_utc + timedelta(hours=hours))
    limit = MAX_EVENTS.get(key, 40)
    more = ["\n(그 외 %d건 생략)" % (len(events) - limit)] if len(events) > limit else []
    events = events[:limit]
    warm_translations([e.get("Title") for _, e in events])
    msgs = (build_weekly(events, more, now_utc) if key == "weekly" else build_daily(events, more))
    if dry:
        print(("\n" + "-" * 60 + "\n").join(msgs))
        return
    results = [botlib.send_message(token, fj.CHAT_ID, m)[0] for m in msgs]
    # 실패했어도 오늘치는 끝난 것으로 기록한다. 매번 다시 시도하면 중복될 위험이 더 크다.
    if today:
        state = fj.load_json(STATE_PATH)
        state[key] = today
        fj.atomic_write(STATE_PATH, json.dumps(state, ensure_ascii=False, indent=1))
    print("[경제일정] %s 일정 %d건, %d통: %s" % (key, len(events), len(msgs), ",".join(results)))


_next_check = 0.0


def tick(token):
    """릴레이가 매초 부른다. 실제 판정은 10초마다."""
    global _next_check
    if time.time() < _next_check:
        return
    _next_check = time.time() + 10
    now_utc = datetime.now(timezone.utc)
    slot, today = due_slot(now_utc, fj.load_json(STATE_PATH))
    if slot:
        _next_check = time.time() + 60          # 일정을 못 받으면 1분 뒤 다시
        send_slot(token, slot, today, now_utc)


def main():
    mode = (sys.argv[1] if len(sys.argv) > 1 else "normal").lower()
    dry = mode.endswith("dry")
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token and not dry:
        raise SystemExit("TELEGRAM_BOT_TOKEN 이 없음")
    os.makedirs(fj.STATE_DIR, exist_ok=True)
    now_utc = datetime.now(timezone.utc)
    if mode == "normal":
        slot, today = due_slot(now_utc, fj.load_json(STATE_PATH))
        if not slot:
            return print("지금은 보낼 시각이 아님")
    else:
        want = "weekly" if mode.startswith("weekly") else "kst"
        slot, today = next(s for s in SLOTS if s[0] == want), None
    send_slot(token, slot, today, now_utc, dry)


if __name__ == "__main__":
    main()
