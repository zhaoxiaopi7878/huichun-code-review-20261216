-- 一次性迁移。在 product_center 的五张采集表建好后执行。
ALTER TABLE upload_products
    ADD COLUMN `来源店铺ID` BIGINT UNSIGNED NULL INVISIBLE,
    ADD COLUMN `来源商品ID` BIGINT UNSIGNED NULL INVISIBLE,
    ADD CONSTRAINT upload_source_pair CHECK (
        (`来源店铺ID` IS NULL AND `来源商品ID` IS NULL)
        OR (`来源店铺ID` IS NOT NULL AND `来源商品ID` IS NOT NULL
            AND `来源店铺ID` > 0 AND `来源商品ID` > 0)
    ),
    ADD INDEX ix_upload_source (`来源店铺ID`, `来源商品ID`);

-- 四个结果集对应商品、SKU、属性、图片，保留 RecordNumber 和明细原有顺序。
-- 原始 JSON 仅在审计时按同一店铺和商品主键另取。
DELIMITER //
CREATE PROCEDURE read_collected_for_upload(IN mall BIGINT UNSIGNED, IN product BIGINT UNSIGNED)
SQL SECURITY INVOKER
READS SQL DATA
BEGIN
    SELECT * FROM collected_products WHERE MallId=mall AND ProductId=product ORDER BY RecordNumber;
    SELECT * FROM collected_skus WHERE MallId=mall AND ProductId=product ORDER BY RecordNumber, SheetRow;
    SELECT * FROM collected_attributes WHERE MallId=mall AND ProductId=product ORDER BY RecordNumber, SheetRow;
    SELECT * FROM collected_images WHERE MallId=mall AND ProductId=product ORDER BY RecordNumber, SheetRow;
END//
DELIMITER ;
