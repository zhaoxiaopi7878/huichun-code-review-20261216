CREATE TABLE existing_products (
    mall_id BIGINT UNSIGNED NOT NULL,
    product_id BIGINT UNSIGNED NOT NULL,
    product_records JSON NOT NULL COMMENT 'Complete distinct pageItems for this product',
    first_seen_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (mall_id, product_id),
    CHECK (mall_id > 0 AND product_id > 0),
    CHECK (JSON_TYPE(product_records) = 'ARRAY' AND JSON_LENGTH(product_records) > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
