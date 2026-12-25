# 파이낸셜주스 -> 텔레그램 릴레이
#
# RSS 대신 사이트가 쓰는 뉴스 API 를 직접 부른다. RSS 에는 제목·시간뿐이지만 API 에는
# 사이트가 헤드라인을 빨갛게 칠하는 기준(Level 의 'active-critical')이 들어 있다.
#
# 한 프로세스에서 세 가지 일을 따로(스레드) 돌린다. 예전엔 한 줄로 돌아서, 몰려온
# 뉴스 13건을 보내는 1분 동안 원출처 감시가 멈춰 PCE 가 71초 늦게 나갔다(2026-12-23).
#   뉴스    새 글 확인·전송 (메인 스레드)
#   원출처  release_watch — 발표 순간 정부·중앙은행 원문을 1초마다 확인
#   일정    calendar_prealert(5분 전 알림) + calendar_relay(아침·주간 일정)
#
#   python3 scripts/financialjuice_relay.py 600   # 600초 동안 돌기 (워크플로)
#   python3 scripts/financialjuice_relay.py       # 뉴스만 한 번 확인
import json
import os
import re
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

# 직접 실행하면 이 파일의 모듈 이름은 __main__ 이다. 그대로 두면 다른 모듈이
# import financialjuice_relay 할 때 한 벌이 더 올라가 상태가 둘로 갈라진다.
sys.modules.setdefault("financialjuice_relay", sys.modules[__name__])

import botlib
import indicators_ko

HOME_URL = "https://www.financialjuice.com/home"
API_URL = "https://live.financialjuice.com/FJService.asmx/"
CHAT_ID = "@haesunking"

STATE_DIR = os.environ.get("STATE_DIR", ".state")
LAST_ID_FILE = os.path.join(STATE_DIR, "fj_last_newsid.txt")
HEARTBEAT_FILE = os.path.join(STATE_DIR, "fj_heartbeat.txt")
SENT_TITLES_FILE = os.path.join(STATE_DIR, "fj_sent_titles.json")
INFO_CACHE_FILE = os.path.join(STATE_DIR, "fj_info_cache.txt")  # 이름에 cache 가 들면 저장하지 않는다
FAIL_FILE = os.path.join(STATE_DIR, "fj_fail.json")

SENT_TITLES_TTL_SECONDS = 24 * 3600   # 같은 제목은 24시간 안에는 다시 안 보냄
SENT_TITLES_MAX = 500
INFO_TTL_SECONDS = 900                # info(API 인증값)는 15분마다 새로 받는다

# API 는 한 번에 20건만 준다. 봇이 잠깐 끊겼다 돌아오면 마지막으로 보낸 글에 닿을 때까지
# 과거 페이지를 되짚는다(최대 10페이지). 단 오래 멈췄다 돌아왔을 때 묵은 속보가 쏟아져
# 새 속보를 막지 않도록, MAX_AGE_SECONDS 보다 오래된 글은 보내지 않는다.
MAX_BACKFILL_PAGES = 10
MAX_AGE_SECONDS = 3600
MAX_PER_CYCLE = 18                    # 한 번에 보내는 최대 건수. 나머지는 다음 주기에 이어서
MAX_TITLE_CHARS = 1200                # 원문+번역이 텔레그램 4096자 제한을 넘지 않게
FAIL_ALERT_AFTER_SECONDS = 300        # 이만큼 계속 못 가져오면 채널에 한 번 알린다
GAP_ALERT_SECONDS = 1800              # 이만큼 멎었다가 다시 시작하면 채널에 알린다
HEARTBEAT_SECONDS = 60

# 새 글 확인 간격. 파이낸셜주스는 GitHub 러너 IP 에 분당 약 30회만 허용한다(처음 ~34회
# 통과 뒤 2초에 1회, 2026-11 실측). 뉴스에 24회를 쓰고 나머지는 일정·info 요청 몫이다.
NEWS_POLL_SECONDS = 2.5
RATE_LIMIT_PAUSE_SECONDS = 2.0        # 429 가 나면 이만큼 더 쉰다
RESTART_GRACE_SECONDS = 120           # 발표 순간이면 재시작을 이만큼까지 미룬다

botlib.LIMIT.reserve = 2              # 분당 전송 한도 중 지표 속보 몫으로 비워 둘 자리
_translators = ThreadPoolExecutor(4, thread_name_prefix="번역")


# ---------------------------------------------------------------- 파이낸셜주스 API

_info_lock = threading.Lock()


def get_info(force=False):
    """API 인증값. 홈페이지 HTML 의  var info = '...'  에 있다."""
    with _info_lock:
        if not force:
            try:
                with open(INFO_CACHE_FILE) as f:
                    ts, cached = f.read().split("\n", 1)
                if time.time() - float(ts) < INFO_TTL_SECONDS and cached.strip():
                    return cached.strip()
            except Exception:
                pass
        html = botlib.http_request(HOME_URL, timeout=20).text
        m = re.search(r"var\s+info\s*=\s*'([^']+)'", html)
        if not m:
            raise RuntimeError("홈페이지에서 info 값을 찾지 못함")
        try:
            with open(INFO_CACHE_FILE, "w") as f:
                f.write("%f\n%s" % (time.time(), m.group(1)))
        except OSError:
            pass
        return m.group(1)


def call_api(method, info, **params):
    """사이트 내부 API. 문자열 값은 따옴표째 넣어야 하고, 응답은 <string> 에 싸여 온다."""
    params = dict(info=info, TimeOffset=0, **params)     # TimeOffset 0 = UTC 로 받기
    url = API_URL + method + "?" + "&".join(
        "%s=%s" % (k, urllib.parse.quote('"%s"' % v if isinstance(v, str) else str(v), safe=""))
        for k, v in params.items())
    body = botlib.http_request(url, timeout=20, headers={
        "Referer": "https://www.financialjuice.com/"}).text
    m = re.search(r"<string[^>]*>(.*)</string>", body, re.DOTALL)
    return json.loads((m.group(1) if m else body)
                      .replace("&lt;", "<").replace("&gt;", ">")
                      .replace("&quot;", '"').replace("&amp;", "&"))


def fetch_news(info, old_id=0):
    """최신 글 20건. old_id 를 주면 그보다 과거 20건."""
    return call_api("Startup", info, tabID=0, oldID=int(old_id), TickerID=0,
                    FeedCompanyID=0, strSearch="", extraNID=0).get("News") or []


def news_id_of(n):
    try:
        return int(n.get("NewsID") or 0)
    except Exception:
        return 0


# '2026-07-26T03:50:07.153' / '…:19.36' / '…:19' 전부 처리. 소수점 이하는 버린다
# (파이썬 3.11 미만 fromisoformat 은 소수점 자릿수가 3·6 이 아니면 오류).
_DT_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})")


def parse_utc(s):
    """API 의 UTC 시각 문자열 -> datetime. 실패하면 None."""
    m = _DT_RE.match((s or "").strip())
    try:
        return datetime(*(int(x) for x in m.groups()), tzinfo=timezone.utc) if m else None
    except ValueError:
        return None


def epoch_of(n):
    """발행 시각(epoch 초). 모르면 지금(방금 나온 것으로 본다)."""
    t = parse_utc(n.get("DatePublished"))
    return int(t.timestamp()) if t else int(time.time())


def collect_items(last_id, do_backfill):
    """최신 페이지부터, 필요하면 last_id 에 닿을 때까지 과거 페이지도 이어 붙인다."""
    info = get_info()
    items = fetch_news(info)
    if not items:                      # info 가 만료됐을 수 있다. 새로 받아 한 번 더
        info = get_info(force=True)
        items = fetch_news(info)
    by_id = {news_id_of(n): n for n in items if news_id_of(n) > 0}
    for _ in range(MAX_BACKFILL_PAGES if do_backfill and by_id else 0):
        oldest = min(by_id)
        if oldest <= last_id or time.time() - epoch_of(by_id[oldest]) > MAX_AGE_SECONDS:
            break
        page = {news_id_of(n): n for n in fetch_news(info, oldest) if news_id_of(n) > 0}
        if not set(page) - set(by_id):  # 더 과거가 없거나 같은 것만 옴
            break
        by_id.update(page)
    return [by_id[k] for k in sorted(by_id)]


# ---------------------------------------------------------------- 거르기

# 시장과 무관한 정기 경보·날씨·스포츠·부고. 통화 강도 순위만 나열하는 자동 게시물도 포함.
# MOC/MOO Imbalance 는 수치가 사이트 안에만 있어 제목만 오면 알맹이가 없다. "MOC" 만
# 넣으면 "Mocha port" 가 걸리므로 imbalance 가 붙은 경우만 잡는다.
_NOISE = re.compile("|".join(re.escape(k) for k in (
    "civil defence", "civil defense", "early warning system", "national early warning",
    "air raid siren", "danger has passed", "danger over", "early alert issued",
    "weather alert", "storm warning", "flood warning", "wildfire warning",
    "hurricane warning", "tornado warning", "heat advisory",
    "football match", "soccer match", "basketball game", "world cup", "olympic",
    "grand slam", "tournament final",
    "obituary", "dies at age", "passes away", "royal wedding", "coronation ceremony",
    "currency strength",
)) + r"|\bMO[OC]\s+imbalance\b", re.I)

# 파이낸셜주스 자체 게시글(하루 두 번 세션 준비 글, 주간 일정, 마켓랩). 본문이 사이트
# 안쪽에 있어 제목만 받아봐야 소용없다.
_OWN_POST = re.compile(r"morning juice|week ahead|market wrap", re.I)


def is_link_only_post(n):
    """본문 없이 제목만 오는 자체 게시글. 링크성 글(HasE)인데 출처 이름이 비어 있어도
    파이낸셜주스가 직접 쓴 글이다. CNBC·FXStreet 같은 외부 기사는 출처가 붙어 있어 통과."""
    return bool(_OWN_POST.search(n.get("Title") or "")
                or (n.get("HasE") and not (n.get("FCName") or "").strip()))


def is_critical(level):
    """사이트가 빨갛게 강조하는 글. Level 예: '', 'news-general', 'active active-critical'"""
    return "active-critical" in (level or "").lower()


def normalize_title(text):
    return re.sub(r"\s+", " ", text).strip().lower()


def clip(text, limit=MAX_TITLE_CHARS):
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


# ---------------------------------------------------------------- 상태 파일

def atomic_write(path, text):
    """임시 파일에 다 쓴 뒤 바꿔치기. 도중에 죽어도 반쯤 쓰인 파일이 남지 않는다.
    잘린 NewsID(3421 -> 34)가 커밋되면 이미 보낸 뉴스를 다시 보내게 된다."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


# 처음 한 번만 파일에서 읽고 바뀔 때만 쓴다. 이 둘을 쓰는 건 뉴스 스레드뿐이다.
_last_id = None
_titles = None


def set_last_id(value):
    global _last_id
    if value != _last_id:
        _last_id = value
        atomic_write(LAST_ID_FILE, str(int(value)))


def save_titles():
    now = time.time()
    keep = sorted(((e, t) for t, e in _titles.items() if now - e < SENT_TITLES_TTL_SECONDS),
                  reverse=True)[:SENT_TITLES_MAX]
    _titles.clear()
    _titles.update((t, e) for e, t in keep)
    atomic_write(SENT_TITLES_FILE, json.dumps(_titles))


# 하트비트: 1분마다 새로 써서 살아 있음을 알린다(run.sh 는 저장이 3분 끊기면 멎은 것으로 본다).
# 내용은 사람이 원인을 찾는 용도다.
#   send  이번 구간(10분)의 전송 결과
#   lag   발행 뒤 우리 눈에 보이기까지 걸린 초. 이 값이 크면 무료 피드 자체가 늦게 주는
#         것이라 우리 쪽을 조여도 소용없다
_hb = {"latest": 0, "count": 0, "at": 0.0}
SEND_LOG = []
FEED_LAG = []


def write_heartbeat():
    _hb["at"] = time.time()
    line = "%s latest_newsid=%s count=%s send=%s" % (
        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), _hb["latest"], _hb["count"],
        "%d건성공" % SEND_LOG.count("ok") if SEND_LOG else "보낼것없음")
    bad = sorted(set(SEND_LOG) - {"ok"})
    if bad:
        line += " 실패=" + ",".join("%s%d" % (b, SEND_LOG.count(b)) for b in bad)
    if FEED_LAG:
        lag = sorted(FEED_LAG)
        line += " lag최근%d건=%d~%d초(중앙%d초)" % (len(lag), lag[0], lag[-1], lag[len(lag) // 2])
    atomic_write(HEARTBEAT_FILE, line + "\n")


# ---------------------------------------------------------------- 전송

def send_telegram(token, chat_id, msg, quote_from=None, urgent=False):
    """(보냈는지, 다시 보내면 안 되는지). urgent 는 지표 속보 — 뉴스보다 먼저 나간다."""
    result, why = botlib.send_message(token, chat_id, msg, quote_from, preview=True, urgent=urgent)
    SEND_LOG.append(result)
    if result != "ok":
        print("텔레그램 전송 %s (%s): %s" % (result, why, msg.split("\n")[0][:60]))
    return result == "ok", result in ("unknown", "message")


def translate(title):
    """지표 발표 글은 번역 API 없이 바로, 나머지는 번역기로. 다 실패하면 None."""
    return indicators_ko.headline(title) or botlib.to_korean(title)


def deliver(token, batch):
    """순서대로 보내고, 처리를 마친 마지막 NewsID 를 돌려준다(하나도 못 보냈으면 None)."""
    # 번역은 한꺼번에 시작해 두고 보내는 순서만 지킨다. 그동안 텔레그램에 미리 연결해 둔다.
    jobs = [_translators.submit(translate, it["title"]) for it in batch]
    botlib.preconnect(botlib.TELEGRAM_API)
    done = None
    for i, (it, job) in enumerate(zip(batch, jobs)):
        title, ko = it["title"], job.result()
        siren = "\U0001F6A8 " if it["critical"] else ""
        clock = time.strftime("%H:%M", time.gmtime(it["epoch"] + 9 * 3600))
        # 번역문은 본문, 원문과 시간은 인용 블록: "원문 (HH:MM)"
        if ko and ko.lower() != title.lower():
            head, quote = siren + clip(ko), "%s (%s)" % (title, clock)
        else:
            head, quote = siren + title, "(%s)" % clock
        ok, permanent = send_telegram(token, CHAT_ID, head + "\n" + quote, len(head) + 1)
        if not ok and not permanent:
            # 일시적 실패. 여기서 멈추고, 못 보낸 것들은 기록에서 지워 다음 주기에 다시 보낸다
            for rest in batch[i:]:
                _titles.pop(rest["key"], None)
            print("일시적 전송 실패, 다음 주기에 이어서 재시도")
            break
        done = it["nid"]
        set_last_id(done)
    return done


def poll_news():
    """새 글을 한 번 확인해서 보낸다."""
    global _last_id, _titles
    first_run = _last_id is None and not os.path.exists(LAST_ID_FILE)
    if _last_id is None and not first_run:
        try:
            with open(LAST_ID_FILE) as f:
                _last_id = int(f.read().strip() or 0)
        except ValueError:
            _last_id = 0
    if _titles is None:
        _titles = load_json(SENT_TITLES_FILE)

    items = collect_items(_last_id or 0, do_backfill=not first_run)
    if not items:
        raise RuntimeError("뉴스 응답이 비어 있음")
    _hb.update(latest=news_id_of(items[-1]), count=len(items))
    if first_run:
        set_last_id(_hb["latest"])
        print("초기화: 기준 NewsID %s 저장 (이번 실행은 발송 안 함)" % _last_id)
        return

    fresh = [n for n in items if news_id_of(n) > _last_id][:MAX_PER_CYCLE]
    if not fresh:
        return
    now, batch = int(time.time()), []
    for n in fresh:
        title = clip(n.get("Title"))
        key, epoch = normalize_title(title), epoch_of(n)
        FEED_LAG.append(max(0, now - epoch))
        if not title or key in _titles or now - epoch > MAX_AGE_SECONDS:
            continue                    # 같은 기사가 시각만 바뀌어 다시 올라오기도 한다
        _titles[key] = now
        if is_link_only_post(n) or _NOISE.search(title):
            print("거름:", title[:70])
            continue
        batch.append({"nid": news_id_of(n), "key": key, "title": title, "epoch": epoch,
                      "critical": is_critical(n.get("Level"))})

    last = news_id_of(fresh[-1])
    if batch:
        t0 = time.time()
        done = deliver(os.environ["TELEGRAM_BOT_TOKEN"], batch)
        if done != batch[-1]["nid"]:
            last = done or _last_id     # 중간에 멈췄다. 못 보낸 것부터 다시
        print("뉴스 %d건 %.1f초 (기준 NewsID %s)" % (len(batch), time.time() - t0, last))
    set_last_id(last)
    save_titles()
    write_heartbeat()


# ---------------------------------------------------------------- 장애 감시

_fail = None       # {} 이면 정상. 재시작해도 이어지도록 파일에도 남긴다


def note_result(err=None):
    """뉴스를 계속 못 가져오면 채널에 한 번 알리고, 복구되면 한 번 더 알린다."""
    global _fail
    if _fail is None:
        _fail = load_json(FAIL_FILE)
    if err is None and not _fail:
        return
    now, note = int(time.time()), ""
    if err is None:
        note = "✅ 뉴스 릴레이 정상화" if _fail.get("alerted") else ""
        _fail = {}
    else:
        _fail.setdefault("since", now)
        _fail["last_error"] = str(err)[:200]
        if not _fail.get("alerted") and now - _fail["since"] >= FAIL_ALERT_AFTER_SECONDS:
            _fail["alerted"] = True
            note = "⚠️ 뉴스 릴레이 오류\n%d분째 뉴스를 가져오지 못하고 있습니다.\n원인: %s" % (
                (now - _fail["since"]) // 60, _fail["last_error"])
    try:
        with open(FAIL_FILE, "w") as f:
            json.dump(_fail, f)
    except OSError:
        pass
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if note and token:
        send_telegram(token, CHAT_ID, note)


def note_gap(token):
    """오래 멎었다가 다시 시작했으면 채널에 알린다. 러너 하나가 죽은 정도면 몇 분 안에
    이어받으므로, 여기까지 오는 건 둘 다 죽었거나 깃허브 자체가 멎었을 때다."""
    try:
        with open(HEARTBEAT_FILE, encoding="utf-8") as f:
            beat = datetime.strptime(f.read(20), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (OSError, ValueError):
        return
    gap = time.time() - beat.timestamp()
    if gap >= GAP_ALERT_SECONDS:
        write_heartbeat()               # 먼저 적어야 다시 떠도 또 알리지 않는다
        send_telegram(token, CHAT_ID, "⚠️ 뉴스 릴레이가 %d분 동안 멎었다가 다시 시작했습니다."
                      % (gap // 60))


# ---------------------------------------------------------------- 실행

# 지표 모듈은 각 스레드 안에서 불러온다. 거기서 무슨 일이 나도 뉴스는 계속 나가야 한다.

def _watch_releases(token):
    import calendar_prealert
    import release_watch
    release_watch.tick(token, calendar_prealert.events())


def _run_schedule(token):
    import calendar_prealert
    import calendar_relay
    calendar_prealert.tick(token)
    calendar_relay.tick(token)


def _release_pending():
    """발표 직전·직후라 지금 재시작하면 안 되는지."""
    watch = sys.modules.get("release_watch")
    return watch is not None and watch.busy()


def _every_second(name, step, token, stop):
    """step 을 매초 정각에 부르는 스레드.
    정각에 맞추는 이유: 지표는 08:30:00 처럼 딱 떨어지는 시각에 나온다."""
    def run():
        while not stop.is_set():
            pause = 0
            try:
                step(token)
            except Exception as e:
                print("%s 오류: %s" % (name, repr(e)[:200]))
                pause = 4
            stop.wait(pause + 1.0 - time.time() % 1.0)
    t = threading.Thread(target=run, name=name, daemon=True)
    t.start()
    return t


def run_loop(duration):
    """duration 초 동안 돈다. 끝나면 run.sh 가 새 코드로 다시 띄운다."""
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    note_gap(token)
    stop = threading.Event()
    threads = [_every_second("지표 원출처 감시", _watch_releases, token, stop),
               _every_second("지표 일정", _run_schedule, token, stop)]

    end = time.time() + duration
    while time.time() < end or (time.time() < end + RESTART_GRACE_SECONDS and _release_pending()):
        started, pause = time.time(), 0.0
        try:
            poll_news()
            note_result()
        except Exception as e:
            print("뉴스 확인 오류:", repr(e)[:300])
            note_result(e)
            if getattr(e, "code", None) == 429:
                pause = RATE_LIMIT_PAUSE_SECONDS     # 계속 두드리면 안 풀린다
        if time.time() - _hb["at"] >= HEARTBEAT_SECONDS:
            write_heartbeat()
        time.sleep(max(0.0, started + NEWS_POLL_SECONDS + pause - time.time()))

    stop.set()
    for t in threads:               # 보내던 일정·지표는 마저 보내고 끝낸다
        t.join(120)
    write_heartbeat()


if __name__ == "__main__":
    os.makedirs(STATE_DIR, exist_ok=True)
    if len(sys.argv) > 1:
        run_loop(int(sys.argv[1]))
    else:
        poll_news()
        write_heartbeat()
