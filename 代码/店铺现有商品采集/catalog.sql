-- MySQL 8.0. 先创建 existing_products；草稿单独使用真实草稿键。
CREATE TABLE IF NOT EXISTS existing_product_drafts (
  mall_id BIGINT UNSIGNED NOT NULL,
  draft_id BIGINT UNSIGNED NOT NULL,
  archive_item_id BIGINT UNSIGNED NOT NULL,
  item_key VARCHAR(255) NOT NULL,
  product_name TEXT NOT NULL,
  draft_detail JSON NOT NULL COMMENT '平台 draft/query 的 result',
  draft_request JSON NOT NULL COMMENT '保存草稿请求，保留 SKU、价格、属性、图片及包装',
  verification_status VARCHAR(32) NOT NULL,
  archive_updated_at DATETIME(6) NOT NULL,
  imported_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY(mall_id,draft_id),
  KEY by_item(archive_item_id),
  CHECK(mall_id>0 AND draft_id>0 AND JSON_TYPE(draft_detail)='OBJECT'
        AND JSON_TYPE(draft_request)='OBJECT')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS product_status_dictionary (
  field_name VARCHAR(64) NOT NULL,
  status_code INT NOT NULL,
  status_name VARCHAR(128) NULL COMMENT '未核实含义时留空',
  source VARCHAR(200) NOT NULL,
  PRIMARY KEY(field_name,status_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Temu 商品列表 4194.f8e0525d.chunk.js 模块 88967 的 FO、o1、f3 和中文语言包。
-- -1 是“全部”筛选器，不作为商品状态。草稿是本地记录类型，无平台 SKC 状态码。
INSERT INTO product_status_dictionary VALUES
 ('productCertAuditStatus',1,'待上传','Temu goods/list 4194.f8e0525d 资质上传状态'),
 ('productCertAuditStatus',2,'上传中','Temu goods/list 4194.f8e0525d 资质上传状态'),
 ('productCertAuditStatus',3,'上传失败','Temu goods/list 4194.f8e0525d 资质上传状态'),
 ('productCertAuditStatus',4,'上传成功','Temu goods/list 4194.f8e0525d 资质上传状态'),
 ('guideFileStatus',1,'待处理','Temu goods/list 4385.98f4846e 说明书'),
 ('guideFileStatus',2,'处理中','Temu goods/list 4385.98f4846e 说明书'),
 ('guideFileStatus',3,'处理成功','Temu goods/list 4385.98f4846e 说明书'),
 ('guideFileStatus',4,'处理失败','Temu goods/list 4385.98f4846e 说明书'),
 ('guideFileStatus',5,'待核对','Temu goods/list 4385.98f4846e 说明书'),
 ('flowLimitStatus',1,'商品流量预测将下降','Temu product-list.d6a3bcbf Dr.PreReduce'),
 ('flowLimitStatus',2,'商品流量近期有下降','Temu product-list.d6a3bcbf Dr.Reduce'),
 ('skcTopStatus',0,'未发布到站点','Temu goods/list 4194.f8e0525d FO'),
 ('skcTopStatus',100,'在售中','Temu goods/list 4194.f8e0525d FO'),
 ('skcTopStatus',200,'已下架/已终止','Temu goods/list 4194.f8e0525d FO'),
 ('skcTopStatus',300,'已删除','Temu goods/list 4194.f8e0525d FO'),
 ('skcSecondaryStatus',1,'已下架','Temu goods/list 4194.f8e0525d o1'),
 ('skcSecondaryStatus',2,'已终止','Temu goods/list 4194.f8e0525d o1'),
 ('skcSiteStatus',0,'否','Temu goods/list 是否在售 4194.f8e0525d f3'),
 ('skcSiteStatus',1,'是','Temu goods/list 是否在售 4194.f8e0525d f3')
 AS incoming ON DUPLICATE KEY UPDATE
 source=IF(product_status_dictionary.status_name IS NULL,incoming.source,product_status_dictionary.source),
 status_name=COALESCE(product_status_dictionary.status_name,incoming.status_name);

CREATE TABLE IF NOT EXISTS product_status_history (
  mall_id BIGINT UNSIGNED NOT NULL,
  product_id BIGINT UNSIGNED NOT NULL,
  skc_id BIGINT UNSIGNED NOT NULL COMMENT '列表没有款式 ID 时用 0',
  observed_at DATETIME(6) NOT NULL COMMENT '北京时间，旧数据按原采集文件修改时间',
  skc_status INT NULL,
  skc_top_status INT NULL,
  skc_secondary_status INT NULL,
  skc_site_status INT NULL,
  remove_status INT NULL,
  raw_status JSON NOT NULL,
  PRIMARY KEY(mall_id,product_id,skc_id,observed_at),
  FOREIGN KEY(mall_id,product_id) REFERENCES existing_products(mall_id,product_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS product_status_counts (
  mall_id BIGINT UNSIGNED NOT NULL,
  observed_at DATETIME(6) NOT NULL,
  count_result JSON NOT NULL COMMENT 'Temu product/skc/countStatus 原始状态分组及数量',
  PRIMARY KEY(mall_id,observed_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE OR REPLACE SQL SECURITY INVOKER VIEW existing_product_catalog AS
SELECT e.mall_id,'product' AS record_type,e.product_id,NULL AS draft_id,
  NULLIF(h.skc_id,0) AS skc_id,
  JSON_UNQUOTE(JSON_EXTRACT(e.product_records,'$[0].productName')) AS product_name,
  h.skc_top_status AS status_code,COALESCE(t.status_name,'待核实') AS status_name,
  h.skc_secondary_status,sub.status_name AS secondary_name,h.skc_site_status,
  site.status_name AS is_on_sale,h.skc_status,h.remove_status,h.observed_at,
  NULL AS item_key, NULL AS verification_status
FROM existing_products e
LEFT JOIN product_status_history h ON h.mall_id=e.mall_id AND h.product_id=e.product_id
 AND h.observed_at=(SELECT MAX(h2.observed_at) FROM product_status_history h2
 WHERE h2.mall_id=h.mall_id AND h2.product_id=h.product_id AND h2.skc_id=h.skc_id)
LEFT JOIN product_status_dictionary t ON t.field_name='skcTopStatus' AND t.status_code=h.skc_top_status
LEFT JOIN product_status_dictionary sub ON sub.field_name='skcSecondaryStatus' AND sub.status_code=h.skc_secondary_status
LEFT JOIN product_status_dictionary site ON site.field_name='skcSiteStatus' AND site.status_code=h.skc_site_status
UNION ALL
SELECT mall_id,'draft',NULL,draft_id,NULL,product_name,NULL,'草稿',NULL,NULL,NULL,NULL,
 NULL,NULL,archive_updated_at,item_key,verification_status FROM existing_product_drafts;

-- 只展示观测到的组合；相同内部码允许对应多个主状态。
CREATE OR REPLACE SQL SECURITY INVOKER VIEW product_status_observed AS
SELECT h.skc_status,h.skc_top_status,d.status_name,h.skc_site_status,
       COUNT(*) AS snapshot_count,COUNT(DISTINCT h.mall_id,h.product_id,h.skc_id) AS style_count,
       MAX(h.observed_at) AS last_seen_at
FROM product_status_history h LEFT JOIN product_status_dictionary d
 ON d.field_name='skcTopStatus' AND d.status_code=h.skc_top_status
GROUP BY h.skc_status,h.skc_top_status,d.status_name,h.skc_site_status;
