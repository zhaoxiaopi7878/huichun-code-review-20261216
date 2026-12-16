"""只在真实中台投递中启用。与原脚本共用同一商品/店铺回执和 MySQL 事务。"""
import getpass
import hashlib
import json
import shutil
from pathlib import Path
from uuid import uuid4

import batch_upload as batch
from draft_media import archive_media

db = batch.archive_db
lit = db.literal
NOW = "UTC_TIMESTAMP(6)+INTERVAL 8 HOUR"
ADD = "/visage-agent-seller/product/draft/add"
SAVE = "/visage-agent-seller/product/draft/save"
QUERY = "/visage-agent-seller/product/draft/query"


def operator_name(name):
    value = name.strip() if name is not None else "系统账号 " + getpass.getuser()
    if not value or len(value) > 128 or not value.isprintable():
        raise ValueError("操作人应为 1 至 128 个可显示字符")
    return value


def event_kind(path, payload):
    if path == ADD:
        return "创建草稿"
    if path == QUERY:
        return "回读草稿"
    if path == SAVE + "#product" or (path == SAVE and not payload.get("goodsLayerDecorationReqs")):
        return "保存商品"
    if path == SAVE:
        return "保存详情装修"
    raise ValueError("草稿接口不在归档范围")


def as_json(obj):
    return lit(db.json_text(obj)) if obj is not None else "NULL"


def insert_sql(values):
    # 列名和 SQL 表达式均为本模块或补录模块的常量，业务值一律经 literal 编码。
    return ("INSERT INTO 草稿上架明细 (" + ",".join(values) + ") VALUES ("
            + ",".join(values.values()) + ");")


class HubReceipt(batch.Receipt):
    """草稿创建前固定资料。仅回填一次草稿编号、核验信息及每次请求对应的响应。"""

    def prepare(self, snapshot, plan, folder, images, sku, package, digest, operator, origin):
        if self.from_db or self.data["stores"] or plan.stores != [snapshot["storeId"]]:
            raise ValueError("明细与原有回执冲突，停止投递")
        # 固定本次实际使用的外包装，避免图库在归档与上传之间被替换。
        copy = Path(folder) / (".pack-" + uuid4().hex + ".jpg")
        with copy.open("xb") as dst, Path(package).open("rb") as src:
            shutil.copyfileobj(src, dst)
        with copy.open("rb") as src:
            if hashlib.file_digest(src, "sha256").hexdigest() != digest:
                raise ValueError("外包装图已变动，停止投递")
        media = archive_media(folder, images, sku["SKU图文件名"], copy, digest)
        media[-1]["name"] = Path(package).name
        self.store = plan.stores[0]
        self.uid = "X'" + uuid4().hex + "'"
        self.sequence = 0
        self.pending = None
        self.bound = None
        self.done = False
        self.new_row = insert_sql(dict(
            投递号=self.uid, 店铺ID=lit(self.store), 店铺名称=lit(snapshot["name"]),
            商品标识=lit(self.key), 商品标题=lit(plan.row["商品标题"]), 图片组=lit(plan.group),
            来源=lit(origin), 操作人=lit(operator_name(operator)), 修订号=lit(snapshot["revision"]),
            记录时间=NOW, 时间来源=lit("投递时间"),
            商品快照=as_json(dict(product=snapshot["product"], fields=plan.row,
                              productId=plan.number, imageDigest=self.data["images"],
                              sourceDigest=self.data["digest"])),
            图片清单=as_json(media)))
        return copy

    def issue(self, path, payload):
        if self.new_row or self.pending or self.done:
            raise ValueError("草稿归档顺序异常，请先核对")
        # 请求先持久化，断线后能查到最后尝试的动作。禁止写入身份、签名、图片上传接口。
        kind = event_kind(path, payload)
        self.sequence += 1
        db.execute(f"""INSERT INTO 草稿上架事件 (投递号,序号,阶段,发生时间,请求)
                       VALUES ({self.uid},{self.sequence},{lit(kind)},{NOW},{as_json(payload)});""")
        self.pending = path

    def save(self):
        if self.done or set(self.data["stores"]) != {self.store}:
            raise ValueError("店铺归档异常，未覆盖已核验记录")
        state = self.data["stores"][self.store]
        status = state["status"]
        draft = state.get("draftId")
        statements = []
        if self.new_row:
            if status != "creating" or draft:
                raise ValueError("草稿首次归档必须在创建前完成")
            statements.append(self.new_row)
        if self.pending:
            response = state["responses"][self.pending]
            statements.append(f"""UPDATE 草稿上架事件 SET 响应码={lit(response['httpStatus'])},
                 响应={lit(response['body'])} WHERE 投递号={self.uid} AND 序号={self.sequence}
                 AND 响应码 IS NULL;""")
        if draft and not self.bound:
            if not draft.isascii() or not draft.isdecimal() or int(draft) < 1:
                raise ValueError("无法归档无效的草稿编号")
            statements.append(f"""UPDATE 草稿上架明细 SET 草稿ID={lit(draft)}
                WHERE 投递号={self.uid} AND 草稿ID IS NULL;""")
        elif self.bound and draft != self.bound:
            raise ValueError("草稿编号已变化，未覆盖原明细")
        if status == "verified":
            if not draft or not state.get("expected"):
                raise ValueError("草稿缺少核验依据")
            # 原事务已生成去重后的独立编码。查不到唯一成功回执时 CHECK 约束会使事务回滚。
            statements.append(f"""UPDATE 草稿上架明细 SET 核验时间=@done,核验快照={as_json(state['expected'])},
                商品独立编码=(SELECT l.商品独立编码 FROM 已上架商品回执 r
                  JOIN 已上架商品 l ON l.商品档案ID=r.商品档案ID
                  WHERE r.店铺ID={lit(self.store)} AND r.草稿ID={lit(draft)} AND r.结果='verified')
                WHERE 投递号={self.uid} AND 核验时间 IS NULL;""")
        db.write(self.folder, self.key, self.data, self.row, self.image_folder,
                 ledger_sql="\n".join(statements))
        self.from_db = True
        self.new_row = self.pending = None
        self.bound = draft
        self.done = status == "verified"
