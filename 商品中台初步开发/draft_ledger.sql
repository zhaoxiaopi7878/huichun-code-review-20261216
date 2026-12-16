-- 每次真实投递独立建档。业务快照只插入，平台编号、核验结果仅在首次取得时补齐。
CREATE TABLE IF NOT EXISTS 草稿上架明细 (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    投递号 BINARY(16) NOT NULL UNIQUE,
    店铺ID VARCHAR(64) CHARACTER SET ascii NOT NULL,
    店铺名称 VARCHAR(255) NOT NULL,
    草稿ID VARCHAR(64) CHARACTER SET ascii NULL,
    商品标识 VARCHAR(255) NOT NULL,
    商品独立编码 VARCHAR(300) NULL,
    商品标题 TEXT NOT NULL,
    图片组 TEXT NOT NULL,
    来源 VARCHAR(20) NOT NULL,
    操作人 VARCHAR(128) NULL,
    修订号 BIGINT UNSIGNED NULL,
    记录时间 DATETIME(6) NOT NULL COMMENT '北京时间，历史回填采用原回执时间',
    时间来源 VARCHAR(20) NOT NULL,
    核验时间 DATETIME(6) NULL,
    商品快照 JSON NOT NULL,
    图片清单 JSON NOT NULL,
    核验快照 JSON NULL,
    UNIQUE KEY uq_receipt (店铺ID, 草稿ID),
    KEY ix_recorded (记录时间,id),
    KEY ix_code (商品标识),
    KEY ix_draft (草稿ID),
    CHECK (核验时间 IS NULL OR (草稿ID IS NOT NULL AND 商品独立编码 IS NOT NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- 同一接口多次调用都单独保存，历史回填缺少时间的报文不推测其时间。
CREATE TABLE IF NOT EXISTS 草稿上架事件 (
    投递号 BINARY(16) NOT NULL,
    序号 SMALLINT UNSIGNED NOT NULL,
    阶段 VARCHAR(32) NOT NULL,
    发生时间 DATETIME(6) NULL,
    响应码 SMALLINT UNSIGNED NULL,
    请求 JSON NULL,
    响应 LONGTEXT NULL,
    PRIMARY KEY (投递号,序号),
    FOREIGN KEY (投递号) REFERENCES 草稿上架明细(投递号)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
