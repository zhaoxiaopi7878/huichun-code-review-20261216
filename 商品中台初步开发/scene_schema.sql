-- MySQL 8.0，增量安装，不变更已有商品、账号或上架记录。
CREATE TABLE IF NOT EXISTS 主营品类 (
    主营品类 VARCHAR(64) NOT NULL PRIMARY KEY,
    CHECK (CHAR_LENGTH(TRIM(主营品类)) > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='运营主营品类，与平台类目分开维护';

CREATE TABLE IF NOT EXISTS 商品场景规则 (
    场景ID CHAR(9) NOT NULL PRIMARY KEY,
    场景名称 VARCHAR(255) NOT NULL,
    主营品类 VARCHAR(64) NULL COMMENT '空值表示有场景但归属待核对',
    启用 BOOLEAN NOT NULL DEFAULT TRUE,
    更新时间 DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    KEY idx_scene_name (场景名称),
    KEY idx_scene_category (主营品类, 启用),
    FOREIGN KEY (主营品类) REFERENCES 主营品类 (主营品类),
    CHECK (REGEXP_LIKE(场景ID, '^CJ[0-9]{7}$', 'c')),
    CHECK (CHAR_LENGTH(TRIM(场景名称)) > 0),
    CHECK (启用 IN (0,1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='同一名称可以对应多个场景编号或主营品类';

CREATE TABLE IF NOT EXISTS 图片组场景匹配 (
    匹配ID BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    图库键 BINARY(32) NOT NULL COMMENT '规范化的图库目录 SHA-256',
    图片组键 BINARY(32) NOT NULL COMMENT '小写文件夹名称 SHA-256',
    图片组名称 VARCHAR(255) NOT NULL,
    图片签名 BINARY(32) NOT NULL,
    匹配状态 VARCHAR(16) NOT NULL COMMENT 'id 编号、name 名称、unknown 未知编号、unmatched 未命中、review 待核对、ambiguous 多解',
    场景ID CHAR(9) NULL COMMENT '允许记录规则表中尚未收录的编号',
    场景名称 VARCHAR(255) NULL,
    主营品类 VARCHAR(64) NULL,
    在清单 BOOLEAN NOT NULL DEFAULT TRUE,
    扫描时间 DATETIME(6) NOT NULL,
    UNIQUE KEY uq_scene_group (图库键, 图片组键),
    KEY idx_scene_queue (图库键, 在清单, 主营品类),
    CHECK (在清单 IN (0,1)),
    CHECK ((匹配状态 IN ('id','name') AND 主营品类 IS NOT NULL) OR
           (匹配状态 IN ('unknown','unmatched','review','ambiguous') AND 主营品类 IS NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='每个图库内每组一行，保留扫描时的匹配快照，移出清单不删除';

CREATE TABLE IF NOT EXISTS 上架轮流分配记录 (
    分配ID BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    匹配ID BIGINT UNSIGNED NOT NULL,
    图片签名 BINARY(32) NOT NULL,
    主营品类 VARCHAR(64) NOT NULL,
    轮转序号 BIGINT UNSIGNED NOT NULL,
    运营账号ID VARCHAR(64) NOT NULL,
    分配时间 DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    UNIQUE KEY uq_assignment_turn (主营品类, 轮转序号),
    KEY idx_assignment_group (匹配ID, 分配时间),
    FOREIGN KEY (匹配ID) REFERENCES 图片组场景匹配 (匹配ID),
    CHECK (轮转序号 > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='预留轮流分配流水，扫描图片组时不生成分配记录';
