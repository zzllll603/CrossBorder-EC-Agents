CREATE TABLE IF NOT EXISTS dataset_coverage (
 batch_id CHAR(32) NOT NULL,sample_set VARCHAR(16) NOT NULL,start_date DATE NOT NULL,end_date DATE NOT NULL,
 sku_count INT UNSIGNED NOT NULL,PRIMARY KEY(batch_id,sample_set),CHECK(end_date>=start_date),
 FOREIGN KEY(batch_id) REFERENCES ops_batch(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

INSERT INTO dataset_coverage(batch_id,sample_set,start_date,end_date,sku_count)
 SELECT batch_id,sample_set,MIN(business_date),MAX(business_date),COUNT(DISTINCT product_id)
 FROM sales_traffic_daily GROUP BY batch_id,sample_set ON DUPLICATE KEY UPDATE sku_count=VALUES(sku_count);
