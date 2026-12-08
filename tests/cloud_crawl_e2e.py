#!/usr/bin/env python3
"""雲端爬蟲測試：對 tests/mock_icas 執行 cloud_crawl.py，不連真的課輔系統。"""
import functools, http.server, json, os, subprocess, sys, tempfile, threading
from pathlib import Path

root = Path(__file__).resolve().parent.parent
fail = 0


def ok(c, name):
    global fail
    print(("ok   " if c else "FAIL ") + name)
    fail += not c


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(root / "tests" / "mock_icas")))
threading.Thread(target=srv.serve_forever, daemon=True).start()
tmp = Path(tempfile.mkdtemp())
exe, out = tmp / "pccu_parser", tmp / "sync"
subprocess.run(["g++", "-std=c++17", "-O2", str(root / "server-cpp" / "pccu_parser.cpp"), "-o", str(exe)], check=True)


def run(uid, pw, *extra):
    env = {**os.environ, "PCCU_ID": uid, "PCCU_PASSWORD": pw}
    return subprocess.run([sys.executable, str(root / "crawler" / "cloud_crawl.py"), "--parser", str(exe), "--out-dir", str(out),
                           "--base", f"http://127.0.0.1:{srv.server_port}/cfp/", "--semester", "1151", *extra],
                          env=env, capture_output=True, text=True, encoding="utf-8")


load = lambda n: json.loads((out / n).read_text(encoding="utf-8"))

r = run("", "")
ok(r.returncode == 0 and not out.exists(), "沒設定 Secrets → 略過且不寫檔")

out.mkdir()
lost = {"id": "hw-1", "ccode": "999999", "course": "消失的課", "title": "舊作業", "due": "2026-12-17T23:59", "done": False}
dropped = {**lost, "id": "hw-2", "ccode": "888888"}
prev = {"semester": "115-1", "schedule": [{"semester": "115-1", "ccode": "999999", "course": "消失的課"},
                                                   {"semester": "115-1", "ccode": "777777", "course": "沒作業的課"}],
        "notices": [], "tasks": [lost, dropped], "report": []}
(out / "latest.json").write_text(json.dumps(prev, ensure_ascii=False), encoding="utf-8")

r = run("test-student", "wrong-password")
ok(r.returncode == 1 and load("status.json")["reason"] == "login_failed" and load("latest.json") == prev, "密碼錯誤 → 記錄失敗，保留舊資料")
ok("wrong-password" not in r.stdout + r.stderr + (out / "status.json").read_text(encoding="utf-8"), "密碼不外洩")
r = run("test-student", "test-only-pw", "--skip-if-done")
ok("略過" in r.stdout and not load("status.json")["ok"], "當天登入失敗後，排程不再重試")

r = run("test-student", "test-only-pw")
sync = load("latest.json")
ok(r.returncode == 0 and load("status.json")["ok"], "登入並完成")
ok(r.stdout.strip() == "完成。" and not r.stderr, "執行紀錄不含課程內容")
ok(any(t["title"] == "作業一：串列" and t["due"] == "2026-10-30T23:59" for t in sync["tasks"]), "解析出截止時間")
ids = {t["id"] for t in sync["tasks"]}
ok("hw-1" in ids and "hw-2" not in ids, "課表上的課從清單消失時保留作業；不在課表的不保留")
ok(sum("消失的課" in x for x in sync["report"]) == 1, "report 提醒課程不見了")
ok(not any("沒作業的課" in x for x in sync["report"]), "本來就沒有作業的課不提醒")
run("test-student", "test-only-pw")
ok(sum("消失的課" in x for x in load("latest.json")["report"]) == 1, "重跑不會重複提醒")
r = run("test-student", "test-only-pw", "--skip-if-done")
ok("略過" in r.stdout, "當天成功後備援排程略過")
srv.shutdown()
print("全部通過" if not fail else f"{fail} 項失敗")
sys.exit(bool(fail))
