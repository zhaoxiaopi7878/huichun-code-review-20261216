#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
CDP 网络监控器
通过 Chrome DevTools Protocol 附加到 Edge / Chrome 的每个标签页，
完整抓取：请求方法、URL、请求头、请求体(postData)、响应状态、响应体。

用法:
  python cdp_monitor.py --port 9222 --out logs/session.jsonl
  python cdp_monitor.py --port 9222 --out logs/session.jsonl --include temu.com
"""

import argparse
import base64
import json
import os
import queue
import sys
import threading
import time

import requests
from websocket import create_connection, WebSocketTimeoutException

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# 静态资源类型直接忽略
BORING_TYPES = {
    "Image", "Font", "Stylesheet", "Script", "Media", "Manifest",
    "CSPViolationReport", "Ping", "Preflight", "SignedExchange",
}
KEEP_TYPES = {"XHR", "Fetch", "Document", "WebSocket", "EventSource", "Other"}


def now_str():
    return time.strftime("%H:%M:%S")


class Recorder:
    """线程安全的 JSONL 落盘器"""

    def __init__(self, path):
        self.path = path
        d = os.path.dirname(os.path.abspath(path))
        if d:
            os.makedirs(d, exist_ok=True)
        self.fh = open(path, "a", encoding="utf-8")
        self.lock = threading.Lock()

    def write(self, rec):
        line = json.dumps(rec, ensure_ascii=False)
        with self.lock:
            self.fh.write(line + "\n")
            self.fh.flush()

    def close(self):
        with self.lock:
            try:
                self.fh.close()
            except Exception:
                pass


class Session(threading.Thread):
    """一个标签页 = 一个 CDP 会话"""

    def __init__(self, ws_url, label, recorder, include, max_body, quiet, exclude=None):
        threading.Thread.__init__(self, daemon=True)
        self.ws_url = ws_url
        self.label = label
        self.rec = recorder
        self.include = [s.lower() for s in include if s]
        self.exclude = [s.lower() for s in (exclude or []) if s]
        self.max_body = max_body
        self.quiet = quiet
        self.ws = None
        self._id = 0
        self._lock = threading.Lock()
        self._waiters = {}
        self._reqs = {}
        self._dead = False
        self._q = queue.Queue()
        self.count = 0

    # ---------- CDP 基础 ----------
    def call(self, method, params=None, timeout=20):
        ev = threading.Event()
        holder = {}
        with self._lock:
            self._id += 1
            mid = self._id
            self._waiters[mid] = (ev, holder)
            try:
                self.ws.send(json.dumps({"id": mid, "method": method,
                                         "params": params or {}}))
            except Exception:
                self._waiters.pop(mid, None)
                return None
        ev.wait(timeout)
        with self._lock:
            self._waiters.pop(mid, None)
        return holder

    def _resolve(self, mid, payload):
        with self._lock:
            item = self._waiters.get(mid)
        if item:
            ev, holder = item
            holder.update(payload)
            ev.set()

    # ---------- 事件处理 ----------
    def _interesting(self, rec):
        if rec.get("type") in BORING_TYPES:
            return False
        url = (rec.get("url") or "").lower()
        if not url or url.startswith(("data:", "blob:", "chrome-extension:", "devtools:")):
            return False
        if self.exclude and any(k in url for k in self.exclude):
            return False
        if self.include and not any(k in url for k in self.include):
            return False
        if self.include:
            return True
        return rec.get("type") in KEEP_TYPES

    def on_event(self, m, p):
        if m == "Network.requestWillBeSent":
            rid = p.get("requestId")
            r = p.get("request") or {}
            self._reqs[rid] = {
                "req_id": rid,
                "ts_start": time.time(),
                "tab": self.label,
                "type": p.get("type"),
                "method": r.get("method"),
                "url": r.get("url"),
                "req_headers": r.get("headers"),
                "postData": r.get("postData"),
                "hasPostData": r.get("hasPostData"),
            }
        elif m == "Network.requestWillBeSentExtraInfo":
            rid = p.get("requestId")
            rec = self._reqs.get(rid)
            if rec is not None:
                rec["req_headers_extra"] = p.get("headers")
        elif m == "Network.responseReceived":
            rid = p.get("requestId")
            rec = self._reqs.get(rid)
            if rec is not None:
                r = p.get("response") or {}
                rec["status"] = r.get("status")
                rec["mime"] = r.get("mimeType")
                rec["resp_headers"] = r.get("headers")
        elif m == "Network.loadingFinished":
            rid = p.get("requestId")
            rec = self._reqs.pop(rid, None)
            if rec and self._interesting(rec):
                rec["ts_end"] = time.time()
                self._q.put(rec)
        elif m == "Network.loadingFailed":
            rid = p.get("requestId")
            rec = self._reqs.pop(rid, None)
            if rec:
                rec["failed"] = p.get("errorText")
                if self._interesting(rec):
                    rec["ts_end"] = time.time()
                    self._q.put(rec)

    # ---------- 响应体抓取线程 ----------
    def _drain(self):
        while not self._dead:
            try:
                rec = self._q.get(timeout=1.0)
            except queue.Empty:
                continue
            try:
                rid = rec["req_id"]
                if not rec.get("postData") and rec.get("hasPostData"):
                    extra = self.call("Network.getRequestPostData", {"requestId": rid}, timeout=8)
                    if extra and extra.get("result"):
                        rec["postData"] = extra["result"].get("postData")
                body = self.call("Network.getResponseBody", {"requestId": rid}, timeout=15)
                if body and body.get("result"):
                    data = body["result"].get("body")
                    if body["result"].get("base64Encoded"):
                        try:
                            data = base64.b64decode(data).decode("utf-8", "replace")
                        except Exception:
                            data = "<binary>"
                    if data and len(data) > self.max_body:
                        rec["resp_body"] = data[: self.max_body]
                        rec["resp_truncated"] = len(data)
                    else:
                        rec["resp_body"] = data
                err = body.get("error") if body else None
                if err:
                    rec["resp_error"] = err.get("message")
            except Exception as e:
                rec["resp_error"] = str(e)

            self.count += 1
            self.rec.write(rec)
            if not self.quiet:
                self._print(rec)

    def _print(self, rec):
        n = self.count
        method = rec.get("method") or "?"
        status = rec.get("status") or rec.get("failed") or "-"
        url = rec.get("url") or ""
        short = url[:150] + ("..." if len(url) > 150 else "")
        pd = rec.get("postData")
        pd_info = f" body={len(pd)}B" if pd else ""
        rb = rec.get("resp_body")
        rb_info = f" resp={len(rb)}B" if rb else ""
        print(f"[{now_str()}] #{n:<3} {method:<6} {status} {short}{pd_info}{rb_info}", flush=True)

    # ---------- 主循环 ----------
    def run(self):
        try:
            self.ws = create_connection(self.ws_url, timeout=10, max_size=0,
                                        enable_multithread=True)
            self.call("Network.enable", {"maxPostDataSize": 8 * 1024 * 1024})
            self.call("Page.enable")
            threading.Thread(target=self._drain, daemon=True).start()
            while not self._dead:
                try:
                    raw = self.ws.recv()
                except WebSocketTimeoutException:
                    continue
                except Exception:
                    break
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                if "id" in msg and "method" not in msg:
                    self._resolve(msg["id"], msg)
                    continue
                if msg.get("method"):
                    try:
                        self.on_event(msg["method"], msg.get("params") or {})
                    except Exception:
                        pass
        except Exception as e:
            if not self.quiet:
                print(f"[!] 会话结束 {self.label}: {e}", flush=True)
        finally:
            self._dead = True


def fetch_targets(port):
    r = requests.get(f"http://127.0.0.1:{port}/json/list", timeout=3)
    r.raise_for_status()
    return r.json()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9222)
    ap.add_argument("--out", default="logs/session.jsonl")
    ap.add_argument("--include", default="", help="逗号分隔，URL 包含任一词才记录")
    ap.add_argument("--exclude", default="", help="逗号分隔，URL 包含任一词则丢弃")
    ap.add_argument("--max-body", type=int, default=400000)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--seconds", type=int, default=0, help="0=一直跑")
    args = ap.parse_args()

    include = [s.strip() for s in args.include.split(",") if s.strip()]
    exclude = [s.strip() for s in args.exclude.split(",") if s.strip()]
    rec = Recorder(args.out)
    print("=" * 70)
    print(f"CDP 监控已就绪  端口={args.port}  过滤={include or '全部 XHR/Fetch'}")
    if exclude:
        print(f"排除={exclude}")
    print(f"落盘: {os.path.abspath(args.out)}")
    print("=" * 70, flush=True)

    seen = {}
    t0 = time.time()
    try:
        while True:
            if args.seconds and time.time() - t0 > args.seconds:
                print("[*] 到达运行时长，退出", flush=True)
                break
            try:
                targets = fetch_targets(args.port)
            except Exception as e:
                print(f"[!] 连不上调试端口 {args.port}: {e}", flush=True)
                time.sleep(2)
                continue
            for t in targets:
                if t.get("type") != "page":
                    continue
                ws_url = t.get("webSocketDebuggerUrl")
                if not ws_url or ws_url in seen:
                    continue
                title = (t.get("title") or "")[:40]
                url = (t.get("url") or "")[:110]
                print(f"[+] 附加标签页: {title}  <-  {url}", flush=True)
                s = Session(ws_url, title, rec, include, args.max_body, args.quiet, exclude)
                s.start()
                seen[ws_url] = s
            time.sleep(1.5)
    except KeyboardInterrupt:
        print("[*] 手动停止", flush=True)
    finally:
        rec.close()


if __name__ == "__main__":
    main()
