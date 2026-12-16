-- 示例脚本。所有店铺和草稿编号均为虚构数据，请勿直接对业务库执行。
-- 只导入 12 月 12 日下午 11 个指定草稿，任何一项核验失败都会使批次回滚。
CREATE TEMPORARY TABLE expected_drafts (
  mall_id BIGINT UNSIGNED, draft_id BIGINT UNSIGNED, PRIMARY KEY(mall_id,draft_id)
);
INSERT INTO expected_drafts VALUES
(98660000000000002,88000000000000001),(98660000000000003,88000000000000003),
(98660000000000005,88000000000000005),(98660000000000002,88000000000000006),
(98660000000000003,88000000000000007),(98660000000000005,88000000000000008),
(98660000000000002,88000000000000009),(98660000000000003,88000000000000010),
(98660000000000003,88000000000000011),(98660000000000002,88000000000000012),
(98660000000000005,88000000000000013);
CREATE TEMPORARY TABLE checked_drafts LIKE existing_product_drafts;
CREATE TEMPORARY TABLE batch_guard (n INT NOT NULL CHECK(n=11));
START TRANSACTION;
INSERT INTO checked_drafts
 (mall_id,draft_id,archive_item_id,item_key,product_name,draft_detail,draft_request,
  verification_status,archive_updated_at)
SELECT x.mall_id,x.draft_id,i.id,i.商品标识,i.商品标题,
 JSON_EXTRACT(q.response_body,'$.result'),r.request_body,s.status,i.updated_at
FROM expected_drafts x
JOIN listing_archive_store s ON s.store_id=CAST(x.mall_id AS CHAR) AND s.draft_id=CAST(x.draft_id AS CHAR)
JOIN listing_archive_item i ON i.id=s.item_id
JOIN listing_archive_response q ON q.item_id=s.item_id AND q.store_id=s.store_id
 AND q.endpoint='/visage-agent-seller/product/draft/query'
JOIN listing_archive_response r ON r.item_id=s.item_id AND r.store_id=s.store_id
 AND r.endpoint='/visage-agent-seller/product/draft/save'
WHERE s.status='verified' AND s.product_id IS NULL
 AND i.updated_at >= '2026-12-12 14:00' AND i.updated_at < '2026-12-12 15:00'
 AND q.http_status=200 AND r.http_status=200
 AND JSON_EXTRACT(q.response_body,'$.success')=TRUE AND JSON_EXTRACT(r.response_body,'$.success')=TRUE
 AND q.request_body->'$.productDraftId'=x.draft_id AND r.request_body->'$.productDraftId'=x.draft_id
 AND JSON_TYPE(JSON_EXTRACT(q.response_body,'$.result.productId'))='NULL'
 AND JSON_EXTRACT(q.response_body,'$.result.productName')=r.request_body->'$.productName'
 AND BINARY r.request_body->>'$.productName'=BINARY i.商品标题
 AND JSON_LENGTH(q.response_body,'$.result.productSkcList')>0;
INSERT INTO batch_guard SELECT COUNT(*) FROM checked_drafts;
INSERT INTO existing_product_drafts
 SELECT c.* FROM checked_drafts c LEFT JOIN existing_product_drafts d USING(mall_id,draft_id)
 WHERE d.draft_id IS NULL;
INSERT INTO batch_guard SELECT COUNT(*) FROM checked_drafts c JOIN existing_product_drafts d USING(mall_id,draft_id)
 WHERE c.archive_item_id=d.archive_item_id AND c.draft_detail=d.draft_detail AND c.draft_request=d.draft_request
 AND c.product_name=d.product_name AND c.item_key=d.item_key AND d.verification_status='verified';
COMMIT;
