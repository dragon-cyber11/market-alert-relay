"""run.sh 시험: 두 자리(잡)를 이 컴퓨터에서 띄우고 하나를 죽이거나 막아 본다.
가짜 릴레이가 0.5초마다 생기는 글을 공용 기록장에 "보낸다". 빠지거나 겹친 글이 없는지 센다."""

import collections
import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

RUN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "run.sh")

RELAY = r"""
import os, sys, time
box, seat, state = os.environ["BOX"], os.environ["SEAT"], os.environ["STATE_DIR"]
flag = lambda name: os.path.exists(os.path.join(box, name))
def write(name, text):
    p = os.path.join(state, name)
    open(p + ".tmp", "w").write(text); os.replace(p + ".tmp", p)
t0, end = float(os.environ["T0"]), time.time() + float(sys.argv[1])
try: last = int(open(os.path.join(state, "last.txt")).read())
except OSError: last = 0
if flag("crash-" + seat): sys.exit(1)
open(os.path.join(state, "big_cache.json"), "w").write("x")
while time.time() < end:
    if flag("block-" + seat): sys.exit(75)
    while flag("hang-" + seat): time.sleep(0.1)
    now = int((time.time() - t0) / 0.5)
    for i in range(last + 1, now + 1):
        open(os.path.join(box, "sent.log"), "a").write("%d %s %.2f\n" % (i, seat, time.time()))
        last = i
        write("last.txt", str(last))
    write("heartbeat.txt", str(int(time.time())))
    time.sleep(0.1)
"""

GH = r"""#!/bin/bash
echo "$SEAT $*" >> "$BOX/gh.log"
case "$*" in
  *jobs*) cat "$BOX/open_jobs" 2>/dev/null ;;
  *.state) cat "$BOX/disabled" 2>/dev/null || echo active ;;
  */enable) rm "$BOX/disabled" ;;
  "workflow run"*) [ ! -e "$BOX/slow" ] || sleep 4; [ ! -e "$BOX/disabled" ] || exit 1 ;;
esac
exit 0
"""


def sh(*cmd, cwd=None):
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Seats(unittest.TestCase):

    def setUp(self):
        self.box = tempfile.mkdtemp()
        self.origin = os.path.join(self.box, "origin.git")
        sh("git", "init", "-q", "--bare", "-b", "main", self.origin)
        w = self.clone("w")
        os.makedirs(os.path.join(w, ".state"))
        self.put(os.path.join(w, "relay.py"), RELAY)
        self.put(os.path.join(w, ".state", "last.txt"), "0")
        sh("git", "add", "-A", cwd=w)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init", cwd=w)
        sh("git", "push", "-q", "origin", "HEAD:main", cwd=w)
        # 깃허브가 저장을 거절하는 상황을 흉내 낸다
        self.put(os.path.join(self.origin, "hooks", "pre-receive"),
                 "#!/bin/sh\n[ ! -e %s/readonly ]\n" % self.box, 0o755)
        os.makedirs(os.path.join(self.box, "bin"))
        self.put(os.path.join(self.box, "bin", "gh"), GH, 0o755)
        self.t0 = time.time()
        self.procs = {}

    def tearDown(self):
        for p in self.procs.values():
            self.die(p)
        shutil.rmtree(self.box, ignore_errors=True)

    def put(self, path, text, mode=0o644):
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)

    def clone(self, name):
        path = os.path.join(self.box, name)
        sh("git", "clone", "-q", self.origin, path)
        return path

    def start(self, seat, run="100", seconds=600, chunk=5):
        cwd = self.clone("c%s-%s" % (run, seat))
        tmp = os.path.join(self.box, "tmp%s-%s" % (run, seat))
        os.makedirs(tmp)
        env = dict(os.environ, BOX=self.box, SEAT=str(seat), T0=str(self.t0), RUNNER_TEMP=tmp,
                   GITHUB_RUN_ID=run, GITHUB_REPOSITORY="o/r",
                   GITHUB_WORKFLOW_REF="o/r/.github/workflows/relay.yml@refs/heads/main",
                   PATH=os.path.join(self.box, "bin") + ":" + os.environ["PATH"],
                   MAX_SECONDS=str(seconds), SLOT="3", CHUNK=str(chunk),
                   SAVE_EVERY="1", CHECK_EVERY="1", STALE="5")
        env.pop("STATE_DIR", None)
        log = open(os.path.join(self.box, "log%s-%s" % (run, seat)), "w")
        p = subprocess.Popen(["bash", RUN, "relay", "python3", "relay.py"], cwd=cwd, env=env,
                             stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        p.env, p.cwd = env, cwd
        self.procs[(run, seat)] = p
        return p

    def die(self, p):                      # 러너가 통째로 죽은 것처럼
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.wait()

    def flag(self, name, on=True):
        path = os.path.join(self.box, name)
        open(path, "w").close() if on else os.remove(path)

    def sent(self):
        try:
            with open(os.path.join(self.box, "sent.log")) as f:
                return [(int(a), b, float(c)) for a, b, c in (x.split() for x in f)]
        except OSError:
            return []

    def wait_for(self, what, limit=25):
        t = time.time()
        while time.time() - t < limit:
            r = what()
            if r:
                return r
            time.sleep(0.1)
        logs = "\n".join(n + "\n" + open(os.path.join(self.box, n)).read()
                         for n in sorted(os.listdir(self.box)) if n.startswith("log"))
        self.fail("기다려도 안 됨\n" + logs)

    def working(self, seat, since=0.0):
        """seat 가 since 뒤에 글을 보낸 첫 시각"""
        return next((t for _i, s, t in self.sent() if s == str(seat) and t > since), None)

    def gh_log(self):
        try:
            return open(os.path.join(self.box, "gh.log")).read()
        except OSError:
            return ""

    def check(self, max_dup=0):
        ids = [i for i, _s, _t in self.sent()]
        count = collections.Counter(ids)
        self.assertEqual(sorted(count), list(range(1, max(ids) + 1)), "빠진 글이 있음")
        dup = len(ids) - len(count)
        self.assertLessEqual(dup, max_dup, "겹친 글이 너무 많음")
        return dup

    def pair(self):
        self.start(1)
        self.wait_for(lambda: self.working(1))
        self.start(2)
        time.sleep(3)
        self.assertIsNone(self.working(2), "둘이 동시에 일함")

    def test_dead_runner(self):
        """일하던 러너가 죽으면 옆 잡이 이어받고, 겹치는 건 마지막 저장 뒤의 것뿐이다."""
        self.pair()
        died = time.time()
        self.die(self.procs[("100", 1)])
        took = self.wait_for(lambda: self.working(2)) - died
        time.sleep(2)
        self.check(max_dup=5)              # 저장 간격(1초) + 올리는 시간만큼
        self.assertLess(took, 12)

    def test_github_refuses_saves(self):
        """깃허브가 저장을 안 받아 줘도 일하던 쪽이 계속하고, 풀린 뒤에도 겹치지 않는다."""
        self.pair()
        self.flag("readonly")
        time.sleep(9)
        self.assertIsNone(self.working(2))
        self.flag("readonly", False)
        time.sleep(5)
        self.assertIsNone(self.working(2))
        self.check()

    def test_hang(self):
        """프로그램만 멈춰도 넘어가고, 풀려나도 두 번 보내지 않는다. 그 다음엔 서로 자리를 바꾼다."""
        self.pair()
        self.flag("hang-1")
        self.wait_for(lambda: self.working(2))
        time.sleep(5)                      # 예전 쪽이 물러날 시간
        self.flag("hang-1", False)
        back = time.time()
        time.sleep(3)
        self.assertIsNone(self.working(1, back))
        self.die(self.procs[("100", 2)])
        self.wait_for(lambda: self.working(1, back))
        self.check(max_dup=5)

    def test_blocked_ip(self):
        """이 러너의 IP 가 막히면 바로 넘기고 물러난다."""
        self.pair()
        self.flag("block-1")
        t = time.time()
        took = self.wait_for(lambda: self.working(2)) - t
        self.assertLess(took, 6)
        self.assertEqual(self.procs[("100", 1)].wait(10), 0)
        self.check()

    def test_handover(self):
        """시간이 다 되면 다음 실행을 걸고 끝나고, 다음 실행은 이어서 보낸다. 상태는 커밋 하나뿐."""
        self.flag("slow")                  # 다음 실행을 거는 데 오래 걸려도 하던 일은 멈추지 않는다
        a, b = self.start(1, seconds=14, chunk=4), self.start(2, seconds=14, chunk=4)
        self.assertEqual((a.wait(30), b.wait(30)), (0, 0))
        self.assertLess(max(t - self.t0 - i * 0.5 for i, _s, t in self.sent() if i > 5), 3)
        self.assertEqual(self.gh_log().count("workflow run relay.yml --ref main"), 1)
        self.assertNotIn("force-cancel", self.gh_log())
        ended = time.time()
        self.start(1, run="101")
        self.assertLess(self.wait_for(lambda: self.working(1, ended)) - ended, 5)
        self.check()
        count = sh("git", "rev-list", "--count", "refs/relay/state", cwd=self.origin)
        files = sh("git", "ls-tree", "-r", "--name-only", "refs/relay/state", cwd=self.origin)
        self.assertEqual((count, files.split()), ("1", ["heartbeat.txt", "last.txt"]))

    def test_workflow_disabled(self):
        """두 달 조용해서 깃허브가 꺼 둔 워크플로는 다시 켜서 넘긴다. 사람이 끈 것은 건드리지 않는다."""
        self.put(os.path.join(self.box, "disabled"), "disabled_inactivity\n")
        self.assertEqual(self.start(1, seconds=8, chunk=4).wait(20), 0)
        log = self.gh_log()
        self.assertLess(log.index("PUT repos/o/r/actions/workflows/relay.yml/enable"), log.index("workflow run"))
        self.assertEqual(log.count("workflow run"), 1)
        self.put(os.path.join(self.box, "disabled"), "disabled_manually\n")
        self.start(1, run="101", seconds=8, chunk=4)
        self.wait_for(lambda: self.gh_log().count("workflow run") > 1)
        self.assertEqual(self.gh_log().count("/enable"), 1)

    def test_other_runner_dead_at_the_end(self):
        """옆 잡의 러너가 죽은 채 끝날 때가 되면 실행을 강제로 끝내 다음 실행을 막지 않는다."""
        self.put(os.path.join(self.box, "open_jobs"), "relay (1)\nrelay (2)\n")
        a = self.start(1, seconds=10, chunk=4)
        self.wait_for(lambda: "force-cancel" in self.gh_log())
        self.assertIn("workflow run relay.yml", self.gh_log().split("force-cancel")[0])
        self.die(a)
        self.check()

    def test_cancelled_job_saves(self):
        """잡이 취소되면 마지막 단계가 상태를 저장한다. 다음 실행은 겹치지 않는다."""
        a = self.start(1)
        self.wait_for(lambda: len(self.sent()) > 6)
        os.kill(a.pid, signal.SIGTERM)
        a.wait()
        subprocess.run(["bash", RUN, "save"], cwd=a.cwd, env=a.env, check=True)
        self.die(a)
        t = time.time()
        self.start(1, run="101")
        self.wait_for(lambda: self.working(1, t))
        self.check()

    def test_new_code_and_crash(self):
        """main 에 올린 새 코드가 다음 구간부터 돈다. 오류로 끝나도 다시 띄운다."""
        self.start(1, chunk=2)
        self.wait_for(lambda: self.working(1))
        w = os.path.join(self.box, "w")
        self.put(os.path.join(w, "relay.py"), RELAY.replace('"%d %s %.2f\\n" % (i, seat,', '"%d %s %.2f\\n" % (i, "new",'))
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "new", cwd=w)
        sh("git", "push", "-q", "origin", "HEAD:main", cwd=w)
        self.wait_for(lambda: self.working("new"))
        self.check()


if __name__ == "__main__":
    unittest.main()
