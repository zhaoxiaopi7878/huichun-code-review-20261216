#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
抓包日志分析器
  python analyze.py --file logs/session-temu.jsonl            # 全量时间线
  python analyze.py --file ... --grep goods,product,save     # 按关键词筛
  python analyze.py --file ... --detail 12                   # 看第 12 条完整内容
"""

import argparse
import json
import sys
from urllib.parse import urlparse

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

NOISE_HOSTS = (
    "google-analytics.com", "googletagmanager.com", "doubleclick.net",
    "facebook.net", "facebook.com", "hotjar.com", "sentry.io",
    "clarity.ms", "bing.com", "criteo", "tiktok.com", "analytics",
)


def load(path):
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                pass
    out.sort(key=lambda r: r.get("ts_start") or 0)
    return out


def is_noise(rec):
    host = (urlparse(rec.get("url") or "").netloc or "").lower()
    return any(n in host for n in NOISE_HOSTS)


def brief(rec):
    u = urlparse(rec.get("url") or "")
    path = u.path or ""
    if u.query:
        path += "?" + u.query[:60]
    return f"{u.netloc}{path}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True)
    ap.add_argument("--grep", default="", help="逗号分隔关键词，URL 命中任一")
    ap.add_argument("--detail", type=int, default=0, help="打印第 N 条的完整请求/响应")
    ap.add_argument("--no-noise", action="store_true", help="过滤埋点域名")
    ap.add_argument("--all-methods", action="store_true", help="含 GET（默认含）")
    args = ap.parse_args()

    recs = load(args.file)
    if args.no_noise:
        recs = [r for r in recs if not is_noise(r)]
    if args.grep:
        keys = [k.strip().lower() for k in args.grep.split(",") if k.strip()]
        recs = [r for r in recs if any(k in (r.get("url") or "").lower() for k in keys)]

    print(f"共 {len(recs)} 条\n")
    for i, r in enumerate(recs, 1):
        mark = "  "
        if (r.get("method") or "") != "GET":
            mark = "* "
        pd = r.get("postData")
        rb = r.get("resp_body")
        print(f"{mark}{i:>3}. [{r.get('method','?'):<6}] {r.get('status','-')} "
              f"{brief(r)}  "
              f"{'req=' + str(len(pd)) + 'B ' if pd else ''}"
              f"{'resp=' + str(len(rb)) + 'B' if rb else ''}")

    if args.detail:
        i = args.detail
        if 1 <= i <= len(recs):
            r = recs[i - 1]
            print("\n" + "=" * 70)
            print("URL    :", r.get("url"))
            print("METHOD :", r.get("method"), " STATUS:", r.get("status"))
            print("TYPE   :", r.get("type"), " MIME:", r.get("mime"))
            print("\n--- 请求头 ---")
            h = r.get("req_headers") or {}
            for k, v in h.items():
                lk = k.lower()
                if lk in ("cookie",):
                    v = v[:80] + "...(略)"
                print(f"{k}: {v}")
            pd = r.get("postData")
            print("\n--- 请求体 ---")
            print(pd[:8000] if pd else "(空)")
            rb = r.get("resp_body")
            print("\n--- 响应体 ---")
            print(rb[:8000] if rb else "(空)")
        else:
            print(f"\n[!] --detail 超出范围 1..{len(recs)}")


if __name__ == "__main__":
    main()
