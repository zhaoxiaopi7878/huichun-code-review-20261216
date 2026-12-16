"""并发草稿离线测试。HTTP、店铺、回执全部为内存对象，不读取本机授权。"""
import argparse
import asyncio
from collections import Counter
from contextlib import asynccontextmanager, redirect_stdout
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
from time import perf_counter
from urllib.parse import urlsplit
from unittest.mock import patch

from draft_batch import Job, Prepared, batch, dispatch, seller
from test_draft_capacity import Receipt, Replay, VALUES, PNG

# 单件实测各环节的时间（秒）。只用于 --timed 的延时回放。
DELAY = {"children/list": 1.1574/4, "template/query": .7663, "parent/list": .6159,
         "byName/queryOrAdd": .2933, "general_auth/get_signature": 2.5428/9,
         "v3/store_image": 5.1938/9, "draft/add": .3097, "draft/save": .4992,
         "draft/query": .40125, "draft/pageQuery": .39585}


class Response:
    def __init__(self, data, status=200):
        self.data = data
        self.status = status
        self.ok = status == 200

    async def text(self):
        return json.dumps(self.data, ensure_ascii=False)

    async def json(self):
        return self.data

    async def dispose(self):
        pass


class MemoryReceipt(Receipt):
    def save(self):
        pass


class Transport(Replay):
    def __init__(self, store, stats, initial, faults):
        super().__init__(store, stats.counts)
        self.stats = stats
        self.rows = [dict(productDraftId=i+1,productName=f"已有{i}") for i in range(initial)]
        self.faults = set(faults)
        self.inflight = 0
        self.peak = 0
        self.list_reads = 0
        self.list_races = 0
        self.active_writes = 0
        self.requests = Counter()

    async def post(self, url, **options):
        # 仅解析传入的地址，绝不向外发请求。
        path = urlsplit(url).path
        kind = "/".join(path.split("/")[-2:])
        self.requests[kind] += 1
        if kind not in DELAY:
            raise AssertionError(f"意外请求 {kind}")
        assert options["max_redirects"] == 0
        data = options.get("data", {})
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        self.stats.busy += 1
        self.stats.peak = max(self.stats.peak, self.stats.busy)
        self.active_writes += kind in ("draft/save", "draft/add")
        self.list_reads += kind == "draft/pageQuery"
        if self.active_writes and self.list_reads:
            self.list_races += 1
        try:
            await asyncio.sleep(DELAY[kind] if self.stats.timed else 0)
            if kind == "v3/store_image":
                image = options["multipart"]["image"]
                result = await super().post_multipart(url, image["buffer"], image["name"],
                                                       image["mimeType"], options["multipart"]["upload_sign"])
            elif kind in ("draft/pageQuery", "draft/query"):
                result = deepcopy(await super().result(path, data))
                if kind == "draft/query":
                    if "wrong-store" in self.faults:
                        result["supplierId"] = "9999"
                    if "bad-price" in self.faults:
                        result["productSkcList"][0]["productSkuList"][0]["supplierPrice"] += 1
                    if "bad-id" in self.faults:
                        result["productDraftId"] += 1
                    if "missing-detail" in self.faults:
                        result["goodsLayerDecorationVOList"] = []
                elif self.drafts and "missing-list" in self.faults:
                    result["pageItems"] = []
                    result["total"] = 0
                elif self.drafts and data["page"] == 2 and "changed-list" in self.faults:
                    result["total"] += 1
                result = {"success": True, "result": result}
            elif kind == "template/query" and "429" in self.faults:
                return Response({},429)
            elif kind == "draft/save" and "save-fail" in self.faults:
                result = {"success": False, "errorMsg":"模拟保存失败"}
            else:
                result = await super().post(path, data)
                if kind == "template/query":
                    result["result"].update(self.stats.template_fields)
                if kind == "draft/add" and "lost-add" in self.faults:
                    self.faults.remove("lost-add")
                    raise ConnectionError("模拟草稿已创建但未收到响应")
            return Response(result)
        finally:
            self.inflight -= 1
            self.stats.busy -= 1
            self.active_writes -= kind in ("draft/save", "draft/add")
            self.list_reads -= kind == "draft/pageQuery"


class Offline:
    def __init__(self, folder, *, initial=6, faults=None, timed=False):
        self.folder = folder
        self.initial = initial
        self.faults = faults or {}
        self.timed = timed
        self.counts = Counter()
        self.template_fields, self.spec_fields = {}, {}
        self.clients, self.receipts = {}, {}
        self.busy = self.peak = self.opened = self.max_shops = 0
        self.images, self.thumb = batch.image_rows(folder)

    @asynccontextmanager
    async def shop(self, store):
        if "no-auth" in self.faults.get(store, ()):
            raise ValueError("模拟店铺授权异常")
        if store not in self.clients:
            self.clients[store] = Transport(store, self, self.initial, self.faults.get(store, ()))
        self.opened += 1
        self.max_shops = max(self.opened,self.max_shops)
        try:
            await asyncio.sleep(6.635945 if self.timed else 0)
            yield seller.SellerClient(self.clients[store], store)
        finally:
            self.opened -= 1

    @asynccontextmanager
    async def prepare(self, job):
        if "bad-data" in self.faults.get(job.code, ()):
            raise ValueError("模拟资料不全")
        await asyncio.sleep(.4589 if self.timed else 0)
        row = dict(商品标识=job.code, 商品图片标识=job.code, 商品标题=job.title, 店铺ID=job.store,
                   类目路径="汽车用品 > 汽车保养 > 外部护理用品 > 抛光研磨材料",
                   类目属性="\n".join(k+"="+v for k,v in VALUES.items()), 规格1名称="容量", 规格1值="40g",
                   币种="CNY", 敏感类型码=160001, 件数=1, 件数单位码=1, 净含量单位码=5,
                   **{"是否敏感(0/1)":1, "净含量数值(g)":40, "供应商价格(元)":35, "建议售价(USD)":35,
                      "长(mm)":55, "宽(mm)":40, "高(mm)":40, "毛重(g)":45, "净重(g)":40})
        row.update(self.spec_fields)
        plan = batch.Plan(1, row, job.code, job.code, [job.store])
        receipt = self.receipts.setdefault((job.store,job.code),MemoryReceipt())
        if not receipt.data["stores"]:
            receipt.data.update(digest=plan.digest, images="offline")
        try:
            yield Prepared(plan,self.folder,self.images,dict(row, SKU图文件名=self.thumb),receipt,
                           self.folder.parent/"pack.png","offline","offline")
        finally:
            # 大批量只留核验所需字段，图片地址及完整报文已在 save_one 中逐项比对。
            state = receipt.data["stores"].get(job.store,{})
            state.pop("responses",None)
            if state.get("expected"):
                state["expected"] = {"packageSha256":state["expected"].get("packageSha256")}
            if state.get("status")=="verified":
                payload = self.clients[job.store].saved.pop(int(state["draftId"]),None)
                if payload:
                    assert payload["productName"] == job.title
                    assert all(url.startswith("https://img.kwcdn.com/"+job.store+"/") for url in payload["carouselImageUrls"])
                    assert len(payload["goodsLayerDecorationReqs"])==8 and len(payload["productPropertyReqs"])==7

    async def run(self, jobs, shops, items):
        rows = await dispatch(jobs, self.shop, self.prepare, shop_limit=shops, product_limit=items)
        assert not self.opened and not self.busy
        assert all(c.peak<=items and not c.list_races for c in self.clients.values())
        assert self.max_shops<=shops and self.peak<=shops*items
        return rows


def tasks(shops, count):
    # 同一个商品编码跨店重复，且各店从相同草稿条数开始。
    return [Job(str(1000+s),f"sim-{i}",f"模拟商品{i}",1) for s in range(shops) for i in range(count)]


async def sample(folder, shops, count, shop_limit, item_limit, *, timed=False):
    env = Offline(folder,timed=timed)
    jobs = tasks(shops,count)
    start = perf_counter()
    results = await env.run(jobs,shop_limit,item_limit)
    seconds = perf_counter()-start
    assert all(r["status"]=="verified" for r in results),[r for r in results if r["status"]!="verified"][:2]
    assert len({r["draft"] for r in results})==len(jobs)
    for job,r in zip(jobs,results):
        assert r["store"]==job.store and r["code"]==job.code
        assert r["draft"] == env.receipts[(job.store,job.code)].data["stores"][job.store]["draftId"]
    assert env.max_shops==min(shops,shop_limit)
    assert max(c.peak for c in env.clients.values())==min(count,item_limit)
    assert env.counts["add"]==len(jobs) and env.counts["save"]==env.counts["query"]==2*len(jobs)
    expected_pages=shops*sum((6+i+49)//50+(6+min(i+item_limit,count)+49)//50 for i in range(0,count,item_limit))
    assert env.counts["pages"]==expected_pages
    return dict(jobs=len(jobs),limits=[shop_limit,item_limit],peak_shops=env.max_shops,
                peak_per_shop=max(c.peak for c in env.clients.values()),peak_total=env.peak,
                verified=len(results),wall_seconds=round(seconds,3),timed=timed,**env.counts)

async def spec_limits(folder):
    for limit, fields, used in [
        (0, {}, 1),
        ("1", dict(规格2名称="颜色", 规格2值="蓝色"), 2),
        (0, dict(规格1名称="  ", 规格1值=""), 0),
        (1, dict(规格1名称="", 规格1值="", 规格2名称="容量", 规格2值="40g"), 1),
        (False, {}, 1),
    ]:
        env = Offline(folder)
        env.template_fields = dict(inputMaxSpecNum=limit, singleSpecValueNum=30)
        env.spec_fields = fields
        [row] = await env.run(tasks(1,1),1,1)
        client = env.clients["1000"]
        assert client.requests["template/query"] == 1
        if limit is not False and used > int(limit):
            assert row["status"] == "failed" and "sim-0" in row["reason"]
            assert f"已填写 {used} 组" in row["reason"] and f"上限为 {limit} 组" in row["reason"]
            assert set(client.requests) == {"children/list","template/query","draft/pageQuery"}
            assert not client.uploads and not client.drafts and not client.saved
        else:
            assert row["status"] == "verified", row


async def faults(folder):
    five = tasks(1, 5)
    for jobs in (five+[five[0]], five+[Job("1000","another",five[0].title,1)]):
        env = Offline(folder)
        try:
            await env.run(jobs,1,5)
        except ValueError:
            assert not env.clients
        else:
            raise AssertionError("同店重复清单未拦截")
    env = Offline(folder,initial=49,faults={"sim-2":{"bad-data"}})
    rows = await asyncio.wait_for(env.run(five,1,5),timeout=10)
    assert Counter(r["status"] for r in rows)=={"failed":1,"verified":4} and env.counts["pages"]==3
    env = Offline(folder,faults={"1000":{"lost-add"}})
    rows = await env.run(five,1,5)
    assert Counter(r["status"] for r in rows)=={"review":1,"verified":4}
    rows = await env.run(five,1,5)
    assert Counter(r["status"] for r in rows)=={"review":1,"skipped":4} and env.counts["add"]==5
    for receipt in env.receipts.values():
        receipt.data["images"]="changed"
    assert all(r["status"] == "review" for r in await env.run(five,1,5))
    assert env.counts["add"]==5
    for fault in ("bad-id","wrong-store","bad-price","missing-detail","missing-list","save-fail","changed-list"):
        env = Offline(folder,initial=49,faults={"1000":{fault}})
        rows = await env.run(tasks(2,5),2,5)
        assert {r["status"] for r in rows[:5]}=={"review"}, (fault,rows[:5])
        assert {r["status"] for r in rows[5:]}=={"verified"}
    for fault in ("no-auth","429"):
        env = Offline(folder,faults={"1000":{fault}})
        rows = await env.run(tasks(2,10),2,5)
        assert env.counts["add"]==10 and all(r["status"]=="paused" for r in rows[5:10])
        assert all(r["status"]=="verified" for r in rows[10:])


def test_snapshot():
    """用临时中台的同一商品分配两店，覆盖实际清单解析、图片准备和回执分区。"""
    import sqlite3
    import draft_batch as runner
    import draft_from_hub as hub
    from contextlib import closing
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        bindings = [dict(name="甲", id="1000"),dict(name="乙",id="1001")]
        fields = {key: "1" for key in batch.HEADERS}
        fields.update(商品标识="C1", 商品标题="测试", 商品图片标识="C1_示例", 类目属性="车型=通用",
                      规格1名称="颜色", 规格1值="蓝色", 规格2名称="尺码", 规格2值="M", 规格3名称=" ", 规格3值="\t",
                      合规协议URL="https://example.invalid/", 敏感属性="", 币种="CNY", 产地国家="CN",
                      **{"是否敏感(0/1)":"0"})
        p = dict(code="C1",title="测试",stores=["甲","乙"],group="C1_示例",photos=1,fields=fields)
        with closing(sqlite3.connect(root/"local.sqlite")) as db:
            db.executescript("CREATE TABLE products(id INTEGER PRIMARY KEY,rev INTEGER,data TEXT);"
                             "CREATE TABLE media(id INTEGER PRIMARY KEY,owner INTEGER,path TEXT,bytes BLOB);")
            db.execute("INSERT INTO products VALUES(5,2,?)",(json.dumps(p),))
            db.execute("INSERT INTO media VALUES(1,5,'主图.png',?)",(PNG,))
            db.commit()
        path = root/"jobs.json"
        listed = [dict(code="C1",store=b["id"]) for b in bindings]
        path.write_text(json.dumps(listed),encoding="utf8")
        with (patch.object(runner,"HERE",root),patch.object(hub,"HERE",root),
              patch.object(hub,"stores",return_value=bindings),
              patch.object(runner,"REPORTS",root),patch.object(hub,"REPORTS",root),
              patch.object(batch.archive_db,"read",return_value=None) as read,
              patch.object(batch.archive_db,"execute",side_effect=AssertionError("不允许访问数据库"))):
            jobs = runner.manifest(path,bindings)
            data = [runner.stage(job,root/job.store,bindings,root/"pack.png","hash") for job in jobs]
            assert [x.receipt.folder.name for x in data]==["hub-1000","hub-1001"]
            assert data[0].plan is not data[1].plan and data[0].receipt is not data[1].receipt
            assert all(x.plan.row["店铺ID"]==job.store for job,x in zip(jobs,data))
            assert all(x.sku["规格1值"]=="蓝色" and x.sku["规格2值"]=="M" for x in data)
            assert all((x.folder/"主图.png").read_bytes()==PNG for x in data)
            assert read.call_count==4
            for wrong in ([bindings[0]], bindings+[dict(name="甲",id="8888")]):
                try:
                    runner.manifest(path,wrong)
                except ValueError:
                    pass
                else:
                    raise AssertionError("店铺绑定异常未拦截")
            with closing(sqlite3.connect(root/"local.sqlite")) as db:
                db.execute("UPDATE products SET rev=3")
                db.commit()
            try:
                runner.stage(jobs[0],root/"changed",bindings,root/"pack.png","hash")
            except ValueError as exc:
                assert "商品在执行前被修改" in str(exc)
            else:
                raise AssertionError("未拦截商品变动")
            # 预检整批和读取单件都应在复制图片或查询回执前拦截额外规格。
            path.write_text(json.dumps(listed[:1]),encoding="utf8")
            for extra in ({"规格3名称":"材质"}, {"规格3值":"0"}, {"规格10名称":"容量","规格10值":"1L"}):
                product = dict(p,stores=["甲"],fields={**fields,**extra})
                with closing(sqlite3.connect(root/"local.sqlite")) as db:
                    db.execute("UPDATE products SET data=?",(json.dumps(product),))
                    db.commit()
                for check in (lambda: runner.manifest(path,bindings), lambda: hub.snapshot("C1","1000",root/"blocked")):
                    try:
                        check()
                    except ValueError as exc:
                        assert "C1" in str(exc) and "只支持前两组规格" in str(exc)
                    else:
                        raise AssertionError("额外规格未拦截")
                assert not (root/"blocked").exists() and read.call_count==4


def benchmark(mode):
    with tempfile.TemporaryDirectory() as tmp, open(os.devnull,"w",encoding="utf8") as sink:
        folder = Path(tmp)/"images"
        folder.mkdir()
        for i in range(8):
            (folder/f"轮播图{i+1}.png").write_bytes(PNG)
        (folder.parent/"pack.png").write_bytes(PNG)
        # 任意意外的真实网络连接直接失败。
        with asyncio.Runner() as loop, patch("socket.socket.connect",side_effect=AssertionError("禁止联网")):
            if mode == "check":
                test_snapshot()
                with redirect_stdout(sink):
                    loop.run(spec_limits(folder))
                    loop.run(faults(folder))
                print("并发异常与隔离测试通过")
            matrix = {"check":[(1,1),(1,5),(5,1),(5,5),(5,10)],
                      "matrix":[(1,1),(1,5),(5,1),(3,5),(5,5),(5,10),(10,5)],
                      "full":[(5,5)],"timed":[(5,5)]}
            stores, items = {"check":(5,10), "matrix":(50,20), "full":(50,1000),"timed":(5,5)}[mode]
            for shop_limit,item_limit in matrix[mode]:
                with redirect_stdout(sink):
                    data = loop.run(sample(folder,stores,items,shop_limit,item_limit,timed=mode=="timed"))
                print(json.dumps(data),flush=True)


def test_parallel():
    benchmark("check")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode",choices=["check","matrix","full","timed"],default="check")
    benchmark(parser.parse_args().mode)
