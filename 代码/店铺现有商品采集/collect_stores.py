"""根据加密数据库的授权店铺清单并发采集。"""
import argparse
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Empty, LifoQueue
from threading import Event

from collect import default_batch
from temu_sessions import store_index
from collection_state import BatchRateLimit, RateLimitPaused


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--saved-login", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--account", help="限定本机授权账号别名")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--resume", action="store_true", help="从当前批次的商品检查点续采")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--import-after", dest="excel_only", action="store_false", help="导出后入库（默认）")
    mode.add_argument("--excel-only", action="store_true", help="仅导出 Excel")
    parser.set_defaults(excel_only=False)
    args = parser.parse_args()
    try:
        stores = store_index(args.account)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    pool = LifoQueue()
    for item in stores.items():
        pool.put(item)
    seen = set(stores)
    args.output_dir = args.output_dir or default_batch(seen if args.resume else ())
    print(f"批次目录：{args.output_dir.resolve()}", flush=True)
    try:
        BatchRateLimit(args.output_dir).start()
    except RateLimitPaused as exc:
        print(exc, file=sys.stderr)
        return 75
    paused = Event()
    worker_env = os.environ.copy()
    worker_env.pop("TEMU_COOKIE", None)
    worker_env["TEMU_BATCH_WORKER"] = "1"

    def worker():
        completed = []
        while not paused.is_set():
            try:
                mall, account = pool.get_nowait()
            except Empty:
                break
            print(f"开始采集 {mall}", flush=True)
            result = subprocess.run(
                [sys.executable, "-u", str(Path(__file__).with_name("collect.py")),
                 "--account", account, "--store-id", mall, "--output-dir", str(args.output_dir),
                 *(["--resume"] if args.resume else []),
                 *(["--excel-only"] if args.excel_only else [])],
                env=worker_env,
            )
            if result.returncode == 75:
                paused.set()
            if result.returncode == 0:
                completed.append(mall)
            print(f"{mall} {'待续采' if result.returncode else '完成'}", flush=True)
        return completed

    with ThreadPoolExecutor(max_workers=3) as threads:
        jobs = [threads.submit(worker) for _ in range(3)]
        completed = {mall for job in jobs for mall in job.result()}
    pending = sorted(seen - completed)
    print(f"完成 {len(completed)}/{len(seen)} 家，待续采店铺：{', '.join(pending) or '无'}")
    return 75 if paused.is_set() else int(bool(pending))


if __name__ == "__main__":
    sys.exit(main())
