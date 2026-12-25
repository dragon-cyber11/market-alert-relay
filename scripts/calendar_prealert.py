# 지표 발표 5분 전 알림 + 릴레이가 함께 쓰는 '앞으로 6시간 일정'
#
# 깃허브 예약(cron)은 몇 시간씩 밀려서 "5분 전"에는 못 쓴다. 상시 떠 있는 릴레이가 매초
# tick() 을 부른다. 원출처 감시(release_watch)도 events() 로 같은 일정을 본다.
#
# 보낸 알림은 cal_prealert.json 에 남긴다(릴레이는 10분마다 새로 뜬다). 발표 시각이
# 지났으면 보내지 않는다 — 발표 후에 "5분 후 발표"가 가는 게 놓치는 것보다 나쁘다.
import json
import os
import time
from datetime import datetime, timedelta, timezone

import botlib
import calendar_relay as cal
import financialjuice_relay as fj

LEAD_SECONDS = 300                 # 발표 몇 초 전에 알릴지
LOOKAHEAD_SECONDS = 6 * 3600
KEEP_PAST_SECONDS = 4 * 3600
REFRESH_SECONDS = 1800             # 일정을 다시 받는 주기
REFRESH_SOON_SECONDS = 600         # 15분 안에 발표가 있으면 예상치가 바뀔 수 있어 더 자주
RETRY_SECONDS = 300                # 실패했을 때 다시 시도하기까지

STATE_FILE = os.path.join(botlib.STATE_DIR, "cal_prealert.json")
CACHE_FILE = os.path.join(botlib.STATE_DIR, "fj_cal_cache.json")   # 커밋 안 함. 재시작 때 이어 쓴다

_events = []                       # [(발표시각 UTC, 이벤트), ...]
_fetched_at = None                 # None 이면 아직 캐시 파일도 안 읽음
_next_try = 0.0


def events():
    return _events


def _use(rows):
    global _events
    _events = sorted(((t, e) for t, e in ((fj.parse_utc(e.get("RealDate")), e) for e in rows) if t),
                     key=lambda x: (x[0], x[1].get("Title") or ""))


def refresh(now):
    """일정을 새로 받는다. 실패하면 이전 것을 계속 쓰고 5분 뒤 다시 시도."""
    global _fetched_at, _next_try
    if _fetched_at is None:                      # 앞 프로세스가 받아 둔 것부터
        saved = botlib.load_json(CACHE_FILE)
        _fetched_at = saved.get("at") or 0
        _use(saved.get("events") or [])
    soon = any(0 < t.timestamp() - now <= 900 for t, _ in _events)
    # 일정이 0건이어도 '받은 시각'으로만 판단한다. 예전엔 비어 있으면 매초 다시 받아서
    # 주말·연휴에 분당 요청 한도를 다 써 버렸다(429 의 주원인이었다).
    if now - _fetched_at < (REFRESH_SOON_SECONDS if soon else REFRESH_SECONDS) or now < _next_try:
        return
    try:
        t = datetime.fromtimestamp(now, timezone.utc)
        rows = [e for _, e in cal.pick_events(
            cal.fetch_calendar(), t - timedelta(seconds=KEEP_PAST_SECONDS),
            t + timedelta(seconds=LOOKAHEAD_SECONDS), include_extra=True)]
    except Exception as e:
        _next_try = now + RETRY_SECONDS
        print("[일정] 갱신 실패, 5분 뒤 재시도:", repr(e)[:150])
        return
    _fetched_at = now
    # 방금 지난 발표도 남겨 둔다. 원출처 감시가 발표 뒤 몇 분(BOJ 는 3시간)까지 보기 때문이다.
    # 예전엔 발표 직후 재시작하면 일정이 사라져 그 발표를 더 지켜보지 않았다.
    seen = {event_key(e) for e in rows}
    rows += [e for t, e in _events
             if 0 <= now - t.timestamp() < KEEP_PAST_SECONDS and event_key(e) not in seen]
    _use(rows)
    botlib.atomic_write(CACHE_FILE, json.dumps({"at": now, "events": rows}, ensure_ascii=False))


def event_key(e):
    """중복 판정용 키. ID 가 없으면 시각+제목+국가."""
    return (e.get("ID") or "").strip() or "%s|%s|%s" % (
        (e.get("RealDate") or "")[:16], (e.get("Title") or "")[:60], e.get("CountryCode") or "")


def event_block(e):
    block = "%s %s" % (cal.flag_of(e), cal.to_korean(e.get("Title")))
    fc, pv = cal.val(e.get("Forecast")), cal.val(e.get("Previous"))
    if fc or pv:
        block += "\n   예상 %s / 이전 %s" % (fc or "-", pv or "-")
    if cal.val(e.get("Speaker")):
        block += "\n   %s" % cal.val(e.get("Speaker"))
    return block


def build_messages(t_utc, group):
    """같은 시각 지표는 한 통으로 묶는다(중국처럼 4건이 한꺼번에 나오는 일이 흔하다)."""
    cal.warm_translations([e.get("Title") for e in group])
    return cal.pack("⏰ %d분 후 지표 발표 (%s)" % (LEAD_SECONDS // 60, t_utc.astimezone(cal.KST).strftime("%H:%M")),
                    ["\n" + event_block(e) for e in group])


def tick(token, now=None):
    """릴레이가 매초 부른다. 보낸 통 수를 돌려준다."""
    now = time.time() if now is None else now
    refresh(now)
    due = {}
    for t, e in _events:
        if t.timestamp() - LEAD_SECONDS <= now < t.timestamp():
            due.setdefault(t, []).append(e)
    if not due:
        return 0
    state, sent = botlib.load_json(STATE_FILE), 0
    for t in sorted(due):
        group = sorted((e for e in due[t] if event_key(e) not in state),
                       key=lambda e: (e.get("CountryCode") or "", e.get("Title") or ""))
        if not group:
            continue
        for msg in build_messages(t, group):
            ok, permanent = fj.send_telegram(token, fj.CHAT_ID, msg)
            sent += ok
            if not ok and not permanent:
                return sent          # 기록하지 않았으니 다음 초에 창 안이면 다시 시도한다
        state.update((event_key(e), now) for e in group)
        botlib.atomic_write(STATE_FILE, json.dumps(
            {k: v for k, v in state.items() if now - v < 24 * 3600}))
        print("[5분 전 알림] %s 지표 %d건" % (t.astimezone(cal.KST).strftime("%H:%M"), len(group)))
    return sent
