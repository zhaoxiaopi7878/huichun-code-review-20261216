"""为商家工具创建自有的 Edge 工作目录。不连接、复制或修改日常浏览器的配置。"""
import os
import re
import subprocess
import time
from pathlib import Path

from collect import ORIGIN
from temu_sessions import pool_path


def profile_path(key):
    if not re.fullmatch("[a-f0-9]{32}", key):
        raise ValueError("请使用工具为本账号分配的目录。")
    root = pool_path().parent / "merchant-profiles"
    root.mkdir(exist_ok=True, parents=True)
    profile = root / key
    profile.mkdir(exist_ok=True)
    if root.resolve() != root.absolute() or profile.resolve() != profile.absolute():
        raise ValueError("不能使用目录链接作为账号目录。")
    return profile


def open_account(key, *, wait_close=False):
    for base in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        if not os.environ.get(base):
            continue
        exe = Path(os.environ[base]) / "Microsoft/Edge/Application/msedge.exe"
        if exe.is_file():
            profile = profile_path(key)
            print("请在新开的账号窗口完成 Temu 登录，看到商品列表后关闭该窗口。", flush=True)
            print("日常使用的 Edge 不用关闭。本工具只管理此账号目录里的 Temu 会话。", flush=True)
            start = time.monotonic()
            browser = subprocess.Popen(
                [str(exe), "--user-data-dir=" + str(profile), "--no-first-run",
                 "--new-window", ORIGIN + "/goods/list"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if wait_close:
                # A duplicate launch can delegate to an existing Edge and exit instantly.
                # Never close that window or attempt a second login on the user's behalf.
                try:
                    status = browser.wait(timeout=900)
                except subprocess.TimeoutExpired:
                    raise ValueError("等待登录窗口超时。") from None
                if status or time.monotonic() - start < 2:
                    raise ValueError("账号窗口已在运行或提前退出。")
                return
            # Edge 的启动进程可能在真实窗口关闭之前就退出，不能依赖 wait()。
            input("确认该账号窗口已关闭后，在这里按回车核验。按 Ctrl+C 可取消：")
            return
    raise ValueError("本机未找到 Microsoft Edge。")
