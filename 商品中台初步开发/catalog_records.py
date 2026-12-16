"""Read the optional originals and the confirmed listing ledger, without platform calls."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[1]) / "商品上架草稿箱代码"))
import archive_db as db


def records(sql):
    return [json.loads(line) for line in db.execute(sql).split("\n") if line]


def originals(codes):
    if not db.execute("""SELECT 1 FROM information_schema.tables
                         WHERE table_schema=DATABASE() AND table_name='原品库'"""):
        return None
    name = "原品名" if db.execute("""SELECT 1 FROM information_schema.columns WHERE table_schema=DATABASE()
                                    AND table_name='原品库' AND column_name='原品名'""") else "NULL"
    matches = []
    for i in range(0, len(codes), 500):
        keys = ",".join(db.literal(c) for c in codes[i:i+500])
        matches.extend(records(f"""
            SELECT JSON_OBJECT('code',原品码,'cid',类目ID,'attributes',类目属性,'originalName',{name})
              FROM 原品库 WHERE 原品码 IN ({keys})"""))
    return matches


def listings(query):
    if query.get("id"):
        # Return only business fields. Omit the request and account records.
        columns = ("商品标题 类目路径 类目属性 SKU编码 库存 长(mm) 宽(mm) 高(mm) 毛重(g) 净重(g) "
                   "SKU价格(元) 供应商价格(元) 建议售价(USD) 币种 规格1名称 规格1值 规格2名称 规格2值 "
                   "产地国家 产地地区ID 净含量数值(g) 净含量单位码 件数 件数单位码 是否敏感(0/1) "
                   "合规协议版本 合规协议URL").split()
        fields = ",".join(f"'{col}',i.`{col}`" for col in columns)
        rows = records(f"""
            SELECT JSON_OBJECT('title',l.商品标题,'group',l.商品图片标识,'code',l.商品独立编码,
                   'fields',JSON_OBJECT({fields},'敏感属性',d.敏感属性))
              FROM 已上架商品 l JOIN listing_archive_item i ON i.id=l.商品档案ID
              LEFT JOIN 敏感类型码字典 d ON i.敏感类型码=d.敏感类型码
             WHERE l.商品档案ID={db.literal(query['id'])}""")
        return rows[0] if rows else {"error":"未找到上架商品，请刷新列表"}
    try:
        from store_health import stores
        names = {s["id"]: s["name"] for s in stores()}
    except Exception:
        names = {}
    term = query["term"]
    criteria = []
    if term:
        text = db.literal(term)
        shops = [db.literal(k) for k, v in names.items() if term.casefold() in (v or "").casefold()]
        by_shop = " OR m.店铺ID IN (" + ",".join(shops) + ")" if shops else ""
        criteria.append(f"""(INSTR(l.商品独立编码,{text}) OR INSTR(l.商品标题,{text})
           OR EXISTS(SELECT 1 FROM 已上架商品回执 m WHERE m.商品档案ID=l.商品档案ID
                    AND (INSTR(CONVERT(m.店铺ID USING utf8mb4),{text}) {by_shop})))""")
    if query.get("before"):
        anchor = db.literal(query["before"])
        criteria.append(f"""(l.上架时间,l.商品档案ID) <
              (SELECT 上架时间,商品档案ID FROM 已上架商品 WHERE 商品档案ID={anchor})""")
    where = "WHERE "+" AND ".join(criteria) if criteria else ""
    result = records(f"""
        SELECT JSON_OBJECT('id',CAST(p.商品档案ID AS CHAR),'code',p.商品独立编码,
                   'group',p.商品图片标识,'title',p.商品标题,
                   'events',JSON_ARRAYAGG(JSON_OBJECT('store',r.店铺ID,'kind',r.结果,
                          'time',DATE_FORMAT(r.记录时间,'%Y-%m-%d %H:%i:%s'),'source',r.时间来源)))
          FROM (SELECT l.商品档案ID,l.商品独立编码,l.商品图片标识,l.商品标题,l.上架时间
                  FROM 已上架商品 l {where} ORDER BY l.上架时间 DESC,l.商品档案ID DESC LIMIT 16) p
          JOIN 已上架商品回执 r ON r.商品档案ID=p.商品档案ID
         GROUP BY p.商品档案ID,p.商品独立编码,p.商品图片标识,p.商品标题,p.上架时间
         ORDER BY p.上架时间 DESC,p.商品档案ID DESC""")
    for row in result:
        row["events"].sort(key=lambda e:e["time"], reverse=True)
        for e in row["events"]:
            e["name"] = names.get(e["store"]) or e["store"]
    return {"rows":result[:15], "more":len(result)>15}


try:
    request = json.load(sys.stdin)
    data = originals(request) if sys.argv[3] == "originals" else listings(request)
    print(json.dumps(data, ensure_ascii=False))
except Exception:
    print(json.dumps({"error":"读取商品数据库失败，请检查 MySQL 连接与数据表。"}))
