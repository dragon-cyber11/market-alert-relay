"""일회성: run.sh 시험용 가짜 릴레이. 텔레그램 대신 로그에만 적는다. 확인 뒤 삭제한다."""
import os, subprocess, sys, time
d, seat, start = os.environ["STATE_DIR"], os.environ["SEAT"], time.time()
def write(name, text):
    p = os.path.join(d, name); open(p + ".tmp", "w").write(text); os.replace(p + ".tmp", p)
try: last = int(open(os.path.join(d, "last.txt")).read())
except OSError: last = int(time.time() / 2)
print("START seat=%s last=%d t=%.1f" % (seat, last, time.time()))
killed = "killed-" + os.environ["GITHUB_RUN_ID"]
while time.time() < start + float(sys.argv[1]):
    now = int(time.time() / 2)
    if now > last:
        print("SENT %d..%d seat=%s t=%.1f" % (last + 1, now, seat, time.time()))
        last = now
        write("last.txt", str(last))
    # 처음 일을 맡은 러너를 20초 뒤 전원째 꺼 버린다
    if os.environ.get("KILL") == "1" and time.time() - start > 20 and not os.path.exists(os.path.join(d, killed)):
        write(killed, "%.1f" % time.time())
        time.sleep(9)                      # 이 기록이 저장될 시간
        subprocess.run("echo o | sudo tee /proc/sysrq-trigger", shell=True)
        time.sleep(600)
    time.sleep(0.5)
