"""商品批次的原子文件、店铺写锁和跨进程限流状态。"""
import errno
import json
import os
import time
from contextlib import ExitStack, contextmanager
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
    try:
        temp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def file_lock(path, wait=True):
    """系统在进程退出时释放锁，包括窗口被强制关闭的情况。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            lock = lambda: msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            lock = lambda: fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            try:
                lock()
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if not wait:
                    raise ValueError(f"该批次的店铺正在采集：{path.parent.name}") from exc
                time.sleep(0.1)
        yield


class RateLimitPaused(Exception):
    pass


class BatchRateLimit:
    def __init__(self, batch):
        self.path = batch / "checkpoints" / "rate_limit.json"
        self.lock = self.path.with_suffix(".lock")
        self.activity = "卖家接口"

    def read(self):
        if self.path.exists():
            return json.loads(self.path.read_bytes())
        return {"until": 0, "strikes": 0}

    def paused(self, state):
        when = datetime.fromtimestamp(state["until"]).isoformat(timespec="seconds")
        return RateLimitPaused(f"批次限流暂停，最早可于 {when} 在原批次续采")

    def start(self):
        """只有手动启动的调度器可以解除上一次运行的暂停。"""
        if self.path.exists():
            with file_lock(self.lock):
                state = self.read()
                if state["strikes"] >= 3:
                    if time.time() < state["until"]:
                        raise self.paused(state)
                    save_json(self.path, {"until": 0, "strikes": 0})

    def record(self, exc, state, recovery):
        now = time.time()
        value = (exc.headers.get("Retry-After", "") if exc.headers else "").strip()
        exc.close()
        strikes = state["strikes"] + 1 if recovery else max(1, state["strikes"])
        try:
            until = now + int(value) if value.isascii() and value.isdigit() else parsedate_to_datetime(value).timestamp()
        except (TypeError, ValueError, OverflowError, OSError):
            until = now + (60 if strikes == 1 else 300)
        state = {"until": max(now, until, state["until"]), "strikes": strikes}
        save_json(self.path, state)
        if strikes >= 3:
            raise self.paused(state)
        print(f"{self.activity} 收到 HTTP 429，批次等待 {max(0, round(state['until'] - now))} 秒", flush=True)

    def request(self, send):
        send_lock = self.path.with_suffix(".request.lock")
        with ExitStack() as stack:
            first_limited = False
            if not self.path.exists():
                try:
                    return send()
                except HTTPError as exc:
                    if exc.code != 429:
                        raise
                    with file_lock(self.lock):
                        first_limited = not self.path.exists()
                        if first_limited:
                            # 发布首个等待时间前预留恢复机会，优先重试原请求。
                            stack.enter_context(file_lock(send_lock))
                        self.record(exc, self.read(), recovery=False)
            if not first_limited:
                stack.enter_context(file_lock(send_lock))
            # 发送锁跨越等待和重试；其他在途请求仍可延长共享冷却期限。
            while True:
                with file_lock(self.lock):
                    state = self.read()
                    if state["strikes"] >= 3:
                        raise self.paused(state)
                    delay = state["until"] - time.time()
                if delay > 0:
                    time.sleep(delay)
                    continue
                try:
                    result = send()
                except HTTPError as exc:
                    if exc.code != 429:
                        raise
                    with file_lock(self.lock):
                        self.record(exc, self.read(), recovery=True)
                    continue
                if state["strikes"]:
                    with file_lock(self.lock):
                        # 同时在途的另一店可能刚收到更长的 Retry-After。
                        if self.read() == state:
                            save_json(self.path, {"until": 0, "strikes": 0})
                return result
