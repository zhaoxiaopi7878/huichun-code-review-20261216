"""基于一次单件计时的草稿投递情景估算。纯计算，不打开店铺、商品库或网络。"""

from collections import deque
from heapq import heappop, heappush
from math import inf, isfinite


# 2026-12-15 一条草稿的实测值，单位为秒。初始化包含程序启停和店铺核验。
COLD = 20.56664
INIT = 6.635945
PAGE = 0.39585
IMAGES = 7.7366
BYTES = 4_558_639
MBITS = 8 * BYTES / 1_000_000
OTHER = COLD - INIT - 2 * PAGE - IMAGES


def _pages(rows):
    return max(1, (rows + 49) // 50)


def project(stores: int, per_store: int, shop_limit: int, product_limit: int, *,
            upload_mbps=100, initial=6, serial_io=0.0):
    """估算每店投递 per_store 条且各店起始草稿数量相同的批次。

    upload_mbps 为所有任务共用的有效上行 Mbps。serial_io 为每条已包含在
    实测中的同步写库秒数，模拟为所有店共用的一条队列，同轮写完才查列表。
    """
    for k, value in (("stores", stores), ("per_store", per_store),
                     ("shop_limit", shop_limit), ("product_limit", product_limit)):
        if type(value) is not int or value < 1:
            raise ValueError(f"{k} 应为正整数")
    if type(initial) is not int or initial < 0:
        raise ValueError("initial 应为非负整数")
    if not isfinite(upload_mbps) or upload_mbps <= 0:
        raise ValueError("upload_mbps 应为正数")
    if not isfinite(serial_io) or not 0 <= serial_io <= OTHER:
        raise ValueError(f"serial_io 应在 0 至 {OTHER:.6f} 秒之间")

    # 单件非传图、非列表耗时中，类目和规格耗时 2.8329 秒。
    pre = min(2.8329, OTHER - serial_io)
    post = OTHER - serial_io - pre
    slots = min(stores, shop_limit)
    waiting = stores - slots
    arrivals = []  # (本轮开始传图的时刻, 该店已投递条数)
    uploading = deque()
    now = progress = writer_free = finished = 0.0
    active = peak = waves = list_pages = 0

    def schedule(ready, done):
        before = _pages(initial + done)
        start = ready + (INIT if done == 0 else 0) + before * PAGE + pre
        heappush(arrivals, (start, done))

    for _ in range(slots):
        schedule(0, 0)
    while arrivals or uploading:
        # 同一时刻所有在传商品等分上行，单件速率不超过样本的含签名平均速率。
        # progress 是共享的每件传输进度（Mbit）。每件大小相同，先开始的先结束。
        rate = min(MBITS / IMAGES, upload_mbps / active) if active else 0
        end = now + (uploading[0][0] - progress) / rate if active else inf
        if arrivals and arrivals[0][0] < end:
            start, done = heappop(arrivals)
            progress += (start - now) * rate
            now = start
            count = min(product_limit, per_store - done)
            uploading.append((progress + MBITS, done, count))
            active += count
            peak = max(peak, active)
            continue

        progress, done, count = uploading.popleft()
        now = end
        active -= count
        waves += 1
        after = _pages(initial + done + count)
        list_pages += _pages(initial + done) + after
        writer_free = max(writer_free, now + post) + count * serial_io
        ready = writer_free + after * PAGE
        finished = max(finished, ready)
        if done + count < per_store:
            schedule(ready, done + count)
        elif waiting:
            waiting -= 1
            schedule(ready, 0)

    jobs = stores * per_store
    return dict(
        seconds=round(finished, 6), jobs=jobs, waves=waves, list_pages=list_pages,
        stores=stores, per_store=per_store, initial=initial,
        shop_limit=shop_limit, product_limit=product_limit, peak_uploads=peak,
        upload_mbps=upload_mbps, upload_bytes=jobs * BYTES,
        upload_floor_seconds=round(jobs * MBITS / upload_mbps, 6),
        serial_io=serial_io, serial_floor_seconds=round(jobs * serial_io, 6),
        assumptions=[
            "单件计时样本含 8 张商品图及 1 张包装图，每店只初始化一次。",
            "同店分轮并行，轮前轮后各查完整列表。按每页 50 条、每页 0.39585 秒估算。",
            "上行按所有在传商品均分，签名和上传合并估算。下行耗时沿用样本，未对下行另设带宽限制。",
            "每条同步写库时间从单件耗时中扣除后串行排队。未计限流、失败重试和登录失效。",
        ],
    )
