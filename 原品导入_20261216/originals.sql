-- MySQL 8  原品码沿用图片组的大小写，类目仅保存明确指定的默认末级 ID。
CREATE TABLE 原品库 (
    原品码 VARCHAR(128) COLLATE utf8mb4_0900_bin NOT NULL PRIMARY KEY,
    原品名 VARCHAR(255) NOT NULL,
    类目ID BIGINT UNSIGNED NULL COMMENT '默认末级类目，NULL 表示尚未指定',
    类目属性 TEXT NULL COMMENT '中台原品通用属性，每行 属性名=属性值，按类目模板选用',
    敏感属性 VARCHAR(32) NULL COMMENT '物流属性，空白未知，普货为明确非敏感',
    `毛重(g)` DECIMAL(14,4) NULL,
    `净重(g)` DECIMAL(14,4) NULL,
    `长(mm)` INT UNSIGNED NULL,
    `宽(mm)` INT UNSIGNED NULL,
    `高(mm)` INT UNSIGNED NULL,
    来源文件 VARCHAR(255) NOT NULL,
    来源表 VARCHAR(64) NOT NULL,
    来源行 INT UNSIGNED NOT NULL,
    文件摘要 BINARY(32) NOT NULL COMMENT '源文件 SHA-256',
    导入时间 DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    更新时间 DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    FOREIGN KEY (敏感属性) REFERENCES 敏感类型码字典 (敏感属性),
    CHECK (CHAR_LENGTH(TRIM(原品码)) > 0 AND 原品码 = TRIM(原品码)),
    CHECK (CHAR_LENGTH(TRIM(原品名)) > 0),
    CHECK (类目ID > 0),
    CHECK (`毛重(g)` > 0 AND `净重(g)` > 0 AND `净重(g)` <= `毛重(g)`),
    CHECK (`长(mm)` > 0 AND `宽(mm)` > 0 AND `高(mm)` > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='原品主数据，原品码与图片组首段精确匹配';

-- 一行一个属性，顺序与中台原文一致。仅生成行号，属性中的引号、反斜线及等号不需转义。
CREATE SQL SECURITY INVOKER VIEW 原品属性明细 AS
SELECT 原品码, 序号, SUBSTRING_INDEX(属性行, '=', 1) AS 属性名,
       SUBSTRING(属性行, LOCATE('=', 属性行) + 1) AS 属性值
FROM (
    SELECT o.原品码, j.序号,
           SUBSTRING_INDEX(SUBSTRING_INDEX(o.类目属性, CHAR(10), j.序号), CHAR(10), -1) AS 属性行
    FROM 原品库 AS o
    JOIN JSON_TABLE(
        IF(o.类目属性 IS NULL OR o.类目属性='', '[]',
           CONCAT('[0', REPEAT(',0', CHAR_LENGTH(o.类目属性) -
                      CHAR_LENGTH(REPLACE(o.类目属性, CHAR(10), ''))), ']')),
        '$[*]' COLUMNS (序号 FOR ORDINALITY)
    ) AS j ON TRUE
) AS split_lines;
