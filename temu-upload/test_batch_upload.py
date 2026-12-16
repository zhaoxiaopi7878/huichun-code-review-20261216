"""通过实际入参模板和上架组包逻辑测试，所有平台请求由内存店铺处理。"""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openpyxl import load_workbook
from PIL import Image

import batch_upload as batch
import run_drafts
import save_drafts
import upload
import temu_sessions as vault

STORE_A = "98660000000000002"
STORE_B = "98660000000000001"


def draft_detail(payload, store):
    skus = []
    for sku in payload["productSkcReqs"][0]["productSkuReqs"]:
        sensitive = (sku.get("productSkuWhExtAttrReq") or {}).get("productSkuSensitiveAttrReq")
        limits = (sku.get("productSkuWhExtAttrReq") or {}).get("productSkuSensitiveLimitReq") or {}
        skus.append(dict(sku, productSkuWhExtAttr={"productSkuSensitiveAttr": sensitive,
                                                   "productSkuSensitiveLimit": dict(limits)}))
    return dict(payload, supplierId=store, outerPackageImages=payload["productOuterPackageImageReqs"],
                productWhExtAttr={"productOuterPackage": payload.get("productOuterPackageReq")},
                goodsLayerDecorationVOList=payload["goodsLayerDecorationReqs"],
                productSkcList=[{"productSkuList": skus}], productPropertyList=payload["productPropertyReqs"])


class Mall:
    def __init__(self, store):
        self.store = store
        self.payloads = []
        self.drafts = 0
        self.reject = self.disconnect = False
        self.uploads = []

    async def post(self, path, data):
        if path.endswith("/config/common/category/query"):
            assert data == {"leafCatId": 4, "configItems": [8]}
            return {"success": True, "result": {"matchKnifeTipAngleNotRequired": False}}
        if path.endswith("children/list"):
            names = ["汽车用品", "汽车保养", "外部护理用品", "抛光研磨材料"]
            depth = data.get("parentCatId", 0)
            return {"result": {"categoryNodeVOS": [{"catId": depth + 1, "catName": names[depth]}]}}
        if path.endswith("template/query"):
            return {
                "result": {
                    "properties": [
                        {"name": "车型", "pid": 12, "values": [{"value": "通用", "vid": 7}]},
                        {"name": "品牌名", "pid": 1467, "refPid": 1960, "templatePid": 603900, "values": None},
                    ]
                }
            }
        if path.endswith("/brand/property/value/pageQuery"):
            items = [{"brandNameEn": "GATY", "pid": 1467, "vid": 429100},
                     {"brandNameEn": "HIZA", "pid": 1467, "vid": 428836},
                     {"brandNameEn": "Redecas", "pid": 1467, "vid": 628160, "regCountryName": "德国"},
                     {"brandNameEn": "REDECAS", "pid": 1467, "vid": 72462, "regCountryName": "中国"}]
            return {"success": True, "result": {"total": len(items), "pageItems": [items[data["page"] - 1]]}}
        if path.endswith("parent/list"):
            return {"result": {"parentSpecVOList": [{"parentSpecName": "容量", "parentSpecId": 11}]}}
        if path.endswith("queryOrAdd"):
            return {"result": {"specId": 78}}
        if path.startswith("/general_auth/"):
            return {"signature": "local-test"}
        if path.endswith("draft/add"):
            self.drafts += 1
            return {"result": {"productDraftId": int(self.store) * 1000 + self.drafts}}
        assert path.endswith("/product/add")
        self.payloads.append(data)
        if self.reject:
            self.reject = False
            return {"success": False, "errorCode": 1, "errorMsg": "测试退回"}
        if self.disconnect:
            self.disconnect = False
            raise ConnectionError("测试超时")
        return {"success": True, "result": {"productId": data["productDraftId"]}}

    async def post_multipart(self, path, raw, name, mime, sign):
        assert sign == "local-test" and raw and mime.startswith("image/")
        tag = path.split("=")[-1]
        self.uploads.append((tag, name))
        return {"url": f"https://img.kwcdn.com/{self.store}/{tag}/{name}"}


@pytest.fixture(scope="session")
def archive_database():
    db = batch.archive_db
    name = "temu_archive_test_" + uuid.uuid4().hex
    db.execute(f"CREATE DATABASE {name} CHARACTER SET utf8mb4")
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(db, "DATABASE", name)
            db.execute(db.SCHEMA.read_text(encoding="utf-8"))
            yield
    finally:
        db.execute(f"DROP DATABASE {name}")


@pytest.fixture
def queue(tmp_path, monkeypatch, archive_database):
    inbox = tmp_path / "待办"
    inbox.mkdir()
    conf = tmp_path / "设置.json"
    conf.write_text(json.dumps({"入口目录": str(inbox)}), encoding="utf-8")
    monkeypatch.setattr(batch, "SETTINGS", conf)
    malls = {s: Mall(s) for s in (STORE_A, STORE_B)}

    async def select(self, store):
        if store not in malls:
            raise ValueError("店铺未登录")
        return malls[store]

    monkeypatch.setattr(upload.StoreSessions, "get", select)

    def run(*args):
        return asyncio.run(upload.main(list(args)))

    assert run() == 0  # 首次从配套模板初始化，无平台请求
    path = inbox / batch.BOOK_NAME

    def fill(entries):
        wb = load_workbook(path)
        ws = wb.active
        header = [c.value for c in ws[4]]
        example = dict(zip(header, [c.value for c in ws[5]]))
        ws.delete_rows(5, ws.max_row - 4)
        for prod, group, stores in entries:
            row = dict(
                example,
                商品标识=prod,
                商品图片标识=group,
                店铺ID=stores,
                商品标题=prod,
                类目属性="车型＝通用",
            )
            ws.append([row[k] for k in header])
            folder = inbox / group
            folder.mkdir(exist_ok=True)
            for name in ("主图1.jpg", "轮播图10.jpg", "轮播图2.jpg", "包装1.jpg", "SKU图.png"):
                Image.new("RGB", (12, 12), (0, 65, 80)).save(folder / name)
        wb.save(path)
        wb.close()

    def remaining():
        wb = load_workbook(path)
        keys = [r[0] for r in list(wb.active.values)[4:] if r[0]]
        wb.close()
        return keys

    arc = tmp_path / batch.ARCHIVE
    return SimpleNamespace(
        run=run, fill=fill, remaining=remaining, inbox=inbox, arc=arc, malls=malls, path=path
    )


@pytest.mark.parametrize(("interruption", "first_group"), [
    ("move", "图组甲"), ("mark_done", "图组甲"), ("insert", "图组甲"), ("move", "图组甲_09_GATY"),
    ("none", "图组甲_03_REDECAS"),
])
def test_draft_cookie_pool_routes_two_products_and_resumes(queue, tmp_path, monkeypatch, capsys, interruption, first_group):
    q = queue
    q.fill([("A", first_group, STORE_A + "," + STORE_B), ("B", "图组乙", STORE_B), ("C", "未分配图组", "")])
    library = tmp_path / "独立图库"
    library.mkdir()
    shared_package = library / "外包装图片.jpg"
    Image.new("RGB", (16, 20), "white").save(shared_package)
    package_bytes = shared_package.read_bytes()
    for name in (first_group, "图组乙"):
        (q.inbox / name).rename(library / name)
    (library / "图组乙" / "包装1.jpg").unlink()
    unused = library / "未选图片组"
    unused.mkdir()
    (unused / "主图.jpg").write_bytes(b"untouched")
    scanned = set()
    original_image_rows = batch.image_rows
    def track_image_access(folder):
        scanned.add(folder)
        return original_image_rows(folder)
    monkeypatch.setattr(batch, "image_rows", track_image_access)
    history = library / "上架记录"
    db = batch.archive_db
    source_filter = f"源表标记={db.scope_hash(q.path)}"
    def record_count():
        return int(db.execute(f"SELECT COUNT(*) FROM 上架商品记录表 WHERE {source_filter}"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    reports = tmp_path / "回执"
    for name, value in (("IMAGE_ROOT", library), ("WORKBOOK_PATH", q.path), ("RECEIPT_DIR", reports)):
        monkeypatch.setattr(run_drafts, name, value)
    before = q.path.read_bytes()

    def configure(token_b):
        vault.save_pool({
            STORE_A: f"test=private:A==; mallid={STORE_A}",
            STORE_B: f"test={token_b}; mallid={STORE_B}",
        })

    configure("expired")
    connections = []
    saved = {STORE_A: {}, STORE_B: {}}

    async def new_context(*, extra_http_headers):
        store = extra_http_headers["mallid"]
        cookie = extra_http_headers["Cookie"]
        assert cookie.endswith("mallid=" + store)
        connections.append(store)
        mall = q.malls[store]
        async def post(url, *, max_redirects, data=None, multipart=None):
            assert max_redirects == 0
            path = url.removeprefix(upload.SELLER_HOST)
            status = 200
            if path.endswith("/auth/userInfo"):
                status = 403 if "expired" in cookie else 200
                assert store != STORE_A or "private:A==" in cookie
                result = {"mallList": [{"mallId": STORE_A}, {"mallId": STORE_B}]}
            elif path.endswith("/skc/pageQuery"):
                result = {"pageItems": []}
            elif path.endswith("/draft/pageQuery"):
                items = [{"productDraftId": i, "productName": v["productName"]} for i, v in saved[store].items()]
                result = {"pageItems": items, "total": len(items)}
            elif path.endswith("/draft/save"):
                saved[store][data["productDraftId"]] = data
                result = {}
            elif path.endswith("/draft/query"):
                p = saved[store][data["productDraftId"]]
                result = draft_detail(p, store)
            else:
                assert not path.endswith("/product/add")
                if multipart and upload.PRIV_TAG in path:
                    assert multipart["image"]["buffer"] == package_bytes
                reply = (await mall.post(path, data) if multipart is None else
                         await mall.post_multipart(path, multipart["image"]["buffer"], multipart["image"]["name"],
                                                   multipart["image"]["mimeType"], multipart["upload_sign"]))
                return response(200, reply)
            return response(status, {"success": status == 200, "result": result})
        return SimpleNamespace(post=post, dispose=AsyncMock())

    def response(status, data):
        return SimpleNamespace(status=status, ok=status == 200, text=AsyncMock(return_value=json.dumps(data)),
                               json=AsyncMock(return_value=data), dispose=AsyncMock())

    @asynccontextmanager
    async def driver():
        yield SimpleNamespace(request=SimpleNamespace(new_context=new_context))
    monkeypatch.setattr(save_drafts, "async_playwright", driver)
    assert run_drafts.main(["--dry-run"]) == 0
    assert connections == [] and not reports.exists() and not history.exists()
    assert q.path.read_bytes() == before
    assert run_drafts.main([]) == 1
    assert [v["productName"] for v in saved[STORE_A].values()] == ["A"]
    assert not saved[STORE_B]
    brand = batch.image_brand(first_group)
    if brand:
        book = load_workbook(q.path)
        _, rows = batch.workbook_rows(book)
        assert rows[0][1]["类目属性"] == f"车型＝通用\n品牌名={brand}"
        book.close()
        before = q.path.read_bytes()
    assert record_count() == 0 and q.path.read_bytes() == before
    configure("renewed")
    real_execute = db.execute
    real_rename = Path.rename
    def interrupt_sql(sql):
        if ((interruption == "insert" and "INSERT INTO 上架商品记录表" in sql)
                or (interruption == "mark_done" and "UPDATE 上架商品记录表" in sql)):
            raise OSError("模拟归档库中断")
        return real_execute(sql)
    def interrupt_move(source, dest):
        if interruption == "move" and source == q.path:
            raise PermissionError("模拟共享盘文件占用")
        return real_rename(source, dest)
    with monkeypatch.context() as patch:
        patch.setattr(db, "execute", interrupt_sql)
        patch.setattr(Path, "rename", interrupt_move)
        if interruption == "none":
            assert run_drafts.main([]) == 0
        else:
            with pytest.raises(SystemExit) as error:
                run_drafts.main([])
            assert error.value.code == 1
    assert record_count() == (0 if interruption == "insert" else 3)
    assert q.path.exists() == (interruption not in ("mark_done", "none"))
    output = capsys.readouterr().out
    if brand == "REDECAS":
        assert output.count("同名商标提醒") == 2  # 第一轮仅 A 店可用，第二轮只给 B 店新建
        assert "草稿批次结束，商品 2 件，异常 0 项" in output
        assert output.rindex("同名商标提醒") > output.rindex("入参表已归档")
        warnings = [line for line in output.splitlines() if "优先选择中国注册商标" in line]
        assert len(warnings) == 2
        for store, line in zip((STORE_A, STORE_B), warnings):
            assert f"第 5 行 A，店铺 {store}" in line
            assert line.index("中国 VID=72462") < line.index("德国 VID=628160")
            assert f"草稿 {next(iter(saved[store]))} 已核验" in line
    else:
        assert "同名商标提醒" not in output
    assert run_drafts.main([]) == 0
    assert run_drafts.main([]) == 0
    assert [mall.drafts for mall in q.malls.values()] == [1, 2]
    assert [v["productName"] for v in saved[STORE_B].values()] == ["A", "B"]
    for store, drafts in saved.items():
        for payload in drafts.values():
            outer, = payload["productOuterPackageImageReqs"]
            assert outer["imageUrl"] == f"https://img.kwcdn.com/{store}/{upload.PRIV_TAG}/外包装图片.jpg"
            assert outer["imageUrl"] not in payload["carouselImageUrls"]
            sku = payload["productSkcReqs"][0]["productSkuReqs"][0]
            assert payload["productOuterPackageReq"] == {"packageType": 1, "packageShape": 0}
            assert sku["productSkuWhExtAttrReq"]["productSkuSensitiveAttrReq"] == {
                "isSensitive": 1, "sensitiveList": [160001]}
            layers = payload["goodsLayerDecorationReqs"]
            assert [layer["priority"] for layer in layers] == [0, 1, 2, 3]
            for layer, url in zip(layers, [*payload["carouselImageUrls"], sku["thumbUrl"]], strict=True):
                assert (layer["key"], layer["type"], layer["lang"]) == ("DecImage", "image", "zh")
                assert layer["contentList"] == [{"imgUrl": url, "width": 12, "height": 12}]
                assert url != outer["imageUrl"]
    assert shared_package.read_bytes() == package_bytes
    result = batch.Receipt(reports, "A").data
    state = result["stores"][STORE_B]
    assert state["status"] == "verified"
    raw_save = state["responses"]["/visage-agent-seller/product/draft/save"]
    assert raw_save["httpStatus"] == 200 and json.loads(raw_save["body"])["success"]
    base = state["responses"][save_drafts.SAVE_PATH + "#product"]
    assert json.loads(base["body"])["success"]
    assert base["request"] == dict(raw_save["request"], goodsLayerDecorationReqs=[])
    if brand:
        assert result["sourceProperties"] == f"车型＝通用\n品牌名={brand}"
        assert state["expected"]["brandVid"] == {"GATY": 429100, "REDECAS": 72462}[brand]
        assert raw_save["request"]["productPropertyReqs"][-1]["propName"] == "品牌名"
    assert "private:A==" not in repr(result) + output + capsys.readouterr().out
    assert not list(reports.rglob("*.json"))
    archived, = history.glob("上架入参表_*.xlsx")
    assert not q.path.exists() and archived.read_bytes() == before
    assert (unused / "主图.jpg").read_bytes() == b"untouched"
    assert scanned == {library / first_group, library / "图组乙"}
    assert (library / first_group / "主图1.jpg").is_file()
    assert record_count() == 3
    items = db.execute(f"SELECT 商品标识,店铺ID,归档状态 FROM 上架商品记录表 WHERE {source_filter} "
                       f"AND 归档文件={db.literal(archived)} ORDER BY 商品标识,店铺ID")
    assert set(items.splitlines()) == {f"{key}\t{store}\t已归档" for key,store in
                                       [("A", STORE_A), ("A", STORE_B), ("B", STORE_B)]}


def test_pool_rejects_other_account_and_wrong_store(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    vault.save_account("a", {"123": "mallid=123"})
    with pytest.raises(ValueError, match="其他账号"):
        vault.save_account("b", {"123": "mallid=123"})
    with pytest.raises(ValueError):
        save_drafts.seller.load_pool("b", {"123"})
    for value in ("", "mallid=456", "mallid=123; mallid=123"):
        with pytest.raises(ValueError):
            save_drafts.check_store_cookie("123", value)


@pytest.mark.parametrize(("image_group", "manual_brand", "expected_brand"), [
    ("图组_001_AcMe", None, "AcMe"),
    ("图组_AcMe_001", None, None),
    ("AcMe", None, None),
    ("图组_", None, None),
    ("图组_A1", None, None),
    ("图组_中文", None, None),
    ("图组_AcMe", "手填品牌", "手填品牌"),
    ("图组_001", "手填品牌", "手填品牌"),
])
def test_brand_from_image_group(image_group, manual_brand, expected_brand):
    template = [{"name": "车型"}, {"name": "品牌", "pid": 15, "values": [{"value": "AcMe", "vid": 42}]}]
    rows = [{"属性名": "车型", "属性值": "通用"}]
    if manual_brand:
        rows.append({"属性名": "品牌", "属性值": manual_brand})

    properties = upload.build_properties(template, rows, image_group)
    expected = [("车型", "通用")]
    if expected_brand:
        expected.append(("品牌", expected_brand))
    assert [(p["propName"], p["propValue"]) for p in properties] == expected
    if expected_brand == "AcMe":
        assert (properties[-1]["pid"], properties[-1]["vid"]) == (15, 42)


def test_brand_matches_template_and_store_before_upload(queue):
    q = queue
    q.fill([("A", "窗_09_HIZA", STORE_A), ("B", "鞋_09", STORE_A), ("C", "鞋_09_UNKNOWN", STORE_A)])
    assert q.run() == 1
    assert q.remaining() == ["C"]
    mall = q.malls[STORE_A]
    assert mall.drafts == 2
    first, second = mall.payloads
    brand = first["productPropertyReqs"][-1]
    assert (brand["propName"], brand["propValue"], brand["vid"]) == ("品牌名", "HIZA", 428836)
    assert (brand["pid"], brand["refPid"], brand["templatePid"]) == (1467, 1960, 603900)
    assert [p["propName"] for p in second["productPropertyReqs"]] == ["车型"]


def test_same_brand_is_still_strict_for_product_creation(queue):
    queue.fill([("A", "箱_03_REDECAS", STORE_A)])
    assert queue.run() == 1
    assert queue.remaining() == ["A"]
    assert queue.malls[STORE_A].drafts == 0


def test_draft_brand_validates_store_matches_and_duplicate_vids():
    prop = {"propValue": "REDECAS", "pid": 1467}
    matches = [
        {"pid": 111, "vid": 123, "brandNameEn": "Redecas"},
        {"pid": 1467, "vid": 0, "brandNameEn": "Redecas"},
        {"pid": 1467, "vid": 500, "brandNameEn": "Redecas"},
        {"pid": 1467, "vid": 500, "brandNameEn": "REDECAS"},
    ]
    mall = SimpleNamespace(post=AsyncMock(return_value={"result": {"pageItems": matches, "total": 4}}))
    warnings = []
    asyncio.run(upload.resolve_brand(mall, prop, on_brand_conflict=warnings.append))
    assert prop["vid"] == 500 and prop["propValue"] == "Redecas" and not warnings
    with pytest.raises(ValueError, match="未匹配到"):
        asyncio.run(upload.resolve_brand(mall, dict(prop, propValue="Unknown"), on_brand_conflict=warnings.append))


def test_draft_template_brand_uses_first_and_warns():
    template = [{"name": "品牌", "pid": 8, "values": [
        {"value": "Abc", "vid": 90}, {"value": "ABC", "vid": 5}]}]
    warnings = []
    brand, = asyncio.run(upload.resolve_properties(None, template, [], "图片_ABC",
                                                   on_brand_conflict=warnings.append))
    assert (brand["vid"], brand["propValue"]) == (90, "Abc")
    assert len(warnings) == 1 and warnings[0].index("VID=90") < warnings[0].index("VID=5")
    assert "未识别到中国注册商标" in warnings[0]


def test_draft_template_brand_looks_up_missing_registration_in_store():
    template = [{"name": "品牌名", "pid": 1467, "values": [
        {"value": "Redecas", "vid": 628160}, {"value": "REDECAS", "vid": 72462}]}]
    notices = []
    brand, = asyncio.run(upload.resolve_properties(Mall(STORE_A), template, [], "图片_REDECAS",
                                                   on_brand_conflict=notices.append))
    assert brand["vid"] == 72462 and len(notices) == 1
    assert "优先选择中国注册商标" in notices[0]


def test_draft_multiple_chinese_registrations_preserve_platform_order():
    template = [{"name": "品牌", "pid": 8, "values": [
        {"value": "Abc", "vid": 90, "regCountryName": "德国"},
        {"value": "ABC", "vid": 22, "regCountry": 43},
        {"value": "abc", "vid": 5, "regCountryName": "中国"}]}]
    notices = []
    brand, = upload.build_properties(template, [], "图片_ABC", on_brand_conflict=notices.append)
    assert (brand["vid"], brand["propValue"]) == (22, "ABC")
    assert len(notices) == 1 and "多个中国注册商标" in notices[0]
    assert "中国 VID=22" in notices[0]


def test_brand_alias_is_unique_and_must_exist_in_template():
    rows = batch.attrs("品牌名＝HIZA\n品牌=HIZA")
    template = [{"name": "品牌", "pid": 19, "values": [{"value": "HIZA", "vid": 50}]}]
    props = asyncio.run(upload.resolve_properties(None, template, rows, "图组_GATY"))
    assert [(p["propName"], p["propValue"], p["vid"]) for p in props] == [("品牌", "HIZA", 50)]
    with pytest.raises(ValueError, match="没有品牌属性"):
        upload.build_properties([{"name": "车型"}], rows)


def test_draft_requires_readable_shared_package(tmp_path):
    with pytest.raises(ValueError, match="缺少草稿共用外包装图"):
        save_drafts.read_package_image(tmp_path)
    (tmp_path / "外包装图片.jpg").write_bytes(b"invalid")
    with pytest.raises(ValueError, match="外包装图片无法读取"):
        save_drafts.read_package_image(tmp_path)


def test_legacy_draft_gets_brand_package_and_decoration_once(queue, tmp_path):
    q = queue
    q.fill([("A", "鞋_09_GATY", STORE_A)])
    original = q.path.read_bytes()
    plan, = save_drafts.read_plans(q.inbox)
    assert plan.row["类目属性"] == "车型＝通用\n品牌=GATY"
    assert q.path.read_bytes() == original
    folder = q.inbox / plan.group
    (folder / "SKU图.png").unlink()
    images, sku_name = batch.image_rows(folder)
    old_skus = [{"thumbUrl": "main", "supplierPrice": 3500}]
    old_payload = {"productDraftId": 123, "cat4Id": 4, "productName": "A",
                   "productSkcReqs": [{"productSkuReqs": old_skus}], "goodsLayerDecorationReqs": [],
                   "materialImgUrl": "main", "carouselImageUrls": ["main", "two", "ten"], "productOuterPackageImageReqs": [],
                   "productPropertyReqs": [{"propName": "车型", "propValue": "通用", "vid": 7}]}
    old_expected = save_drafts.expected_fields(old_payload)
    old_expected.pop("brandVid")
    old_expected.pop("detailImages")
    path = "/visage-agent-seller/product/draft/save"
    receipt = batch.Receipt(tmp_path / "回执", "A")
    receipt.row = dict(plan.row, 类目属性="车型＝通用")
    receipt.data.update(digest=plan.digest_with_attrs("车型＝通用"))
    receipt.event(STORE_A, "saved", draftId="123", expected=old_expected,
                  responses={path: {"request": old_payload, "httpStatus": 200, "body": "{}"}})
    receipt = batch.Receipt(tmp_path / "回执", "A")
    assert plan.matches_source(receipt.data)
    plan.row["商品标题"] = "已改标题"
    assert not plan.matches_source(receipt.data)
    plan.row["商品标题"] = "A"
    receipt.row = plan.row
    receipt.data["digest"] = plan.digest
    saved = []
    mall = q.malls[STORE_A]
    Image.new("RGB", (18, 20), "blue").save(q.inbox / "外包装图片.jpg")
    package_path, package_digest = save_drafts.read_package_image(q.inbox)

    async def post(endpoint, data):
        if endpoint == path:
            saved.append(data)
            return {"success": True}
        return await mall.post(endpoint, data)

    async def query(endpoint, data):
        assert endpoint.endswith("/draft/query") and data == {"productDraftId": 123}
        payload = saved[-1] if saved else old_payload
        return draft_detail(payload, STORE_A)

    client = SimpleNamespace(store=STORE_A, post=post, post_multipart=mall.post_multipart,
                             result=query, draft_list=AsyncMock(return_value=[old_payload]))
    for _ in range(2):
        asyncio.run(save_drafts.save_one(client, plan, folder, images, {"SKU图文件名": sku_name}, receipt,
                                        package_path=package_path, package_digest=package_digest))
    first, updated = saved
    assert first == dict(updated, goodsLayerDecorationReqs=[])
    assert mall.uploads == [(upload.PRIV_TAG, "外包装图片.jpg")]
    assert len(updated["productOuterPackageImageReqs"]) == 1
    assert save_drafts.detail_image_urls(updated["goodsLayerDecorationReqs"]) == ["main", "two", "ten"]
    assert dict(updated, productPropertyReqs=updated["productPropertyReqs"][:-1], goodsLayerDecorationReqs=[],
                productOuterPackageImageReqs=[]) == dict(old_payload, productOuterPackageReq={"packageType": 1, "packageShape": 0})
    brand = updated["productPropertyReqs"][-1]
    assert (brand["propName"], brand["propValue"], brand["vid"]) == ("品牌名", "GATY", 429100)
    assert receipt.data["stores"][STORE_A]["status"] == "verified"
    output = batch.write_brand_lines(q.path, original, [plan])
    assert output == q.path.read_bytes()
    book = load_workbook(q.path)
    _, rows = batch.workbook_rows(book)
    assert rows[0][1]["类目属性"] == "车型＝通用\n品牌名=GATY"
    book.close()
    assert batch.write_brand_lines(q.path, output, [plan]) == output
    with pytest.raises(ValueError, match="品牌"):
        save_drafts.check_draft_detail(dict(old_payload, supplierId=STORE_A), STORE_A, "123",
                                       save_drafts.expected_fields(updated))
    detail = asyncio.run(query("/draft/query", {"productDraftId": 123}))
    detail["goodsLayerDecorationVOList"] = []
    with pytest.raises(ValueError, match="详情页装修图片"):
        save_drafts.check_draft_detail(detail, STORE_A, "123", save_drafts.expected_fields(updated))


@pytest.mark.parametrize("interruption", ["none", "rejected", "lost_response", "bad_product", "missing_capacity"])
def test_rebuild_deleted_draft_then_resume_decoration(queue, tmp_path, interruption):
    queue.fill([("A", "图片_09_HIZA", STORE_A)])
    book = load_workbook(queue.path)
    book.active["X5"].value = "液体"
    book.active["Y5"].value = 100.5
    book.save(queue.path)
    book.close()
    Image.new("RGB", (14, 14)).save(queue.inbox / save_drafts.SHARED_PACKAGE)
    package, digest = save_drafts.read_package_image(queue.inbox)
    plan, = save_drafts.read_plans(queue.inbox)
    folder = queue.inbox / plan.group
    images, sku_name = batch.image_rows(folder)
    images = [i for i in images if i["用途"] != "外包装图"]
    sku = dict(plan.row, SKU图文件名=sku_name)
    sku["价格(元)"] = plan.row["SKU价格(元)"]
    reports = tmp_path / "回执"
    receipt = batch.Receipt(reports, plan.key)
    receipt.event(STORE_A, "verified", draftId="123", expected={"title": "A", "brandVid": 999})
    mall = queue.malls[STORE_A]
    stored = {}
    steps = []
    failures = [interruption]

    async def post(url, *, max_redirects, data=None, multipart=None):
        path = url.removeprefix(upload.SELLER_HOST)
        assert not path.endswith("/product/add")
        if path.endswith("/draft/pageQuery"):
            rows = [{"productDraftId": i, "productName": p["productName"]} for i, p in stored.items()]
            reply = {"success": True, "result": {"pageItems": rows, "total": len(rows)}}
        elif path == save_drafts.QUERY_PATH:
            i = data["productDraftId"]
            steps.append(("query", i))
            if i == 123:
                reply = {"success": False, "errorCode": 1000001, "errorMsg": "无权访问"}
            else:
                p = stored[i]
                detail = draft_detail(p, STORE_A)
                if failures == ["missing_capacity"]:
                    failures.clear()
                    detail["productSkcList"][0]["productSkuList"][0]["productSkuWhExtAttr"]["productSkuSensitiveLimit"] = {}
                if failures == ["bad_product"]:
                    failures.clear()
                    detail["outerPackageImages"] = []
                reply = {"success": True, "result": detail}
        elif path == save_drafts.SAVE_PATH:
            i = data["productDraftId"]
            wh = data["productSkcReqs"][0]["productSkuReqs"][0]["productSkuWhExtAttrReq"]
            assert wh["productSkuSensitiveLimitReq"] == {"maxLiquidCapacityHp": 100500}
            assert i != 123
            decorated = bool(data["goodsLayerDecorationReqs"])
            steps.append(("decoration" if decorated else "product", i))
            if decorated and failures == ["rejected"]:
                failures.clear()
                reply = {"success": False, "errorMsg": "模拟装修退回"}
            else:
                stored[i] = data
                if decorated and failures == ["lost_response"]:
                    failures.clear()
                    raise save_drafts.PlaywrightError("timeout")
                reply = {"success": True}
        elif multipart:
            image = multipart["image"]
            reply = await mall.post_multipart(path, image["buffer"], image["name"], image["mimeType"],
                                              multipart["upload_sign"])
        else:
            reply = await mall.post(path, data)
        return SimpleNamespace(status=200, ok=True, text=AsyncMock(return_value=json.dumps(reply)),
                               json=AsyncMock(return_value=reply), dispose=AsyncMock())

    def run():
        receipt = batch.Receipt(reports, plan.key)
        receipt.row = plan.row
        client = save_drafts.DraftClient(SimpleNamespace(post=post), STORE_A, receipt)
        asyncio.run(save_drafts.save_one(client, plan, folder, images, sku, receipt,
                                        package_path=package, package_digest=digest))

    if interruption != "none":
        with pytest.raises(ValueError, match="装修|响应|packaging|敏感属性补充值"):
            run()
        pending = batch.Receipt(reports, plan.key).data["stores"][STORE_A]
        assert pending["status"] == "product_saved" and pending["expected"]["detailImages"] == []
        if interruption in ("bad_product", "missing_capacity"):
            assert all(step != "decoration" for step, _ in steps)
    run()
    run()
    new_id, = stored
    assert mall.drafts == 1 and new_id != 123
    assert steps[:3] == [("query", 123), ("product", new_id), ("query", new_id)]
    assert steps.count(("product", new_id)) == 1
    assert steps.count(("decoration", new_id)) == (2 if interruption == "rejected" else 1)
    assert len(mall.uploads) == 5
    state = batch.Receipt(reports, plan.key).data["stores"][STORE_A]
    assert state["status"] == "verified" and state["draftId"] == str(new_id)
    assert state["expected"]["brandVid"] == 428836 and len(state["expected"]["detailImages"]) == 4
    assert state["responses"][save_drafts.SAVE_PATH + "#product"]["request"] == dict(
        stored[new_id], goodsLayerDecorationReqs=[])


@pytest.mark.parametrize(("error", "rows", "message"), [
    ({"errorCode": 1000001, "errorMsg": "无权访问"}, [{"productDraftId": 123}], "仍在列表"),
    ({"errorCode": 1000001, "errorMsg": "无权访问"}, [{"productDraftId": 789, "productName": "A"}], "同名"),
    ({"errorCode": 1000001, "errorMsg": "登录过期"}, [], "登录过期"),
    ({"errorCode": 500, "errorMsg": "无权访问"}, [], "500"),
])
def test_draft_rebuild_rejects_uncertain_results(error, rows, message):
    client = save_drafts.DraftClient(None, STORE_A)
    client.post = AsyncMock(return_value=dict(error, success=False))
    client.draft_list = AsyncMock(return_value=rows)
    with pytest.raises(ValueError, match=message):
        asyncio.run(save_drafts.locate_draft(client, {"draftId": "123"}, "A"))
    client.post.assert_awaited_once_with(save_drafts.QUERY_PATH, {"productDraftId": 123})
    with pytest.raises(ValueError, match="先核对"):
        asyncio.run(save_drafts.locate_draft(client, {"status": "creating"}, "A"))


def test_draft_rebuild_requires_complete_listing():
    client = save_drafts.DraftClient(None, STORE_A)
    page = {"success": True, "result": {"pageItems": [{"productDraftId": 45}], "total": 2}}
    client.post = AsyncMock(side_effect=[
        {"success": False, "errorCode": 1000001, "errorMsg": "无权访问"}, page, page,
    ])
    with pytest.raises(ValueError, match="分页异常"):
        asyncio.run(save_drafts.locate_draft(client, {"draftId": "123"}, "A"))


@pytest.mark.parametrize("name,field,value", [
    ("液体","液体容量(mL)",None), ("液体","液体容量(mL)",0), ("液体","液体容量(mL)",1.25),
    ("液体","液体容量(mL)","10ml"), ("液体","液体容量(mL)",1000.1),
    ("内电","储电容量(Wh)",100.01), ("纯电","储电容量(Wh)",201),
    ("纯电","储电容量(Wh)",0.0001), ("内电","储电容量(Wh)","NaN"),
    ("刀具","刀具长度(cm)",None), ("刀具","刀尖角度(度)",360.5), ("刀具","刀尖角度(度)",1.5),
])
def test_sensitive_numeric_checks(archive_database, name, field, value):
    row = {"是否敏感(0/1)": 1, "敏感属性": name, "刀具长度(cm)": 10, field: value}
    with pytest.raises(ValueError, match=field.split("(")[0]):
        batch.prepare_logistics(row, batch.archive_db.sensitive_rules())


def test_angle_by_category():
    row = {"productSkuSensitiveLimitReq": {"maxKnifeLengthHp": 100000}}
    mall = Mall(STORE_A)
    with pytest.raises(ValueError, match="刀尖角度"):
        asyncio.run(upload.category_sensitive_limit(mall, 4, row))
    exempt = SimpleNamespace(post=AsyncMock(return_value={"result": {"matchKnifeTipAngleNotRequired": True}}))
    assert asyncio.run(upload.category_sensitive_limit(exempt, 4, row)) == {"maxKnifeLengthHp": 100000}


def test_sensitive_fields_follow_headers_when_columns_move(queue):
    queue.fill([("A", "图组", STORE_A)])
    book = load_workbook(queue.path)
    sheet = book.active
    sheet["X5"].value = "液体"
    sheet["Y5"].value = 125.5
    book.save(queue.path)
    current, = save_drafts.read_plans(queue.inbox)
    assert current.stores == [STORE_A]
    assert current.sensitive_limit == {"maxLiquidCapacityHp": 125500}
    assert current.row["净含量数值(g)"] == 40
    # 旧版把敏感补充列放在店铺 ID 之后。相同数据仅移动列时应沿用原回执。
    for row in (4, 5):
        cells = sheet[row][24:35]
        values = [cell.value for cell in cells]
        for cell, value in zip(cells, values[4:] + values[:4], strict=True):
            cell.value = value
    book.save(queue.path)
    book.close()
    previous, = save_drafts.read_plans(queue.inbox)
    assert previous.stores == current.stores
    assert previous.row == current.row
    assert previous.sensitive_limit == current.sensitive_limit
    assert previous.digest == current.digest


def test_legacy_liquid_cannot_fall_back_to_weight(queue):
    queue.fill([("A", "图组", STORE_A)])
    book = load_workbook(queue.path)
    book.active.delete_cols(25, 4)
    book.active["X4"].value = "敏感类型码"
    book.active["X5"].value = 140001
    book.save(queue.path)
    book.close()
    with pytest.raises(ValueError, match="第 5 行 A.*液体容量"):
        save_drafts.read_plans(queue.inbox)
    assert queue.run() == 1 and queue.malls[STORE_A].drafts == 0


def test_sensitive_dictionary_and_fixed_package_end_to_end(queue, monkeypatch):
    db = batch.archive_db
    assert db.DATABASE.startswith("temu_archive_test_")
    expected = {"普货": None, "纯电": 110001, "内电": 120001, "磁性": 130001, "液体": 140001,
                "粉末": 150001, "膏体": 160001, "刀具": 170001}
    assert db.sensitive_codes() == {k: v for k, v in expected.items() if v is not None}
    queue.fill([(name, f"图组_{i}", STORE_A) for i, name in enumerate(expected)])
    book = load_workbook(queue.path)
    sheet = book.active
    assert (sheet["W4"].value, sheet["X4"].value) == ("是否敏感(0/1)", "敏感属性")
    assert (sheet["W5"].value, sheet["X5"].value) == (1, "膏体")
    assert sheet.tables["ManualProducts"].column_names == [c.value for c in sheet[4]]
    assert {"敏感类型码", "包装形状", "包装类型"}.isdisjoint(batch.HEADERS)
    flag, types, *other = sheet.data_validations.dataValidation
    assert len(other) == 4
    assert tuple(c.value for c in sheet[4][24:28]) == batch.LIMIT_COLUMNS
    assert sheet["AC4"].value == "净含量数值(g)" and sheet["AI4"].value == "店铺ID"
    assert sheet["AI5"].value == STORE_A
    for col, validation in zip(("Y", "Z", "AA", "AB"), other, strict=True):
        assert f"{col}5" in validation and validation.promptTitle == sheet[f"{col}4"].value
    assert "W5" in flag and flag.formula1 == '"0,1"'
    assert "X5" in types and set(types.formula1.strip('"').split(",")) == set(expected) - {"普货"}
    for i, name in enumerate(expected, 5):
        sheet.cell(i, 23).value = int(name != "普货")
        sheet.cell(i, 24).value = name if name != "普货" else None
        for field, value in {"Y": 125.5, "Z": 2.345, "AA": 12.3, "AB": 92}.items():
            sheet[f"{field}{i}"] = value  # 只应读取当前类型的字段
    book.save(queue.path)
    book.close()
    # 仅修改隔离测试库，确认新批次确实查询数据库。
    db.execute("UPDATE 敏感类型码字典 SET 敏感类型码=140099 WHERE 敏感属性='液体'")
    try:
        plans = save_drafts.read_plans(queue.inbox)
        assert plans[4].row["敏感类型码"] == 140099
        assert plans[4].sensitive_limit == {"maxLiquidCapacityHp": 125500}
    finally:
        db.execute("UPDATE 敏感类型码字典 SET 敏感类型码=140001 WHERE 敏感属性='液体'")
    calls = []
    get_rules = db.sensitive_rules
    monkeypatch.setattr(db, "sensitive_rules", lambda: calls.append(1) or get_rules())
    assert queue.run() == 0
    assert len(calls) == 1
    payloads = queue.malls[STORE_A].payloads
    assert len(payloads) == len(expected)
    for p in payloads:
        code = expected[p["productName"]]
        sku = p["productSkcReqs"][0]["productSkuReqs"][0]
        assert sku["productSkuWhExtAttrReq"]["productSkuSensitiveAttrReq"] == (
            {"isSensitive": 0} if code is None else {"isSensitive": 1, "sensitiveList": [code]})
        expected_limits = {
            "纯电": {"maxBatteryCapacityHp": 2345}, "内电": {"maxBatteryCapacityHp": 2345},
            "液体": {"maxLiquidCapacityHp": 125500},
            "刀具": {"maxKnifeLengthHp": 123000, "knifeTipAngle": {"degrees": 92}},
        }
        assert sku["productSkuWhExtAttrReq"]["productSkuSensitiveLimitReq"] == expected_limits.get(p["productName"], {})
        assert p["productOuterPackageReq"] == {"packageType": 1, "packageShape": 0}
        detail = draft_detail(p, STORE_A)
        save_drafts.check_draft_detail(detail, STORE_A, str(p["productDraftId"]), save_drafts.expected_fields(p))
        if code == 140001:
            limits = detail["productSkcList"][0]["productSkuList"][0]["productSkuWhExtAttr"]["productSkuSensitiveLimit"]
            limits["maxLiquidCapacity"] = 125
            save_drafts.check_draft_detail(detail, STORE_A, str(p["productDraftId"]), save_drafts.expected_fields(p))
            limits.pop("maxLiquidCapacityHp")
            with pytest.raises(ValueError, match="敏感属性补充值"):
                save_drafts.check_draft_detail(detail, STORE_A, str(p["productDraftId"]), save_drafts.expected_fields(p))
    values = db.execute(f"SELECT `是否敏感(0/1)`,敏感类型码,包装类型,包装形状 FROM listing_archive_item "
                        f"WHERE scope_hash={db.scope_hash(queue.arc)} AND 商品标识='液体'")
    assert values == "1\t140001\t1\t0"
    snapshot = save_drafts.expected_fields(p)
    detail["productWhExtAttr"]["productOuterPackage"] = {"packageType": 0, "packageShape": 2}
    with pytest.raises(ValueError, match="外包装类型或形状"):
        save_drafts.check_draft_detail(detail, STORE_A, str(p["productDraftId"]), snapshot)
    detail = draft_detail(p, STORE_A)
    detail["productSkcList"][0]["productSkuList"][0]["productSkuWhExtAttr"] = {}
    with pytest.raises(ValueError, match="敏感属性"):
        save_drafts.check_draft_detail(detail, STORE_A, str(p["productDraftId"]), snapshot)


@pytest.mark.parametrize("bad", [None, "未知", 160001, "液体,膏体", "普货"])
def test_unknown_sensitive_attribute_blocks_draft_before_upload(queue, bad):
    queue.fill([("A", "图组", STORE_A)])
    book = load_workbook(queue.path)
    book.active["X5"].value = bad
    book.save(queue.path)
    book.close()
    with pytest.raises(ValueError, match="第 5 行 A.*敏感属性"):
        save_drafts.read_plans(queue.inbox)
    assert queue.malls[STORE_A].drafts == 0


@pytest.mark.parametrize("bad", [None, 2, "敏感"])
def test_sensitive_flag_is_required_even_with_a_valid_attribute(queue, bad):
    queue.fill([("A", "图组", STORE_A)])
    book = load_workbook(queue.path)
    book.active["W5"].value = bad
    book.save(queue.path)
    book.close()
    with pytest.raises(ValueError, match="第 5 行 A.*是否敏感"):
        save_drafts.read_plans(queue.inbox)


def test_non_sensitive_flag_takes_precedence_over_leftover_text(queue, monkeypatch):
    queue.fill([("A", "图组", STORE_A)])
    book = load_workbook(queue.path)
    book.active["W5"].value = "0"
    assert book.active["X5"].value == "膏体"
    book.save(queue.path)
    book.close()
    monkeypatch.setattr(batch.archive_db, "sensitive_rules", lambda: pytest.fail("非敏感品无需查码"))
    plan, = save_drafts.read_plans(queue.inbox)
    assert plan.row["是否敏感(0/1)"] == 0 and plan.row["敏感类型码"] is None
    assert queue.run() == 0
    payload, = queue.malls[STORE_A].payloads
    sku = payload["productSkcReqs"][0]["productSkuReqs"][0]
    assert sku["productSkuWhExtAttrReq"]["productSkuSensitiveAttrReq"] == {"isSensitive": 0}


def test_legacy_sheet_uses_fixed_package_and_matches_existing_receipt(queue):
    queue.fill([("A", "图组", STORE_A)])
    book = load_workbook(queue.path)
    book.active.delete_cols(25, 4)
    for index, field, value in [(24, "敏感类型码", 150001), (32, "包装类型", 0), (33, "包装形状", 2)]:
        book.active.cell(4, index).value = field
        book.active.cell(5, index).value = value
    book.save(queue.path)
    book.close()
    plan, = save_drafts.read_plans(queue.inbox)
    assert (plan.row["敏感类型码"], plan.row["包装类型"], plan.row["包装形状"]) == (150001, 1, 0)
    receipt = {"digest": plan.digest_with_attrs(plan.row["类目属性"], [0, 2]),
               "sourcePackage": [0, 2], "sourceProperties": plan.row["类目属性"]}
    assert plan.matches_source(receipt)
    plan.row["敏感类型码"] = 140001
    assert not plan.matches_source(receipt)
    assert queue.run() == 0
    p, = queue.malls[STORE_A].payloads
    assert p["productOuterPackageReq"] == {"packageType": 1, "packageShape": 0}
    sku = p["productSkcReqs"][0]["productSkuReqs"][0]
    assert sku["productSkuWhExtAttrReq"]["productSkuSensitiveAttrReq"]["sensitiveList"] == [150001]


def test_batch_two_stores_and_two_products(queue):
    q = queue
    q.fill([("A", "图组甲", STORE_A + "," + STORE_B + "," + STORE_A), ("B", "图组乙", STORE_B)])
    before = q.path.read_bytes()
    assert q.run("--dry-run") == 0
    assert before == q.path.read_bytes() and not any(m.payloads for m in q.malls.values())
    assert q.run() == 0
    assert q.remaining() == []
    assert [p["productName"] for p in q.malls[STORE_A].payloads] == ["A"]
    assert [p["productName"] for p in q.malls[STORE_B].payloads] == ["A", "B"]
    p = q.malls[STORE_A].payloads[0]
    assert p["goodsLayerDecorationReqs"] == []
    assert [s.split("/")[-1] for s in p["carouselImageUrls"]] == [
        "主图1.jpg",
        "轮播图2.jpg",
        "轮播图10.jpg",
    ]
    assert "private" in p["productOuterPackageImageReqs"][0]["imageUrl"]
    sku = p["productSkcReqs"][0]["productSkuReqs"][0]
    assert sku["thumbUrl"].endswith("/SKU图.png") and sku["supplierPrice"] == 3500
    assert p["productDraftId"] == int(STORE_A) * 1000 + 1
    assert p["productPropertyReqs"][0]["vid"] == 7
    assert not (q.inbox / "图组甲").exists()
    assert (q.arc / "A/图片/主图1.jpg").is_file()
    receipt = batch.Receipt(q.arc, "A").data
    assert receipt["archive"] == "done" and set(receipt["stores"]) == {STORE_A, STORE_B}
    assert not list(q.arc.rglob("*.json"))
    db = batch.archive_db
    product = db.execute(f"SELECT 商品标题 FROM listing_archive_item WHERE scope_hash={db.scope_hash(q.arc)} AND 商品标识='A'")
    assert product == "A"
    assert q.run() == 0 and len(q.malls[STORE_B].payloads) == 2


def test_partial_failure_skips_successful_store_and_reuses_draft(queue):
    q = queue
    q.fill([("A", "甲", STORE_A + "," + STORE_B), ("B", "乙", STORE_A)])
    q.malls[STORE_B].reject = True
    assert q.run() == 1 and q.remaining() == ["A"]
    assert (q.inbox / "甲").exists() and not (q.inbox / "乙").exists()
    assert q.run() == 0 and not q.remaining()
    assert [p["productName"] for p in q.malls[STORE_A].payloads] == ["A", "B"]
    payloads = q.malls[STORE_B].payloads
    assert len(payloads) == 2 and q.malls[STORE_B].drafts == 1
    assert payloads[0]["productDraftId"] == payloads[1]["productDraftId"]


def test_listing_code_and_shop_history(queue):
    db = batch.archive_db
    group = "YP-A_车窗_01_HIZA"
    def history():
        return db.execute(f"""SELECT l.商品独立编码,r.店铺ID,r.平台编号,r.记录时间
           FROM 已上架商品 l JOIN 已上架商品回执 r USING (商品档案ID)
           WHERE l.商品图片标识={db.literal(group)} ORDER BY r.记录时间,r.平台编号""").splitlines()

    def save(key, shop, draft, title="同一商品", images="a"):
        receipt = batch.Receipt(queue.arc, key)
        receipt.row = {"商品标题": title, "商品图片标识": group, "店铺ID": shop}
        receipt.data["images"] = images * 64
        receipt.event(shop, "saved", draftId=draft)
        before = history()
        receipt.event(shop, "verified", draftId=draft)
        return before

    assert not save("first", STORE_A, "201")
    first, = history()
    code = first.split("\t")[0]
    assert code.startswith(group + "_") and len(code.split("_")[-2]) == 14
    assert code.split("_")[-1].isdigit()
    save("first", STORE_A, "201")
    assert history() == [first]
    save("another-key", STORE_B, "202")
    save("first", STORE_A, "203")
    assert len(history()) == 3 and all(row.startswith(code+"\t") for row in history())
    save("new-title", STORE_A, "204", title="不同商品")
    save("new-pictures", STORE_B, "205", images="b")
    rows = history()
    assert len(rows) == 5 and len({row.split("\t")[0] for row in rows}) == 3
    db.install_listings()
    assert history() == rows


@pytest.mark.parametrize("confirmed", [True, False])
def test_unknown_response_requires_reconciliation(queue, confirmed):
    q = queue
    q.fill([("A", "甲", STORE_A)])
    mall = q.malls[STORE_A]
    mall.disconnect = True
    assert q.run() == q.run() == 1 and len(mall.payloads) == 1
    args = (
        ["--confirm-created", "A", STORE_A, "90089"]
        if confirmed
        else ["--confirm-not-created", "A", STORE_A]
    )
    assert q.run(*args) == 0
    assert q.run() == 0 and not q.remaining()
    assert len(mall.payloads) == (1 if confirmed else 2)


def test_archive_recovery_after_workbook_replace_failure(queue, monkeypatch):
    q = queue
    q.fill([("A", "甲", STORE_A)])
    with monkeypatch.context() as patch:

        def locked(*args):
            raise PermissionError("Excel 锁定")

        patch.setattr(batch, "remove_rows", locked)
        with pytest.raises(PermissionError):
            q.run()
    assert q.remaining() == ["A"] and (q.arc / "A/图片").is_dir()
    assert q.run() == 0 and not q.remaining() and len(q.malls[STORE_A].payloads) == 1


def test_invalid_rows_do_not_block_others(queue):
    q = queue
    q.fill(
        [
            ("A", "相同", STORE_A),
            ("B", "相同", STORE_B),
            ("C", "缺图", STORE_A),
            ("D", "丁", "1，2"),
            ("E", "戊", ""),
            ("F", "己", STORE_A),
        ]
    )
    (q.inbox / "缺图").rename(q.inbox / "临时缺图")
    assert q.run() == 1
    assert q.remaining() == ["A", "B", "C", "D", "E"]
    assert len(q.malls[STORE_A].payloads) == 1 and not q.malls[STORE_B].payloads


def test_no_wrong_store_fallback_and_only_filter(queue):
    q = queue
    q.fill([("A", "甲", STORE_B), ("B", "乙", STORE_A)])
    del q.malls[STORE_B]
    assert q.run("--only", "A") == 1
    assert not q.malls[STORE_A].payloads and q.remaining() == ["A", "B"]
    assert q.run("--only", "B") == 0 and q.remaining() == ["A"]


def test_archive_conflict_does_not_submit(queue):
    q = queue
    q.fill([("A", "甲", STORE_A)])
    (q.arc / "A").mkdir(parents=True)
    assert q.run() == 1 and q.remaining() == ["A"] and not q.malls[STORE_A].payloads


def test_recover_after_folder_move_before_receipt(queue, monkeypatch):
    q = queue
    q.fill([("A", "甲", STORE_A)])
    original = batch.Receipt.save

    def interrupted(receipt):
        if receipt.data.get("archive") == "done":
            raise OSError("模拟归档中断")
        original(receipt)

    with monkeypatch.context() as patch:
        patch.setattr(batch.Receipt, "save", interrupted)
        assert q.run() == 1
    assert (q.arc / "A/图片").is_dir() and q.remaining() == ["A"]
    assert q.run() == 0 and q.remaining() == [] and len(q.malls[STORE_A].payloads) == 1


def test_changed_images_after_partial_success(queue):
    q = queue
    q.fill([("A", "甲", STORE_A + "," + STORE_B)])
    q.malls[STORE_B].reject = True
    assert q.run() == 1
    Image.new("RGB", (12, 12), "red").save(q.inbox / "甲/主图1.jpg")
    assert q.run() == 1 and q.remaining() == ["A"]
    assert all(len(m.payloads) == 1 for m in q.malls.values())


def test_concurrent_runs_do_not_send(queue):
    q = queue
    q.fill([("A", "甲", STORE_A)])
    with batch.batch_lock(q.arc):
        with pytest.raises((ValueError, OSError)):
            q.run()
    assert not q.malls[STORE_A].payloads


def test_decimal_currency_and_large_ids():
    assert upload._scaled("19.99", 100) == 1999
    assert upload._scaled("2.003", 1000) == 2003
    assert upload._i("90071992547409931") == 90071992547409931


def test_store_sessions_only_use_target_from_database(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("TEMU_COOKIE", "mallid=999")
    vault.save_account("a", {STORE_A: f"mallid={STORE_A}", STORE_B: f"mallid={STORE_B}"})
    vault.save_account("b", {"999": "mallid=999"})
    verified = AsyncMock(return_value=object())
    monkeypatch.setattr(upload.seller, "verified_client", verified)

    async def run():
        async with AsyncExitStack() as stack:
            sessions = upload.StoreSessions("a", stack)
            sessions.driver = object()
            client = await sessions.get(STORE_B)
            assert await sessions.get(STORE_B) is client
            verified.assert_awaited_once_with(sessions.driver, stack, STORE_B, f"mallid={STORE_B}")
            with pytest.raises(ValueError, match="目标店铺"):
                await sessions.get("999")
            assert len(sessions.clients) == 1

    asyncio.run(run())


def test_folder_guard_and_empty_config(tmp_path, monkeypatch):
    conf = tmp_path / "设置.json"
    monkeypatch.setattr(batch, "SETTINGS", conf)
    for value in ("", "relative", str(tmp_path / "不存在")):
        conf.write_text(json.dumps({"入口目录": value}), encoding="utf8")
        with pytest.raises(ValueError):
            batch.configured_folder()
    for bad in ("..", "../其他", "D:\\照片", "a/b", "NUL"):
        with pytest.raises(ValueError):
            batch.safe_name(bad, "图片组")


def test_wrong_store_blocks_access_and_disposes_request():
    async def run():
        request = SimpleNamespace(dispose=AsyncMock(), post=AsyncMock())
        factory = AsyncMock(return_value=request)
        driver = SimpleNamespace(request=SimpleNamespace(new_context=factory))
        async with AsyncExitStack() as stack:
            with pytest.raises(ValueError, match="mallid"):
                await upload.seller.verified_client(driver, stack, STORE_A, f"mallid={STORE_B}")
            factory.assert_not_awaited()
            request.post.return_value = SimpleNamespace(
                ok=True, dispose=AsyncMock(),
                json=AsyncMock(return_value={"success": True, "result": {"mallList": [{"mallId": STORE_B}]}}))
            with pytest.raises(ValueError, match="店铺清单"):
                await upload.seller.verified_client(driver, stack, STORE_A, f"mallid={STORE_A}")
            assert request.post.await_count == 1
            assert request.post.await_args.kwargs["max_redirects"] == 0
        request.dispose.assert_awaited_once()

    asyncio.run(run())


def test_entry_points_do_not_route_by_browser_or_choose_random_store():
    for args in (["--mysql"], ["--cdp", "http://invalid.local"], ["--store-id", STORE_A]):
        with pytest.raises(SystemExit) as exc:
            asyncio.run(upload.main(args))
        assert exc.value.code == 2

def test_legacy_products_require_explicit_authorized_store(monkeypatch):
    row = {"商品标识": "local", "属性": [], "SKU": [], "图片": []}
    monkeypatch.setattr(upload, "read_products", lambda *_: [row])
    get = AsyncMock(return_value=object())
    process = AsyncMock(return_value={"ok": True, "dry_run": True})
    monkeypatch.setattr(upload.StoreSessions, "get", get)
    monkeypatch.setattr(upload, "process_one", process)
    assert asyncio.run(upload.main(["--mysql", "--store-id", STORE_A, "--dry-run"])) == 0
    get.assert_awaited_once_with(STORE_A)
    assert process.await_args.args[0] is get.return_value


def test_legacy_draft_entry_missing_store_stops_before_platform(tmp_path, monkeypatch):
    import sys
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("TEMU_COOKIE", f"mallid={STORE_A}")
    vault.save_account("demo", {STORE_B: f"mallid={STORE_B}"})
    (tmp_path / batch.BOOK_NAME).write_bytes(b"local")
    monkeypatch.setattr(save_drafts, "read_plans", lambda *a, **k: [SimpleNamespace(stores=[STORE_A])])
    monkeypatch.setattr(save_drafts, "read_package_image", lambda *_: ("sample", "hash"))
    def unexpected_driver():
        pytest.fail("unauthorized store should not start a request client")
    monkeypatch.setattr(save_drafts, "async_playwright", unexpected_driver)
    monkeypatch.setattr(sys, "argv", ["save_drafts.py", "--inbox", str(tmp_path)])
    with pytest.raises(SystemExit) as exc:
        save_drafts.main()
    assert exc.value.code == 2
