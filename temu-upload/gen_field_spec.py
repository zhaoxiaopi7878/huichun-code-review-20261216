#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""生成「Temu 上品字段类型总表」

依据：
  1. upload.py 实际组装的 product/add 请求体
  2. payload_P001.json（dry-run 落盘的真实报文）
  3. 2026-12-08 抓包：category/template/query、sku/spec/parent/list、
     general_auth/get_signature、galerie/v3/store_image、product/draft/add、product/add
"""

import os
from collections import Counter

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "上品字段类型总表.xlsx")

HEAD_FILL = PatternFill("solid", fgColor="2F5597")
HEAD_FONT = Font(color="FFFFFF", bold=True, size=10)
REQ_FILL = PatternFill("solid", fgColor="C00000")
REQ_BG = PatternFill("solid", fgColor="FFF2F2")
GROUP_FILL = PatternFill("solid", fgColor="DDEBF7")
NOTE_FONT = Font(color="808080", size=9)
SEC_FONT = Font(bold=True, size=11, color="1F3864")
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


# ---------------------------------------------------------------- 字段清单
# (层级, JSON 路径, 数据类型, 必填, 取值 / 枚举, 单位·换算, Excel 来源列, 示例, 说明)
FIELDS = [
    # ============ 顶层 · 类目 ============
    ("顶层·类目", "cat1Id", "int64", "是", "一级类目 ID", "-", "类目路径", "19858", "由「类目路径」第 1 段经 children/list 解析"),
    ("顶层·类目", "cat2Id", "int64", "是", "二级类目 ID", "-", "类目路径", "20292", "第 2 段"),
    ("顶层·类目", "cat3Id", "int64", "是", "三级类目 ID", "-", "类目路径", "20294", "第 3 段"),
    ("顶层·类目", "cat4Id", "int64", "是", "四级类目 ID（叶子）", "-", "类目路径", "20308", "本次叶子在 cat4，更深类目继续往后填"),
    ("顶层·类目", "cat5Id", "int64", "否", "五级类目 ID", "-", "类目路径", "0", "不足层数一律补 0"),
    ("顶层·类目", "cat6Id", "int64", "否", "六级类目 ID", "-", "类目路径", "0", "不足层数一律补 0"),
    ("顶层·类目", "cat7Id", "int64", "否", "七级类目 ID", "-", "类目路径", "0", "不足层数一律补 0"),
    ("顶层·类目", "cat8Id", "int64", "否", "八级类目 ID", "-", "类目路径", "0", "不足层数一律补 0"),
    ("顶层·类目", "cat9Id", "int64", "否", "九级类目 ID", "-", "类目路径", "0", "不足层数一律补 0"),
    ("顶层·类目", "cat10Id", "int64", "否", "十级类目 ID", "-", "类目路径", "0", "不足层数一律补 0"),

    # ============ 顶层 · 基本信息 ============
    ("顶层·基本", "productName", "string", "是", "商品标题，≤500 字符", "-", "商品标题", "三角窗清洁膏", "多语言标题走 materialMultiLanguages，本期未用"),
    ("顶层·基本", "materialMultiLanguages", "array<object>", "否", "固定 []", "-", "-", "[]", "多语言素材，本期不传"),
    ("顶层·基本", "descriptionI18nList", "null | array<object>", "否", "固定 null", "-", "-", "null", "商品详情描述，本期未接入"),
    ("顶层·基本", "personalizationSwitch", "int", "是", "0=不支持定制｜1=支持", "-", "-", "0", "定制开关"),
    ("顶层·基本", "productDraftId", "int64", "是", "草稿 ID", "-", "草稿ID(留空自动创建)", "88000000000000999", "先调 draft/add 拿；提交后直接变成 productId"),

    # ============ 顶层 · 图片 ============
    ("顶层·图片", "carouselImageUrls", "array<string>", "是", "Temu CDN URL 列表", "1:1、≥800px、单张 ≤2MB、≥5 张", "图片·轮播图", "https://example.invalid/demo.jpg", "顺序即展示顺序；主图不在首位时脚本自动插到第 1 位"),
    ("顶层·图片", "materialImgUrl", "string (url)", "是", "主图 URL", "同上", "图片·主图", "https://example.invalid/demo.jpg", "商品主图，必须已在 carouselImageUrls 内"),
    ("顶层·图片", "carouselImageI18nReqs", "array<object>", "否", "固定 []", "-", "-", "[]", "轮播图多语言，本期不传"),
    ("顶层·图片", "productOuterPackageImageReqs", "array<object>", "否", "[{imageUrl}]", "私有桶 product-material-private-tag", "图片·外包装图", '[{"imageUrl":"https://example.invalid/demo.jpg"}]', "外包装图走私有桶，链接域名是 pfs.file.temu.com"),
    ("顶层·图片", "productCarouseVideoReqList", "array<object>", "否", "固定 []", "-", "-", "[]", "轮播视频，本期不传"),
    ("顶层·图片", "productDetailVideoReqList", "array<object>", "否", "固定 []", "-", "-", "[]", "详情视频，本期不传"),
    ("顶层·图片", "goodsModelReqs", "array<object>", "否", "固定 []", "-", "-", "[]", "模特图，本期不传"),

    # ============ 顶层 · 结构与包装 ============
    ("顶层·结构", "productPropertyReqs", "array<object>", "是", "类目属性列表，见「属性」段", "-", "属性表", "[{...}]", "每条对应类目模板的一个属性"),
    ("顶层·结构", "productSkcReqs", "array<object>", "是", "SKC 列表，至少 1 个", "-", "SKU 表", "[{...}]", "多颜色/多规格时一个 SKC 一组图"),
    ("顶层·结构", "productSpecPropertyReqs", "array<object>", "是", "规格轴全量声明", "-", "SKU 表", "[{...}]", "把所有规格轴的「名称=值」去重后全部列一遍"),
    ("顶层·结构", "productOuterPackageReq", "object", "是", "{packageShape, packageType}", "-", "程序固定", '{"packageShape":0,"packageType":1}', "其他不规则形状，软包装+硬物"),
    ("顶层·结构", "sizeTemplateIds", "array<int64>", "否", "固定 []", "-", "-", "[]", "尺码表模板 ID，服装类需要"),
    ("顶层·结构", "showSizeTemplateIds", "array<int64>", "否", "固定 []", "-", "-", "[]", "展示用尺码表模板 ID"),
    ("顶层·结构", "goodsLayerDecorationReqs", "array<object>", "否", "固定 []", "-", "-", "[]", "商品装修楼层"),
    ("顶层·结构", "goodsLayerDecorationCustomizeI18nReqs", "array<object>", "否", "固定 []", "-", "-", "[]", "自定义装修多语言"),
    ("顶层·结构", "goodsAdvantageLabelTypes", "array<int>", "否", "固定 []", "-", "-", "[]", "商品优势标签类型码"),
    ("顶层·结构", "sensitiveTransNormalFileReqs", "array<object>", "否", "固定 []", "-", "-", "[]", "敏感品转普货证明文件"),
    ("顶层·结构", "productGuideFileNewReqList", "array<object>", "否", "固定 []", "-", "-", "[]", "说明书 / 引导文件"),
    ("顶层·结构", "productGuideFileI18nReqs", "array<object>", "否", "固定 []", "-", "-", "[]", "说明书多语言"),
    ("顶层·结构", "productOriginCertFileReqs", "array<object>", "否", "固定 []", "-", "-", "[]", "原产地证明文件"),

    # ============ 顶层 · 产地 / 销售 / 合规 ============
    ("顶层·产地", "productWhExtAttrReq.outerGoodsUrl", "string", "否", "固定 \"\"", "-", "-", "", "外部商品链接"),
    ("顶层·产地", "productWhExtAttrReq.productOrigin.countryShortName", "string", "是", "ISO 两位国家码", "-", "产地国家", "CN", "生产国"),
    ("顶层·产地", "productWhExtAttrReq.productOrigin.region2Id", "int64", "是", "地区 ID（超 2^32）", "-", "产地地区ID", "43000000000006", "抓包值，按店铺所在地调整"),
    ("顶层·销售", "productSaleExtAttrReq.manufacturingLocation.region1ShortNames", "array<string>", "是", "国家码数组", "-", "产地国家", '["CN"]', "制造地，一般与产地一致"),
    ("顶层·非审核", "productNonAuditExtAttrReq.california65WarningInfoReq", "object", "否", "固定 {}", "-", "-", "{}", "加州 65 警告，本期空"),
    ("顶层·非审核", "productNonAuditExtAttrReq.cosmeticInfoReq", "object", "否", "固定 {}", "-", "-", "{}", "化妆品信息，本期空"),
    ("顶层·合规", "productComplianceStatementReq.protocolVersion", "string", "是", "如 V2.0", "-", "合规协议版本", "V2.0", "合规声明协议版本"),
    ("顶层·合规", "productComplianceStatementReq.protocolUrl", "string (url)", "是", "协议 HTML 地址", "-", "合规协议URL", "https://dl.kwcdn.com/seller-public-file-us-tag/...html", "沿用抓包值即可"),

    # ============ productPropertyReqs[] ============
    ("属性[]", "productPropertyReqs[].propName", "string", "是", "类目模板属性 name", "-", "属性·属性名", "车型", "必须与 category/template/query 返回的 name 完全一致"),
    ("属性[]", "productPropertyReqs[].propValue", "string", "是", "属性值文本", "-", "属性·属性值", "通用", "命中枚举时与 vid 对应；自由文本属性直接填"),
    ("属性[]", "productPropertyReqs[].pid", "int64", "是", "模板 pid", "-", "自动", "1341", "来自模板，勿手填"),
    ("属性[]", "productPropertyReqs[].templatePid", "int64", "是", "模板 templatePid", "-", "自动", "433432", "来自模板，勿手填"),
    ("属性[]", "productPropertyReqs[].refPid", "int64", "是", "模板 refPid", "-", "自动", "1296", "来自模板，勿手填"),
    ("属性[]", "productPropertyReqs[].vid", "int64", "是", "枚举值 ID；0=自由文本", "-", "自动", "32398", "值不在枚举内时为 0，按自由文本提交可能被驳回"),
    ("属性[]", "productPropertyReqs[].controlType", "int", "是", "1=单选枚举（实测唯一值）", "-", "自动", "1", "其他取值未在本次抓包出现"),
    ("属性[]", "productPropertyReqs[].valueUnit", "string", "否", "固定 \"\"", "-", "-", "", "带单位的数值属性才填"),
    ("属性[]", "productPropertyReqs[].numberInputValue", "string", "否", "固定 \"\"", "-", "-", "", "数值输入型属性的数字，本期未用"),
    ("属性[]", "productPropertyReqs[].valueExtendInfo", "string", "否", "固定 \"\"", "-", "-", "", "值扩展信息，本期未用"),

    # ============ productSpecPropertyReqs[] ============
    ("规格[]", "productSpecPropertyReqs[].parentSpecId", "int64", "是", "规格轴 ID", "-", "自动", "18014", "来自 sku/spec/parent/list"),
    ("规格[]", "productSpecPropertyReqs[].parentSpecName", "string", "是", "规格轴名", "-", "SKU·规格N名称", "容量", "必须是 Temu 已有规格轴，否则报「规格轴不存在」"),
    ("规格[]", "productSpecPropertyReqs[].specId", "int64", "是", "规格值 ID", "-", "自动", "23699", "由 byName/queryOrAdd 换取，值不存在会自动创建"),
    ("规格[]", "productSpecPropertyReqs[].specName", "string", "是", "规格值", "-", "SKU·规格N值", "40g", "如 40g / 红色 / XL"),
    ("规格[]", "productSpecPropertyReqs[].propName", "string", "是", "= parentSpecName", "-", "自动", "容量", "冗余字段，与 parentSpecName 同值"),
    ("规格[]", "productSpecPropertyReqs[].propValue", "string", "是", "= specName", "-", "自动", "40g", "冗余字段，与 specName 同值"),
    ("规格[]", "productSpecPropertyReqs[].vid", "int64", "否", "固定 0", "-", "-", "0", "规格不走 vid"),
    ("规格[]", "productSpecPropertyReqs[].specLangSimpleList", "array<object>", "否", "固定 []", "-", "-", "[]", "多语言规格名"),
    ("规格[]", "productSpecPropertyReqs[].refPid", "int64", "否", "固定 0", "-", "-", "0", "-"),
    ("规格[]", "productSpecPropertyReqs[].pid", "int64", "否", "固定 0", "-", "-", "0", "-"),
    ("规格[]", "productSpecPropertyReqs[].templatePid", "int64", "否", "固定 0", "-", "-", "0", "-"),
    ("规格[]", "productSpecPropertyReqs[].valueUnit", "string", "否", "固定 \"\"", "-", "-", "", "-"),
    ("规格[]", "productSpecPropertyReqs[].valueGroupId", "int64", "否", "固定 0", "-", "-", "0", "值分组 ID"),
    ("规格[]", "productSpecPropertyReqs[].valueGroupName", "string", "否", "固定 \"\"", "-", "-", "", "值分组名"),
    ("规格[]", "productSpecPropertyReqs[].valueExtendInfo", "string", "否", "固定 \"\"", "-", "-", "", "-"),

    # ============ productSkcReqs[] ============
    ("SKC[]", "productSkcReqs[].previewImgUrls", "array<string>", "是", "SKC 预览图 URL", "取轮播图第 1 张", "图片·轮播图", '["https://example.invalid/demo.jpg"]', "一般是该 SKC 的首图"),
    ("SKC[]", "productSkcReqs[].extCode", "string", "否", "SKC 货号", "-", "-", "", "本期未用"),
    ("SKC[]", "productSkcReqs[].mainProductSkuSpecReqs", "array<object>", "是", "无变体时 [全 0/空]", "-", "自动", '[{"parentSpecId":0,"parentSpecName":"","specId":0,"specName":""}]', "SKC 主规格，无变体固定占位"),
    ("SKC[]", "productSkcReqs[].productSkuReqs", "array<object>", "是", "该 SKC 下的 SKU 列表", "-", "SKU 表", "[{...}]", "至少 1 个"),
    ("SKC[]", "productSkcReqs[].productSkcId", "int64", "是", "0=新建", "-", "-", "0", "编辑已有商品时填真实 ID"),
    ("SKC[]", "productSkcReqs[].isBasePlate", "int", "是", "0=否｜1=是", "-", "-", "0", "是否底板"),
    ("SKC[]", "productSkcReqs[].productSkcCarouselImageI18nReqs", "array<object>", "否", "固定 []", "-", "-", "[]", "SKC 轮播多语言"),

    # ============ productSkuReqs[] ============
    ("SKU[]", "productSkcReqs[].productSkuReqs[].thumbUrl", "string (url)", "是", "SKU 缩略图 URL", "1:1，走 product-material-tag", "SKU·SKU图文件名", "https://example.invalid/demo.jpg", "留空则用主图"),
    ("SKU[]", "productSkcReqs[].productSkuReqs[].supplierPrice", "int64", "是", "供货价，单位=分", "元 × 100", "SKU·价格(元)", "3500", "35 元 → 3500"),
    ("SKU[]", "productSkcReqs[].productSkuReqs[].currencyType", "string", "是", "币种码", "-", "币种", "CNY", "与 supplierPrice 配套"),
    ("SKU[]", "productSkcReqs[].productSkuReqs[].extCode", "string", "否", "SKU 货号", "-", "SKU·SKU编码", "", "商家自定义编码"),
    ("SKU[]", "productSkcReqs[].productSkuReqs[].productSkuId", "int64", "是", "0=新建", "-", "-", "0", "编辑时填真实 ID"),
    ("SKU[]", "productSkcReqs[].productSkuReqs[].productSkuSpecReqs", "array<object>", "是", "该 SKU 的规格组合", "-", "SKU·规格N", "[{...}]", "见「SKU规格」段"),
    ("SKU[]", "productSkcReqs[].productSkuReqs[].productSkuSuggestedPriceReq", "object", "是", "{suggestedPrice, currencyType}", "-", "建议售价(USD)", "{...}", "建议售价（美元）"),
    ("SKU[]", "productSkcReqs[].productSkuReqs[].productSkuUsSuggestedPriceReq", "object", "是", "同上", "-", "建议售价(USD)", "{...}", "美国站建议售价，一般与上者同值"),
    ("SKU[]", "productSkcReqs[].productSkuReqs[].productSkuWhExtAttrReq", "object", "是", "体积/重量/条码/敏感", "-", "主表重量体积", "{...}", "见「SKU物流」段"),
    ("SKU[]", "productSkcReqs[].productSkuReqs[].productSkuMultiPackReq", "object", "是", "件数/净含量", "-", "主表净含量", "{...}", "见「SKU多件装」段"),
    ("SKU[]", "productSkcReqs[].productSkuReqs[].productSkuNonAuditExtAttrReq", "object", "否", "固定 {}", "-", "-", "{}", "非审核扩展属性"),
    ("SKU[]", "productSkcReqs[].productSkuReqs[].productSkuThumbUrlI18nReqs", "array<object>", "否", "固定 []", "-", "-", "[]", "缩略图多语言"),

    # ============ productSkuSpecReqs[] ============
    ("SKU规格[]", "productSkcReqs[].productSkuReqs[].productSkuSpecReqs[].parentSpecId", "int64", "是", "规格轴 ID", "-", "自动", "18014", "与规格[]段同值"),
    ("SKU规格[]", "productSkcReqs[].productSkuReqs[].productSkuSpecReqs[].parentSpecName", "string", "是", "规格轴名", "-", "SKU·规格N名称", "容量", "-"),
    ("SKU规格[]", "productSkcReqs[].productSkuReqs[].productSkuSpecReqs[].specId", "int64", "是", "规格值 ID", "-", "自动", "23699", "与规格[]段同值"),
    ("SKU规格[]", "productSkcReqs[].productSkuReqs[].productSkuSpecReqs[].specName", "string", "是", "规格值", "-", "SKU·规格N值", "40g", "-"),
    ("SKU规格[]", "productSkcReqs[].productSkuReqs[].productSkuSpecReqs[].specLangSimpleList", "array<object>", "否", "固定 []", "-", "-", "[]", "多语言规格名"),

    # ============ 价格子对象 ============
    ("SKU价格", "productSkcReqs[].productSkuReqs[].productSkuSuggestedPriceReq.suggestedPrice", "int64", "是", "建议售价，单位=分", "美元 × 100", "建议售价(USD)", "3500", "35 美元 → 3500"),
    ("SKU价格", "productSkcReqs[].productSkuReqs[].productSkuSuggestedPriceReq.suggestedPriceCurrencyType", "string", "是", "币种码", "-", "-", "USD", "固定 USD"),
    ("SKU价格", "productSkcReqs[].productSkuReqs[].productSkuUsSuggestedPriceReq.suggestedPrice", "int64", "是", "美国站建议售价，单位=分", "美元 × 100", "建议售价(USD)", "3500", "-"),
    ("SKU价格", "productSkcReqs[].productSkuReqs[].productSkuUsSuggestedPriceReq.suggestedPriceCurrencyType", "string", "是", "币种码", "-", "-", "USD", "固定 USD"),

    # ============ SKU 物流属性 ============
    ("SKU物流", "productSkcReqs[].productSkuReqs[].productSkuWhExtAttrReq.productSkuVolumeReq.len", "int", "是", "长", "毫米，原样", "长(mm)", "55", "-"),
    ("SKU物流", "productSkcReqs[].productSkuReqs[].productSkuWhExtAttrReq.productSkuVolumeReq.width", "int", "是", "宽", "毫米，原样", "宽(mm)", "40", "-"),
    ("SKU物流", "productSkcReqs[].productSkuReqs[].productSkuWhExtAttrReq.productSkuVolumeReq.height", "int", "是", "高", "毫米，原样", "高(mm)", "40", "-"),
    ("SKU物流", "productSkcReqs[].productSkuReqs[].productSkuWhExtAttrReq.productSkuWeightReq.value", "int", "是", "毛重", "克 × 1000 → 毫克", "毛重(g)", "45000", "45g → 45000"),
    ("SKU物流", "productSkcReqs[].productSkuReqs[].productSkuWhExtAttrReq.productSkuNetWeightReq.value", "int", "是", "净重", "克 × 1000 → 毫克", "净重(g)", "40000", "40g → 40000"),
    ("SKU物流", "productSkcReqs[].productSkuReqs[].productSkuWhExtAttrReq.productSkuSensitiveAttrReq.isSensitive", "int", "是", "0=不敏感｜1=敏感", "-", "是否敏感(0/1)", "1", "填 1 时按敏感属性查码，填 0 时不传 sensitiveList"),
    ("SKU物流", "productSkcReqs[].productSkuReqs[].productSkuWhExtAttrReq.productSkuSensitiveAttrReq.sensitiveList", "array<int>", "否", "敏感类型码", "-", "敏感属性", "[160001]", "按名称查敏感类型码字典，膏体为 160001，液体为 140001"),
    ("SKU物流", "productSkcReqs[].productSkuReqs[].productSkuWhExtAttrReq.productSkuBarCodeReqs", "array<object>", "否", "固定 []", "-", "SKU·条码", "[]", "条码字段已预留但脚本未接入"),
    ("SKU物流", "productSkcReqs[].productSkuReqs[].productSkuWhExtAttrReq.productSkuSensitiveLimitReq", "object", "条件必填", "按敏感属性补填", "按字典换算", "Y 至 AB", '{"maxLiquidCapacityHp":100500}', "液体 100.5 mL。其他属性详见 product_center.敏感属性填写字典"),

    # ============ SKU 多件装 ============
    ("SKU多件装", "productSkcReqs[].productSkuReqs[].productSkuMultiPackReq.skuClassification", "int", "是", "1=单件", "-", "-", "1", "多件装时为其他值"),
    ("SKU多件装", "productSkcReqs[].productSkuReqs[].productSkuMultiPackReq.numberOfPieces", "int", "是", "件数", "-", "件数", "1", "-"),
    ("SKU多件装", "productSkcReqs[].productSkuReqs[].productSkuMultiPackReq.pieceUnitCode", "int", "是", "件数单位码", "-", "件数单位码", "1", "1=件"),
    ("SKU多件装", "productSkcReqs[].productSkuReqs[].productSkuMultiPackReq.numberOfPiecesNew", "int", "是", "件数（新版）", "-", "件数", "1", "与 numberOfPieces 同值"),
    ("SKU多件装", "productSkcReqs[].productSkuReqs[].productSkuMultiPackReq.pieceNewUnitCode", "int", "是", "件数单位码（新版）", "-", "件数单位码", "1", "与 pieceUnitCode 同值"),
    ("SKU多件装", "productSkcReqs[].productSkuReqs[].productSkuMultiPackReq.productSkuNetContentReq.netContentNumber", "int", "是", "净含量", "克 × 1000 → 毫克", "净含量数值(g)", "40000", "40g → 40000"),
    ("SKU多件装", "productSkcReqs[].productSkuReqs[].productSkuMultiPackReq.productSkuNetContentReq.netContentUnitCode", "int", "是", "净含量单位码", "-", "净含量单位码", "5", "5=克"),
    ("SKU多件装", "productSkcReqs[].productSkuReqs[].productSkuMultiPackReq.totalNetContent", "object", "否", "固定 {}", "-", "-", "{}", "总净含量，本期空"),
]

# 接口链路：(步骤, 接口, 方向, 字段, 类型, 必填, 说明)
APIS = [
    ("1 类目树", "POST /anniston-agent-seller/category/children/list", "请求", "showCatEnName", "bool", "否", "是否返回英文类目名"),
    ("1 类目树", "POST /anniston-agent-seller/category/children/list", "请求", "onlySecondHand", "bool", "否", "固定 false"),
    ("1 类目树", "POST /anniston-agent-seller/category/children/list", "请求", "parentCatId", "int64", "否", "父类目 ID，一级类目时不传"),
    ("1 类目树", "POST /anniston-agent-seller/category/children/list", "响应", "result.categoryNodeVOS[].catId", "int64", "是", "逐级拼出 cat1Id~cat10Id"),
    ("1 类目树", "POST /anniston-agent-seller/category/children/list", "响应", "result.categoryNodeVOS[].catName", "string", "是", "中文名，用于匹配"),
    ("1 类目树", "POST /anniston-agent-seller/category/children/list", "响应", "result.categoryNodeVOS[].catEnName", "string", "否", "英文名，也可匹配"),

    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "请求", "catId", "int64", "是", "叶子类目 ID"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.templateId", "int64", "是", "类目模板 ID"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.properties[].name", "string", "是", "属性名 → propName"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.properties[].pid", "int64", "是", "→ pid"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.properties[].templatePid", "int64", "是", "→ templatePid"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.properties[].refPid", "int64", "是", "→ refPid"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.properties[].required", "bool", "是", "是否必填属性"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.properties[].controlType", "int", "是", "控件类型，实测均为 1（单选枚举）"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.properties[].propertyValueType", "int", "否", "值类型，实测均为 0"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.properties[].valueUnit", "array<string>", "否", "单位列表，实测均为 [\"\"]"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.properties[].values[].vid", "int64", "否", "枚举值 ID → vid"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.properties[].values[].value", "string", "否", "枚举值文本 → propValue"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.properties[].chooseMaxNum", "int", "否", "最多可选个数"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.properties[].inputMaxNum", "int", "否", "自定义输入上限，0=不可自定义"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.properties[].maxValue / minValue", "string", "否", "数值型属性的上下限"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.properties[].valuePrecision", "int", "否", "数值精度"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.inputMaxSpecNum", "int", "否", "规格轴数量上限"),
    ("2 属性模板", "POST /anniston-agent-seller/category/template/query", "响应", "result.singleSpecValueNum", "int", "否", "单轴规格值上限"),

    ("3 规格轴", "POST /anniston-agent-seller/sku/spec/parent/list", "请求", "-", "{}", "是", "空对象"),
    ("3 规格轴", "POST /anniston-agent-seller/sku/spec/parent/list", "响应", "result.parentSpecVOList[].parentSpecId", "int64", "是", "如 18014（容量）、1001（颜色）、3001（尺码）"),
    ("3 规格轴", "POST /anniston-agent-seller/sku/spec/parent/list", "响应", "result.parentSpecVOList[].parentSpecName", "string", "是", "规格轴名，本次共 19 个"),

    ("4 规格值", "POST /anniston-agent-seller/sku/spec/byName/queryOrAdd", "请求", "parentSpecId", "int64", "是", "规格轴 ID"),
    ("4 规格值", "POST /anniston-agent-seller/sku/spec/byName/queryOrAdd", "请求", "specName", "string", "是", "规格值文本，不存在会自动创建"),
    ("4 规格值", "POST /anniston-agent-seller/sku/spec/byName/queryOrAdd", "响应", "result.specId", "int64", "是", "→ specId"),

    ("5 上传签名", "POST /general_auth/get_signature?tag_name=&scene_id=", "请求", "tag_name (query)", "string", "是", "product-material-tag / product-material-private-tag"),
    ("5 上传签名", "POST /general_auth/get_signature?tag_name=&scene_id=", "请求", "scene_id (query)", "string", "是", "固定 agent-seller"),
    ("5 上传签名", "POST /general_auth/get_signature?tag_name=&scene_id=", "请求", "bucket_tag", "string", "是", "与 tag_name 同值"),
    ("5 上传签名", "POST /general_auth/get_signature?tag_name=&scene_id=", "响应", "signature", "string", "是", "上传签名"),

    ("6 图片上传", "POST /api/galerie/v3/store_image?tag_name=", "请求", "image", "file (multipart)", "是", "二进制图片"),
    ("6 图片上传", "POST /api/galerie/v3/store_image?tag_name=", "请求", "upload_sign", "string", "是", "第 5 步签名"),
    ("6 图片上传", "POST /api/galerie/v3/store_image?tag_name=", "请求", "url_width_height", "string", "是", '固定 "true"'),
    ("6 图片上传", "POST /api/galerie/v3/store_image?tag_name=", "响应", "url", "string (url)", "是", "img.kwcdn.com 或 pfs.file.temu.com"),
    ("6 图片上传", "POST /api/galerie/v3/store_image?tag_name=", "响应", "width / height", "int", "否", "实测 1254×1254"),
    ("6 图片上传", "POST /api/galerie/v3/store_image?tag_name=", "响应", "size", "int", "否", "字节数"),
    ("6 图片上传", "POST /api/galerie/v3/store_image?tag_name=", "响应", "etag", "string", "否", "文件 md5"),

    ("7 建草稿", "POST /visage-agent-seller/product/draft/add", "请求", "catId", "int64", "是", "叶子类目 ID"),
    ("7 建草稿", "POST /visage-agent-seller/product/draft/add", "响应", "result.productDraftId", "int64", "是", "→ productDraftId，提交后变 productId"),

    ("8 提交", "POST /visage-agent-seller/product/add", "请求", "整个 payload", "object", "是", "见「字段总表」"),
    ("8 提交", "POST /visage-agent-seller/product/add", "响应", "success", "bool", "是", "false 时看 errorCode/errorMsg"),
    ("8 提交", "POST /visage-agent-seller/product/add", "响应", "errorCode", "int", "是", "1000000 = 成功"),
    ("8 提交", "POST /visage-agent-seller/product/add", "响应", "result.productId", "int64", "是", "SPU ID"),
    ("8 提交", "POST /visage-agent-seller/product/add", "响应", "result.productSkcList[].productSkcId", "int64", "否", "SKC ID"),
    ("8 提交", "POST /visage-agent-seller/product/add", "响应", "result.productSkuList[].productSkuId", "int64", "否", "SKU ID"),
    ("8 提交", "POST /visage-agent-seller/product/add", "响应", "result.checkProductCategoryDepositResp.checkResult", "bool", "否", "类目保证金校验结果"),
    ("8 提交", "POST /visage-agent-seller/product/add", "响应", "result.syncStockFailReason", "string", "否", "库存同步失败原因，成功时为空串"),
]

# 类型速查：(分类, 项, 说明)
TYPES = [
    ("数据类型", "int / int64", "整数。ID 类字段（catId、pid、vid、specId、region2Id）一律 int64，region2Id 已达 43000000000006（4.3e13），仍在 JS 安全整数范围内"),
    ("数据类型", "string", "普通文本。空值传 \"\"，不要传 null"),
    ("数据类型", "string (url)", "字符串但语义是 Temu CDN 链接，必须来自 store_image 返回的 url"),
    ("数据类型", "bool", "布尔，仅出现在请求参数与响应里；提交体里用 int 0/1 表达"),
    ("数据类型", "enum(int)", "整数枚举码，含义见「枚举码表」"),
    ("数据类型", "array<string>", "字符串数组，如 carouselImageUrls、region1ShortNames"),
    ("数据类型", "array<int>", "整数数组，如 sensitiveList、goodsAdvantageLabelTypes"),
    ("数据类型", "array<object>", "对象数组，本期多为固定 []"),
    ("数据类型", "object", "嵌套对象，如 productWhExtAttrReq、productSkuMultiPackReq"),
    ("数据类型", "null", "仅 descriptionI18nList 用，表示「不传」"),

    ("单位换算", "价格", "Excel 填元 / 美元，提交时 ×100 转「分」。35 元 → supplierPrice 3500"),
    ("单位换算", "重量", "Excel 填克，提交时 ×1000 转「毫克」。45g → 45000"),
    ("单位换算", "净含量", "Excel 填克，提交时 ×1000 转「毫克」。40g → 40000"),
    ("单位换算", "体积", "Excel 填毫米，原样提交，不换算"),
    ("单位换算", "时间/其他", "本期未涉及"),

    ("枚举码表", "packageShape", "固定为 0，其他不规则形状"),
    ("枚举码表", "packageType", "固定为 1，软包装+硬物"),
    ("枚举码表", "netContentUnitCode", "5 = 克（抓包实测）"),
    ("枚举码表", "pieceUnitCode / pieceNewUnitCode", "1 = 件（抓包实测）"),
    ("枚举码表", "skuClassification", "1 = 单件（抓包实测）"),
    ("枚举码表", "controlType", "1 = 单选枚举（77 条属性定义全部为 1）"),
    ("枚举码表", "propertyValueType", "0 = 文本（77 条属性定义全部为 0）"),
    ("枚举码表", "isSensitive", "0 = 普货，1 = 敏感品"),
    ("枚举码表", "isBasePlate", "0 = 否，1 = 是"),
    ("枚举码表", "personalizationSwitch", "0 = 不支持定制，1 = 支持"),
    ("枚举码表", "sensitiveList 元素", "见 product_center.敏感类型码字典。普货不传类型码。"),

    ("图片规格", "尺寸", "宽高比 1:1，宽高均 ≥ 800px（脚本压缩上限 1400px）"),
    ("图片规格", "体积", "单张 ≤ 2MB，超限报 errorCode 2000018；脚本自动转 JPEG 压缩"),
    ("图片规格", "数量", "轮播图 ≥ 5 张，少于 5 张脚本只告警不阻断"),
    ("图片规格", "存储桶", "轮播图/主图/SKU 图 → product-material-tag（img.kwcdn.com）；外包装图 → product-material-private-tag（pfs.file.temu.com）"),

    ("已知缺口", "库存", "product/add 报文里没有库存字段，Excel 的「库存」列不会提交，需另接库存接口"),
    ("已知缺口", "条码", "productSkuBarCodeReqs 已预留但脚本未接入，SKU 表的「条码」列暂不生效"),
    ("已知缺口", "详情描述", "descriptionI18nList 固定 null，商品详情页正文未接入"),
    ("已知缺口", "资质 / 发布", "只做到「创建」，商品处于「未发布到站点」，资质补充与选站点发布需另抓接口"),
    ("已知缺口", "属性值枚举", "属性值不在模板 values 内时 vid=0 按自由文本提交，可能被后台驳回"),
]


def wrap_count(text, usable):
    """模拟 Excel 自动换行：英文/数字串整体不拆（超长才硬断），中文逐字可断"""
    s = str(text or "")
    if not s:
        return 1
    lines, cur, i, n = 1, 0, 0, len(s)
    while i < n:
        ch = s[i]
        if ch.isascii() and (ch.isalnum() or ch in "_.-/:%"):
            j = i
            while j < n and s[j].isascii() and (s[j].isalnum() or s[j] in "_.-/:%"):
                j += 1
            w = j - i
            if w > usable:                      # 超长英文串，Excel 会硬断
                if cur > 0:
                    lines += 1
                    cur = 0
                lines += (w - 1) // usable
                cur = w - ((w - 1) // usable) * usable
            elif cur + w > usable:
                lines += 1
                cur = w
            else:
                cur += w
            i = j
        else:
            w = 2 if ord(ch) > 127 else 1
            if cur + w > usable:
                lines += 1
                cur = w
            else:
                cur += w
            i += 1
    return lines


def fit_height(pairs, base=20, line=13):
    """按「列宽 vs 文本」模拟换行，返回行高"""
    lines = 1
    for value, width in pairs:
        if not value:
            continue
        lines = max(lines, wrap_count(value, max(4, width - 2)))
    return max(base, lines * line + 6)


def style_header(ws, widths, required_cols=(), header_row=1):
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for c in ws[header_row]:
        c.fill = HEAD_FILL
        c.font = HEAD_FONT
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = BORDER
    ws.row_dimensions[header_row].height = 30
    for col in required_cols:
        ws.cell(row=header_row, column=col).fill = REQ_FILL
    ws.freeze_panes = f"A{header_row + 1}"
    ws.auto_filter.ref = f"A{header_row}:{get_column_letter(len(widths))}{ws.max_row}"


def build():
    wb = Workbook()

    # ---------------- Sheet1 字段总表 ----------------
    ws = wb.active
    ws.title = "字段总表"
    ws.append(["序号", "层级", "字段路径（JSON）", "数据类型", "必填",
               "取值 / 枚举", "单位 · 换算", "Excel 对应列", "示例值", "说明"])
    for i, row in enumerate(FIELDS, 1):
        ws.append([i] + list(row))

    W1 = [6, 17, 68, 20, 8, 46, 22, 24, 30, 56]
    style_header(ws, W1, required_cols=(5,))
    for r in range(2, ws.max_row + 1):
        ws.row_dimensions[r].height = fit_height([
            (ws.cell(row=r, column=3).value, W1[2]),
            (ws.cell(row=r, column=6).value, W1[5]),
            (ws.cell(row=r, column=7).value, W1[6]),
            (ws.cell(row=r, column=8).value, W1[7]),
            (ws.cell(row=r, column=9).value, W1[8]),
            (ws.cell(row=r, column=10).value, W1[9]),
        ])
        for c in range(1, 11):
            cell = ws.cell(row=r, column=c)
            cell.border = BORDER
            cell.alignment = Alignment(
                vertical="center", wrap_text=(c in (3, 6, 7, 8, 10)),
                horizontal="center" if c in (1, 5) else "left",
            )
            cell.font = Font(size=9)
        if ws.cell(row=r, column=5).value == "是":
            for c in range(1, 11):
                ws.cell(row=r, column=c).fill = REQ_BG
            ws.cell(row=r, column=5).font = Font(size=9, bold=True, color="C00000")
        ws.cell(row=r, column=3).font = Font(size=9, name="Consolas")
        ws.cell(row=r, column=4).font = Font(size=9, name="Consolas", color="1F3864")

    # ---------------- Sheet2 类型速查 ----------------
    ws2 = wb.create_sheet("类型速查")

    # 顶部统计块（1-5 行），表头从第 7 行开始
    cnt = Counter(f[2] for f in FIELDS)
    req = sum(1 for f in FIELDS if f[3] == "是")
    ws2["A1"] = "字段总数"
    ws2["B1"] = len(FIELDS)
    ws2["A2"] = "其中必填"
    ws2["B2"] = req
    ws2["A3"] = "选填 / 固定空"
    ws2["B3"] = len(FIELDS) - req
    ws2["A4"] = "类型分布"
    ws2["B4"] = " ｜ ".join(f"{k} {v}" for k, v in sorted(cnt.items(), key=lambda x: -x[1]))
    ws2["A5"] = "数据来源"
    ws2["B5"] = "upload.py 实际提交结构 + payload_P001.json + 2026-12-08 抓包"
    for r in range(1, 6):
        ws2.row_dimensions[r].height = fit_height(
            [(ws2.cell(row=r, column=1).value, 17),
             (ws2.cell(row=r, column=2).value, 44)], base=22)
        ws2.cell(row=r, column=1).font = SEC_FONT
        ws2.cell(row=r, column=1).alignment = Alignment(vertical="center", wrap_text=True)
        c2 = ws2.cell(row=r, column=2)
        c2.font = Font(size=9, color="404040")
        c2.alignment = Alignment(vertical="center", wrap_text=True, horizontal="left")
    ws2.row_dimensions[6].height = 8

    HDR2 = 7
    ws2.cell(row=HDR2, column=1, value="分类")
    ws2.cell(row=HDR2, column=2, value="项")
    ws2.cell(row=HDR2, column=3, value="说明")
    # 直接按行号写入，保证与表头连续
    for i, t in enumerate(TYPES):
        r = HDR2 + 1 + i
        for c, v in enumerate(t, 1):
            ws2.cell(row=r, column=c, value=v)

    W2 = [17, 44, 96]
    style_header(ws2, W2, header_row=HDR2)
    for r in range(HDR2 + 1, ws2.max_row + 1):
        ws2.row_dimensions[r].height = fit_height([
            (ws2.cell(row=r, column=2).value, W2[1]),
            (ws2.cell(row=r, column=3).value, W2[2]),
        ], line=14)
        for c in range(1, 4):
            cell = ws2.cell(row=r, column=c)
            cell.border = BORDER
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            cell.font = Font(size=9)
        ws2.cell(row=r, column=2).font = Font(size=9, name="Consolas", bold=True)

    # ---------------- Sheet3 接口链路 ----------------
    ws3 = wb.create_sheet("接口链路")
    ws3.append(["步骤", "接口", "方向", "字段", "类型", "必填", "说明"])
    for a in APIS:
        ws3.append(list(a))
    W3 = [13, 64, 8, 50, 18, 8, 56]
    style_header(ws3, W3, required_cols=(6,))
    for r in range(2, ws3.max_row + 1):
        ws3.row_dimensions[r].height = fit_height([
            (ws3.cell(row=r, column=2).value, W3[1]),
            (ws3.cell(row=r, column=4).value, W3[3]),
            (ws3.cell(row=r, column=7).value, W3[6]),
        ])
        for c in range(1, 8):
            cell = ws3.cell(row=r, column=c)
            cell.border = BORDER
            cell.alignment = Alignment(vertical="center", wrap_text=(c in (2, 4, 7)),
                                       horizontal="center" if c in (1, 3, 6) else "left")
            cell.font = Font(size=9)
        ws3.cell(row=r, column=4).font = Font(size=9, name="Consolas")
        ws3.cell(row=r, column=2).font = Font(size=9, name="Consolas", color="404040")
        if ws3.cell(row=r, column=3).value == "响应":
            for c in range(1, 8):
                ws3.cell(row=r, column=c).fill = PatternFill("solid", fgColor="F2F7FF")

    wb.save(OUT)
    print("生成:", OUT)
    print(f"字段 {len(FIELDS)} 条（必填 {req}）｜接口字段 {len(APIS)} 条｜类型说明 {len(TYPES)} 条")


if __name__ == "__main__":
    build()
