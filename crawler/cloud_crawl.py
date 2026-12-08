#!/usr/bin/env python3
"""課輔提醒：在 GitHub Actions 上執行的雲端版爬蟲（電腦不用開）。

帳密來自 GitHub Secrets（環境變數 PCCU_ID、PCCU_PASSWORD），不寫進檔案、不印出。
登入與抓取沿用 auto_crawl.py，組合資料沿用 build_sync.py + C++ pccu_parser。

這個 repo 是公開的，所以：
  * 原始的 crawl.json 與詳細紀錄只放在暫存資料夾，執行完就消失
  * 執行紀錄只印成功或失敗，不印課名、作業、公告
  * 只更新 sync/latest.json 與 sync/status.json（後者只有時間與成敗）
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import auto_crawl

ROOT = Path(__file__).resolve().parent.parent
TAIPEI = dt.timezone(dt.timedelta(hours=8))
MESSAGES = {
    "login_failed": "自動登入失敗，可能改過學校密碼，或學校擋下雲端登入",
    "crawl_failed": "登入或讀取課輔頁面時發生錯誤",
    "page_changed": "課輔顯示有未交作業，卻讀不到作業列，頁面結構可能改了",
    "build_failed": "整理資料時發生錯誤",
}


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def diagnose(data: Path, secrets: tuple[str, ...]) -> str:
    """公開紀錄用的診斷：只有進行到哪一步，以及錯誤第一行的英數字部分（去掉帳密、中文內容與網址）。"""
    log = data / "last-run.log"
    text = log.read_text(encoding="utf-8") if log.exists() else ""
    stage = [k for k in ("登入中", "已登入", "切換學期", "進度：公告", "進度：作業") if k in text]
    err = (str(read(data / "status.json").get("message", "")).splitlines() or [""])[0]
    for x in secrets:
        err = err.replace(x, "***")
    err = re.sub(r"https?://\S+", "<url>", err)
    err = re.sub(r"[^\x20-\x7e]+", " ", err).strip()[:200]
    return f"步驟：{' → '.join(stage) or '開啟首頁'}｜錯誤：{err}"


def keep_missing(sync: dict, prev: dict, crawl: dict) -> dict:
    """作業頁沒載入、或課表上有但課程清單沒出現的課：保留上次的作業，不要讓它們消失。"""
    if prev.get("semester") != sync["semester"]:
        return sync
    listed = {c["cc"]: c["name"] for c in crawl["courses"]}
    timed_out = {cc for cc, name in listed.items() if f"{name}：作業頁沒有在時間內載入" in crawl.get("report", [])}
    absent = {s["ccode"]: s["course"] for s in sync["schedule"] if s.get("ccode") and s["ccode"] not in listed}
    have = {t["id"] for t in sync["tasks"]}
    sync["tasks"] += [t for t in prev.get("tasks", [])
                      if t["ccode"] in timed_out | set(absent) and t["id"] not in have]
    for cc in timed_out:
        sync["report"] += [r for r in prev.get("report", [])
                           if f"（{listed[cc]}）：" in r and r not in sync["report"]]
    sync["report"] += [f"課程清單沒有「{name}」，已先保留上次的作業資料（加退選或頁面變動請確認）"
                       for cc, name in absent.items() if any(t["ccode"] == cc for t in sync["tasks"])]
    return sync


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parser", required=True, help="編譯好的 pccu_parser")
    ap.add_argument("--out-dir", default=str(ROOT / "sync"))
    ap.add_argument("--skip-if-done", action="store_true", help="2.5 小時內已成功、或今天登入失敗過就不再執行")
    ap.add_argument("--base", default=auto_crawl.DEFAULT_BASE, help=argparse.SUPPRESS)
    ap.add_argument("--semester", help=argparse.SUPPRESS)
    a = ap.parse_args()
    out = Path(a.out_dir)
    latest, status = out / "latest.json", out / "status.json"
    now = dt.datetime.now(TAIPEI)

    uid, pw = os.environ.get("PCCU_ID", "").strip(), os.environ.get("PCCU_PASSWORD", "").rstrip("\r\n")
    if not uid or not pw:
        print("還沒有設定 GitHub Secrets：PCCU_ID、PCCU_PASSWORD，略過這次執行。")
        return 0

    old = read(status)
    if a.skip_if_done and old.get("at"):
        at = dt.datetime.fromisoformat(old["at"])
        recent_ok = old.get("ok") and now - at < dt.timedelta(hours=2.5)
        failed_today = old.get("reason") == "login_failed" and at.date() == now.date()   # 不重試，避免帳號被鎖
        if recent_ok or failed_today:
            print("剛剛已經成功，或今天登入失敗過，略過。")
            return 0

    def fail(reason: str) -> int:
        auto_crawl.write_json(status, {"ok": False, "at": now.isoformat(timespec="seconds"),
                                       "reason": reason, "message": MESSAGES[reason]})
        print("失敗：" + MESSAGES[reason])
        return 1

    with tempfile.TemporaryDirectory() as tmp:
        data = Path(tmp)
        args = argparse.Namespace(base=a.base, data_dir=tmp, headed=False,
                                  semester=a.semester or auto_crawl.semester_code(now.date()))
        try:
            with open(os.devnull, "w", encoding="utf-8") as null, contextlib.redirect_stdout(null):
                code = auto_crawl.run(args, (uid, pw), auto_crawl.Log(data))
        except Exception as e:
            print(f"{diagnose(data, (pw, uid))}（{type(e).__name__}）")
            return fail("crawl_failed")
        if code != auto_crawl.EXIT_OK:
            print(diagnose(data, (pw, uid)))
            return fail("login_failed" if code == auto_crawl.EXIT_LOGIN_FAILED else "crawl_failed")

        crawl = read(data / "crawl.json")
        if not crawl.get("loggedIn") or not crawl.get("courses"):
            print(f"{diagnose(data, (pw, uid))}｜已登入：{bool(crawl.get('loggedIn'))}，課程數：{len(crawl.get('courses', []))}")
            return fail("crawl_failed")
        if not crawl["rows"] and sum(c["pendingHomework"] for c in crawl["courses"]):
            return fail("page_changed")
        cmd = [sys.executable, str(ROOT / "crawler" / "build_sync.py"), str(data / "crawl.json"), "--parser", a.parser]
        if latest.exists():
            cmd += ["--previous", str(latest)]
        env = {k: v for k, v in os.environ.items() if not k.startswith("PCCU_")}
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=env)
        try:
            if r.returncode:
                raise ValueError
            sync = keep_missing(json.loads(r.stdout), read(latest), crawl)
        except (ValueError, KeyError):
            return fail("build_failed")

    auto_crawl.write_json(latest, sync)
    auto_crawl.write_json(status, {"ok": True, "at": now.isoformat(timespec="seconds"), "message": "完成"})
    print("完成。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
