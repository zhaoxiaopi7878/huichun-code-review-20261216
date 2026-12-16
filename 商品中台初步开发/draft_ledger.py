"""管理员只读明细查询。安装、补录使用独立命令 draft_ledger_install.py。"""
import json
import os
from pathlib import Path
import re
import sys

PROJECT = Path(sys.argv[1] if __name__ == "__main__" and len(sys.argv) == 4
               else os.environ.get("TEMU_UPLOAD", "E:/ai工作区/temu-upload"))
sys.path.insert(0, str(PROJECT / "商品上架草稿箱代码"))
import archive_db as db

PAGE = 20
HUB = "d.来源 IN ('中台单件','中台批量','中台历史')"
HAS_QUERY = """EXISTS(SELECT 1 FROM 草稿上架事件 e WHERE e.投递号=d.投递号 AND e.阶段='回读草稿'
                   AND e.响应码=200 AND e.响应 IS NOT NULL
                   AND IF(JSON_VALID(e.响应),JSON_EXTRACT(e.响应,'$.success')=true,FALSE))"""
ROW = f"""
 'id',CAST(d.id AS CHAR),'storeId',d.店铺ID,'storeName',d.店铺名称,'draftId',d.草稿ID,
 'title',d.商品标题,'group',d.图片组,'code',d.商品标识,'listingCode',d.商品独立编码,
 'source',IF({HUB},'hub','history'),'origin',d.来源,'operator',d.操作人,'revision',d.修订号,
 'time',DATE_FORMAT(d.记录时间,'%Y-%m-%d %H:%i:%s'),'timeSource',d.时间来源,
 'verified',d.商品独立编码 IS NOT NULL,'verifiedTime',DATE_FORMAT(d.核验时间,'%Y-%m-%d %H:%i:%s'),
 'imageCount',JSON_LENGTH(d.图片清单),
 'hasQuery',{HAS_QUERY}
"""
SECRET = re.compile(r"cookie|authorization|password|passwd|secret|token|sessionid|apikey|accesskey|signature|密码|凭据",re.I)


def public(value):
    """不将认证字段、文件系统根路径及签名参数发给页面，大整数避免 JS 精度损失。"""
    if isinstance(value, dict):
        return {k: public(v) for k, v in value.items()
                if k not in ('sourceFolder','image_folder') and not SECRET.search(re.sub(r"[-_ ]", "", k))}
    if isinstance(value, list):
        return [public(v) for v in value]
    if type(value) is int and abs(value) > 9007199254740991:
        return str(value)
    if isinstance(value, str) and value.startswith(("https://","http://")) and "?" in value:
        if re.search(r"(?i)(?:sign|credential|accesskey|key-pair-id|token|auth)",value.split("?",1)[1]):
            return value.split("?",1)[0]+"?已隐藏签名"
    return value


def read(sql):
    text = db.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;\n"+sql+"\nROLLBACK;")
    return [json.loads(x) for x in text.split("\n") if x.strip()]


def normalize(row):
    for key in ("verified","hasQuery"):
        row[key] = bool(row[key])
    return row


def valid_store(value):
    return isinstance(value, str) and re.fullmatch("[1-9][0-9]{0,63}", value) is not None


def store_overview():
    # 按店铺编号聚合，重名、改名不影响归属。历史店铺优先显示最近一次留存的非空名称。
    archived = read("""
        WITH ranked AS (
            SELECT 店铺ID,店铺名称,记录时间,商品独立编码,
                   ROW_NUMBER() OVER (PARTITION BY 店铺ID
                                      ORDER BY TRIM(店铺名称)='',记录时间 DESC,id DESC) AS rn
              FROM 草稿上架明细
        )
        SELECT JSON_OBJECT('storeId',店铺ID,'storeName',MAX(IF(rn=1,店铺名称,NULL)),
                           'total',COUNT(*),'verified',COUNT(商品独立编码),
                           'pending',COUNT(*)-COUNT(商品独立编码),
                           'latest',DATE_FORMAT(MAX(记录时间),'%Y-%m-%d %H:%i:%s'))
          FROM ranked GROUP BY 店铺ID ORDER BY MAX(记录时间) DESC,店铺ID;
    """)
    by_id = {s["storeId"]: dict(s, bound=False) for s in archived}
    try:
        from store_health import stores
        bindings = stores()
    except (ImportError, OSError, ValueError):
        # 绑定清单不可读时仍允许查询归档，页面不得将所有历史店铺误报为已解绑。
        return dict(stores=list(by_id.values()), bindingsAvailable=False)
    available = True
    for binding in bindings:
        store_id = binding["id"]
        if not valid_store(store_id):
            available = False
            continue
        store = by_id.setdefault(store_id, dict(storeId=store_id, storeName="", total=0,
                                                verified=0, pending=0, latest=None))
        store["bound"] = True
        store["storeName"] = (binding.get("name") or "").strip() or store["storeName"]
    return dict(stores=list(by_id.values()), bindingsAvailable=available)


def listing(term="", source="", page=1, status="", store_id=None):
    if (not isinstance(term,str) or len(term)>300 or source not in ("","hub","history")
            or status not in ("","pending","verified","missing")
            or type(page) is not int or not 1 <= page <= 1000000):
        raise ValueError("请求参数有误")
    filters = []
    if store_id is not None:
        if not valid_store(store_id):
            raise ValueError("无效店铺编号")
        filters.append(f"d.店铺ID=CONVERT({db.literal(store_id)} USING ascii)")
    if source:
        filters.append(HUB if source=="hub" else "NOT (" + HUB + ")")
    if status:
        filters.append({"pending":"d.商品独立编码 IS NULL","verified":"d.商品独立编码 IS NOT NULL",
                        "missing":"NOT "+HAS_QUERY}[status])
    if term.strip():
        search = db.literal(term.strip())
        columns = "商品标题 商品标识 图片组 商品独立编码 店铺名称 店铺ID 草稿ID 操作人".split()
        filters.append("("+" OR ".join(f"INSTR(CONVERT(d.{col} USING utf8mb4),{search})" for col in columns)+")")
    where = " WHERE "+" AND ".join(filters) if filters else ""
    total, *rows = read(f"""
       SELECT COUNT(*) FROM 草稿上架明细 d {where};
       SELECT JSON_OBJECT({ROW}) FROM 草稿上架明细 d {where}
         ORDER BY d.记录时间 DESC,d.id DESC LIMIT {PAGE} OFFSET {(page-1)*PAGE};
    """)
    if page>1 and not rows:
        return listing(term,source,1,status,store_id)
    return dict(total=total, page=page, pageSize=PAGE, rows=[normalize(d) for d in rows])


def parse_response(text):
    if text is None:
        return None
    try:
        return json.loads(text)
    except (ValueError,TypeError):
        return "非 JSON 响应，原文仅保存在归档库"


def detail(ident, image=None):
    if not isinstance(ident,str) or not re.fullmatch("[1-9][0-9]{0,19}",ident):
        raise ValueError("无效记录")
    if image is not None:
        if type(image) is not int or not 0<=image<=200:
            raise ValueError("无效图片")
        rows = read(f"SELECT JSON_EXTRACT(图片清单,'$[{image}]') FROM 草稿上架明细 WHERE id={ident} AND JSON_LENGTH(图片清单)>{image};")
        if not rows:
            return {"error":"未找到归档原图"}
        return {k:rows[0][k] for k in ("sha256","mime","size")}
    records = read(f"""
       SELECT JSON_OBJECT({ROW},'snapshot',d.商品快照,'manifest',d.图片清单,'verification',d.核验快照)
          FROM 草稿上架明细 d WHERE d.id={ident};
       SELECT JSON_OBJECT('kind',e.阶段,'time',DATE_FORMAT(e.发生时间,'%Y-%m-%d %H:%i:%s'),
                          'httpStatus',e.响应码,'request',e.请求,'response',e.响应)
          FROM 草稿上架事件 e JOIN 草稿上架明细 d ON d.投递号=e.投递号 WHERE d.id={ident} ORDER BY e.序号;
    """)
    if not records:
        return {"error":"未找到草稿上架明细，请刷新列表"}
    row, *events = records
    normalize(row)
    snapshot = row.pop("snapshot")
    product = snapshot.get("product")
    fields = dict(snapshot.get("fields") or {})
    if product:
        fields.update(product.get("fields") or {})
        for label,key in [("商品描述","desc"),("品牌","brand"),("原品码","originalCode"),("原品名","originalName")]:
            if product.get(key):
                fields.setdefault(label, product[key])
    fields["店铺ID"] = row["storeId"]
    for event in events:
        event["response"] = parse_response(event["response"])
    notes = list(snapshot.get("notes",[]))
    if not row["hasQuery"]:
        notes.append("缺少可用的平台详情回读。")
    manifest = row.pop("manifest")
    if not any(img["role"]!="外包装图" for img in manifest):
        notes.append("未留存可核对的商品原图。")
    images = [dict(name=x["name"],role=x["role"],url=f"/draft-ledger-image?id={ident}&index={i}")
              for i,x in enumerate(manifest)]
    row.update(fields=fields,product=product,notes=notes,images=images,events=events)
    return public(row)


def handle(data):
    if not isinstance(data,dict):
        raise ValueError("请求参数有误")
    if data == {"view":"stores"}:
        return store_overview()
    if "id" in data and data.keys() <= {"id","image"}:
        return detail(data["id"],data.get("image"))
    if not valid_store(data.get("storeId")) or not data.keys() <= {"storeId","term","page","source","status"}:
        raise ValueError("请指定要查询的店铺")
    return listing(term=data.get("term",""), source=data.get("source",""), page=data.get("page",1),
                   status=data.get("status",""), store_id=data["storeId"])


if __name__ == "__main__":
    try:
        if len(sys.argv)!=4 or sys.argv[3]!="ledger" or os.environ.get("TEST_DB"):
            raise ValueError("不允许访问正式档案")
        print(json.dumps(handle(json.load(sys.stdin)),ensure_ascii=False))
    except Exception:
        print(json.dumps({"error":"读取草稿上架明细失败，请检查归档数据库和明细表。"},ensure_ascii=False))
