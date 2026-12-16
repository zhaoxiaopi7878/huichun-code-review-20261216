CREATE TABLE IF NOT EXISTS 敏感类型码字典 (
    敏感属性 VARCHAR(32) NOT NULL PRIMARY KEY,
    敏感类型码 INT UNSIGNED NULL UNIQUE,
    CHECK ((敏感属性 = '普货' AND 敏感类型码 IS NULL) OR
           (敏感属性 <> '普货' AND 敏感类型码 IS NOT NULL AND 敏感类型码 BETWEEN 100000 AND 999999))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='Temu SKU 物流敏感属性，普货不传敏感类型码';

-- 只补齐缺项，重复初始化不覆盖已维护的映射。
INSERT INTO 敏感类型码字典 (敏感属性, 敏感类型码) VALUES
    ('普货', NULL), ('纯电', 110001), ('内电', 120001), ('磁性', 130001),
    ('液体', 140001), ('粉末', 150001), ('膏体', 160001), ('刀具', 170001)
ON DUPLICATE KEY UPDATE 敏感属性 = 敏感属性;

-- 仅描述 SKU 物流敏感信息。类目合规、运输鉴定及其他资质不在本表中。
-- 数据来源：商家中心商品编辑页及 queryProductSensitiveLimitInfo，2026-12-12 核对。
-- 参考上限是核对时的后台配置，店铺和类目可能调整，以当次平台要求为准。
CREATE TABLE IF NOT EXISTS 敏感属性补充字段 (
    敏感属性 VARCHAR(32) NOT NULL,
    字段名称 VARCHAR(32) NOT NULL,
    填写要求 VARCHAR(20) NOT NULL,
    输入单位 VARCHAR(12) NOT NULL,
    接口字段 VARCHAR(64) NOT NULL COMMENT '相对于 productSkuSensitiveLimitReq 的字段路径',
    接口单位 VARCHAR(12) NOT NULL,
    换算倍率 INT UNSIGNED NOT NULL,
    最多小数位 TINYINT UNSIGNED NOT NULL,
    参考上限 INT UNSIGNED NOT NULL COMMENT '按输入单位记录，非固定平台常量',
    填写说明 VARCHAR(255) NOT NULL,
    PRIMARY KEY (敏感属性, 字段名称),
    UNIQUE KEY uq_sensitive_param (敏感属性, 接口字段),
    FOREIGN KEY (敏感属性) REFERENCES 敏感类型码字典 (敏感属性) ON UPDATE CASCADE,
    CHECK (换算倍率 > 0 AND 参考上限 > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='选择相应敏感属性后需要补充的 SKU 物流字段';

INSERT INTO 敏感属性补充字段
    (敏感属性, 字段名称, 填写要求, 输入单位, 接口字段, 接口单位, 换算倍率, 最多小数位, 参考上限, 填写说明)
VALUES
    ('纯电','储电容量','必填','Wh','maxBatteryCapacityHp','mWh',1000,3,200,
     '填该 SKU 的实际储电容量，正数，最多三位小数。不能直接填 mAh。'),
    ('内电','储电容量','必填','Wh','maxBatteryCapacityHp','mWh',1000,3,100,
     '填该 SKU 的实际储电容量，正数，最多三位小数。不能直接填 mAh。'),
    ('液体','液体容量','必填','mL','maxLiquidCapacityHp','μL',1000,1,1000,
     '填实际液体容量，正数，最多一位小数。不能将净含量克数或包装体积直接当作容量。'),
    ('刀具','刀具长度','必填','cm','maxKnifeLengthHp','μm',10000,1,110,
     '按平台表单填正数，最多一位小数。'),
    ('刀具','刀尖角度','按类目','度','knifeTipAngle.degrees','度',1,0,360,
     '通常填 1 至 360 的整数，类目配置 matchKnifeTipAngleNotRequired 为真时免填。')
ON DUPLICATE KEY UPDATE 字段名称 = 字段名称;

CREATE OR REPLACE SQL SECURITY INVOKER VIEW 敏感属性填写字典 AS
SELECT IF(d.敏感类型码 IS NULL,0,1) AS 是否敏感, d.敏感属性, d.敏感类型码,
       COALESCE(f.填写要求,'无需补填') AS 填写要求, f.字段名称, f.输入单位, f.最多小数位, f.参考上限,
       f.接口字段, f.接口单位, f.换算倍率,
       CASE WHEN d.敏感类型码 IS NULL THEN '是否敏感填 0，敏感属性留空，不传类型码及限制值。'
            WHEN f.字段名称 IS NULL THEN '仅填写敏感属性名称，无额外物流数值项。'
            ELSE f.填写说明 END AS 填写说明,
       -- 仅为商家后台「敏感品文件」列出的申请材料，不是普通草稿的必填项。
       CASE WHEN d.敏感属性 IN ('纯电','内电') THEN 'MSDS、运输鉴定报告、UN38.3 测试报告、1.2 米跌落测试报告'
            WHEN d.敏感属性 IN ('液体','粉末','膏体') THEN 'MSDS、运输鉴定报告'
            WHEN d.敏感属性='磁性' THEN '磁性检测报告'
            ELSE NULL END AS 申请非敏感品承运时的参考文件
FROM 敏感类型码字典 d LEFT JOIN 敏感属性补充字段 f ON f.敏感属性=d.敏感属性;

CREATE TABLE IF NOT EXISTS listing_archive_item (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    scope_hash BINARY(32) NOT NULL,
    scope_path TEXT NOT NULL,
    `商品标识` VARCHAR(255) NOT NULL,
    stage VARCHAR(16) NULL,
    source_digest CHAR(64) NULL,
    image_digest CHAR(64) NULL,
    target_stores TEXT NULL,
    image_folder TEXT NULL,
    `商品图片标识` TEXT, `店铺ID` TEXT, `商品标题` TEXT, `类目路径` TEXT, `类目属性` MEDIUMTEXT,
    `规格1名称` TEXT, `规格1值` TEXT, `规格2名称` TEXT, `规格2值` TEXT, `SKU编码` TEXT,
    `供应商价格(元)` DECIMAL(32,12), `币种` VARCHAR(16), `SKU价格(元)` DECIMAL(32,12),
    `建议售价(USD)` DECIMAL(32,12), `库存` BIGINT UNSIGNED, `产地国家` VARCHAR(32),
    `产地地区ID` VARCHAR(64), `毛重(g)` DECIMAL(32,12), `净重(g)` DECIMAL(32,12),
    `长(mm)` BIGINT UNSIGNED, `宽(mm)` BIGINT UNSIGNED, `高(mm)` BIGINT UNSIGNED,
    `是否敏感(0/1)` TINYINT UNSIGNED, `敏感类型码` BIGINT UNSIGNED,
    `包装形状` INT UNSIGNED, `包装类型` INT UNSIGNED, `净含量数值(g)` DECIMAL(32,12),
    `净含量单位码` INT UNSIGNED, `件数` BIGINT UNSIGNED, `件数单位码` INT UNSIGNED,
    `合规协议版本` TEXT, `合规协议URL` TEXT,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    UNIQUE KEY uq_scope_item (scope_hash, `商品标识`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_as_ci;

CREATE TABLE IF NOT EXISTS listing_archive_store (
    item_id BIGINT UNSIGNED NOT NULL,
    store_id VARCHAR(64) CHARACTER SET ascii NOT NULL,
    status VARCHAR(32) NULL,
    draft_id VARCHAR(64) CHARACTER SET ascii NULL,
    product_id VARCHAR(64) CHARACTER SET ascii NULL,
    verification_snapshot JSON NULL,
    PRIMARY KEY (item_id, store_id),
    KEY ix_store_draft (store_id, draft_id),
    FOREIGN KEY (item_id) REFERENCES listing_archive_item(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS listing_archive_response (
    item_id BIGINT UNSIGNED NOT NULL,
    store_id VARCHAR(64) CHARACTER SET ascii NOT NULL,
    endpoint VARCHAR(200) CHARACTER SET ascii NOT NULL,
    http_status SMALLINT UNSIGNED NOT NULL,
    request_body JSON NOT NULL,
    response_body LONGTEXT NOT NULL,
    PRIMARY KEY (item_id, store_id, endpoint),
    FOREIGN KEY (item_id, store_id) REFERENCES listing_archive_store(item_id, store_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS 上架商品记录表 (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    批次号 CHAR(32) CHARACTER SET ascii NOT NULL,
    上架时间 DATETIME(6) NOT NULL COMMENT '北京时间，批次完成草稿核验的时间',
    商品档案ID BIGINT UNSIGNED NOT NULL,
    商品标识 VARCHAR(255) NOT NULL,
    商品标题 TEXT NOT NULL,
    商品图片标识 VARCHAR(255) NOT NULL,
    店铺ID VARCHAR(64) CHARACTER SET ascii NOT NULL,
    草稿ID VARCHAR(64) CHARACTER SET ascii NOT NULL,
    源表行号 INT UNSIGNED NOT NULL,
    源表标记 BINARY(32) NOT NULL,
    文件摘要 CHAR(64) CHARACTER SET ascii NOT NULL COMMENT '原始工作簿的 SHA-256',
    归档文件 TEXT NOT NULL,
    归档状态 VARCHAR(16) NOT NULL,
    UNIQUE KEY uq_batch_item_store (批次号, 商品档案ID, 店铺ID),
    KEY ix_pending_file (源表标记, 归档状态),
    KEY ix_store_time (店铺ID, 上架时间),
    FOREIGN KEY (商品档案ID) REFERENCES listing_archive_item(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='每个成功草稿批次逐商品逐店铺的记录';

CREATE TABLE IF NOT EXISTS 已上架商品 (
    商品档案ID BIGINT UNSIGNED PRIMARY KEY,
    资料摘要 BINARY(32) NOT NULL UNIQUE,
    商品独立编码 VARCHAR(300) NOT NULL,
    上架时间 DATETIME(6) NOT NULL COMMENT '北京时间，第一家店铺成功时固定',
    时间来源 VARCHAR(20) NOT NULL,
    商品图片标识 VARCHAR(255) NOT NULL,
    商品标识 VARCHAR(255) NOT NULL,
    商品标题 TEXT NOT NULL,
    UNIQUE KEY uq_listing_code (商品独立编码),
    KEY ix_listing_time (上架时间,商品档案ID),
    FOREIGN KEY (商品档案ID) REFERENCES listing_archive_item(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS 已上架商品回执 (
    商品档案ID BIGINT UNSIGNED NOT NULL,
    店铺ID VARCHAR(64) CHARACTER SET ascii NOT NULL,
    结果 VARCHAR(16) CHARACTER SET ascii NOT NULL,
    平台编号 VARCHAR(64) CHARACTER SET ascii NOT NULL COMMENT '核验成功的草稿ID或创建成功的商品ID',
    草稿ID VARCHAR(64) CHARACTER SET ascii NULL,
    记录时间 DATETIME(6) NOT NULL,
    时间来源 VARCHAR(20) NOT NULL,
    PRIMARY KEY (商品档案ID,店铺ID,结果,平台编号),
    FOREIGN KEY (商品档案ID) REFERENCES 已上架商品(商品档案ID)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
