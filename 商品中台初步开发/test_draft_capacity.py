"""离线回放草稿流程。仅使用内存店铺，禁止真实平台请求。用项目虚拟环境执行。"""
import asyncio
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path
import json
import os
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
PROJECT = Path(os.environ.get("TEMU_UPLOAD", "E:/ai工作区/temu-upload"))
sys.path.insert(0, str(PROJECT))
from test_batch_upload import Mall, draft_detail
import batch_upload as batch
import save_drafts as drafts
from test_group_cache import PNG

TEMPLATE = json.loads((ROOT / "platform-templates.json").read_text(encoding="utf8"))["20308"]
VALUES = {"成分": "详见商品详情", "商品数量": "1", "容量": "详见商品详情", "预期用途": "详见商品详情",
          "车型": "通用", "主体材质": "钢化玻璃", "功效": "详见商品详情"}
PROPS = [dict(name=p["name"], templatePid=int(p["key"]), pid=p["pid"], refPid=p["ref"],
              values=[dict(value=v["label"], vid=v["id"]) for v in p["values"]])
         for p in TEMPLATE["props"]]


class Receipt:
    def __init__(self):
        self.data = {"stores": {}}

    def event(self, store, status, **data):
        self.data["stores"].setdefault(store, {}).update(status=status, **data)


class Replay(Mall):
    def __init__(self, number, counts):
        super().__init__(str(number))
        self.counts = counts
        self.rows = [dict(productDraftId=i, productName=f"已有{i}") for i in range(1, 7)]
        self.saved = {}

    async def post(self, path, data):
        if path.endswith("/template/query"):
            return {"result": {"properties": PROPS}}
        if path == drafts.SAVE_PATH:
            self.counts["save"] += 1
            key = data["productDraftId"]
            if key not in self.saved:
                self.rows.append(dict(productDraftId=key, productName=data["productName"]))
            self.saved[key] = data
            return {"success": True}
        if path.endswith("/draft/add"):
            self.counts["add"] += 1
        if path.endswith("/product/add"):
            raise AssertionError("不允许正式创建")
        return await super().post(path, data)

    async def result(self, path, data):
        if path == drafts.QUERY_PATH:
            self.counts["query"] += 1
            return draft_detail(self.saved[data["productDraftId"]], self.store)
        assert path.endswith("/draft/pageQuery")
        self.counts["pages"] += 1
        start = (data["page"]-1)*data["pageSize"]
        return dict(total=len(self.rows), pageItems=self.rows[start:start+data["pageSize"]])

    async def draft_list(self):
        return await drafts.DraftClient.draft_list(self)


async def scenario(folder, stores, per_shop):
    counts = Counter()
    images, thumb = batch.image_rows(folder)
    base = dict(类目路径="汽车用品 > 汽车保养 > 外部护理用品 > 抛光研磨材料",
                类目属性="\n".join(k+"="+v for k,v in VALUES.items()), 规格1名称="容量", 规格1值="40g",
                币种="CNY", 敏感类型码=160001, 件数=1, 件数单位码=1, 净含量单位码=5,
                **{"是否敏感(0/1)":1, "净含量数值(g)":40, "供应商价格(元)":35, "建议售价(USD)":35,
                   "长(mm)":55, "宽(mm)":40, "高(mm)":40, "毛重(g)":45, "净重(g)":40})
    for index in range(stores):
        shop = Replay(1000+index, counts)
        for i in range(per_shop):
            key = f"sim-{index}-{i}"
            row = dict(base, 商品标识=key, 商品标题=key, 商品图片标识=key, 店铺ID=shop.store)
            plan = batch.Plan(i+1, row, key, key, [shop.store])
            receipt = Receipt()
            await drafts.save_one(shop, plan, folder, images, dict(row, SKU图文件名=thumb), receipt,
                                  package_path=folder.parent/"pack.png", package_digest="offline")
            state = receipt.data["stores"][shop.store]
            assert state["status"]=="verified" and len(state["expected"]["properties"])==7
            assert len(state["expected"]["detailImages"])==8
            counts["verified"] += 1
        assert len(shop.rows)==6+per_shop
        counts["images"] += len(shop.uploads)
    total = stores*per_shop
    assert counts["verified"] == counts["add"] == total
    assert counts["save"] == counts["query"] == 2*total
    assert counts["images"] == 9*total
    assert counts["pages"] == stores*sum((6+i+49)//50+(6+i+50)//50 for i in range(per_shop))
    return dict(counts)


def replay(full=False):
    with tempfile.TemporaryDirectory() as tmp, open(os.devnull,"w",encoding="utf8") as sink:
        folder = Path(tmp)/"images"
        folder.mkdir()
        for i in range(8):
            (folder/f"轮播图{i+1}.png").write_bytes(PNG)
        (folder.parent/"pack.png").write_bytes(PNG)
        for shops, count in [(50, 20), (50 if full else 1, 1000)]:
            with redirect_stdout(sink):
                result = asyncio.run(scenario(folder, shops, count))
            print(f"离线模拟 {shops} 家店，每店 {count} 件", result)


def test_draft_capacity():
    replay()


if __name__ == "__main__":
    replay(full="--full" in sys.argv)
