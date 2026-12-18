CREATE TABLE IF NOT EXISTS attribution_revision (
 batch_id CHAR(32) NOT NULL, store_id BIGINT UNSIGNED NOT NULL, product_id BIGINT UNSIGNED NOT NULL,
 profile_id VARCHAR(64) NOT NULL,campaign_id VARCHAR(64) NOT NULL,ad_group_id VARCHAR(64) NOT NULL,
 target_id VARCHAR(64) NOT NULL,report_date DATE NOT NULL,attribution_days INT NOT NULL,report_scope VARCHAR(32) NOT NULL,
 revision BIGINT UNSIGNED NOT NULL,observed_date DATE NOT NULL,spend DECIMAL(18,4) NOT NULL,
 attributed_purchases BIGINT NOT NULL,ad_sales DECIMAL(18,4) NOT NULL,maturity_status VARCHAR(24) NOT NULL,
 currency CHAR(3) NOT NULL,sample_set VARCHAR(16) NOT NULL,mode VARCHAR(16) NOT NULL,
 PRIMARY KEY(batch_id,sample_set,store_id,profile_id,campaign_id,ad_group_id,target_id,report_date,attribution_days,report_scope,revision),
 FOREIGN KEY(batch_id) REFERENCES ops_batch(id) ON DELETE CASCADE,FOREIGN KEY(store_id,product_id) REFERENCES product_sku(store_id,id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
