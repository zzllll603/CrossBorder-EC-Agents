CREATE TABLE IF NOT EXISTS legacy_identity_map (
 tenant_id CHAR(64) NOT NULL,source_collection VARCHAR(64) NOT NULL,source_key VARCHAR(255) NOT NULL,
 source_hash CHAR(64) NOT NULL,target_key VARCHAR(128),mapping_status VARCHAR(32) NOT NULL,
 source_updated_at DATETIME(6),checked_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
 PRIMARY KEY(tenant_id,source_collection,source_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS channel_offer (
 product_id BIGINT UNSIGNED NOT NULL,observed_at DATETIME(6) NOT NULL,currency CHAR(3) NOT NULL,
 price DECIMAL(18,4) NOT NULL,stock BIGINT,offer_json JSON NOT NULL,source_version VARCHAR(64) NOT NULL,
 mode VARCHAR(16) NOT NULL,PRIMARY KEY(product_id,observed_at),
 FOREIGN KEY(product_id) REFERENCES product_sku(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS market_keyword_observation (
 store_id BIGINT UNSIGNED NOT NULL,source_key VARCHAR(128) NOT NULL,observed_at DATETIME(6) NOT NULL,
 keyword VARCHAR(255) NOT NULL,asin VARCHAR(128),search_volume BIGINT,sponsored_cpc DECIMAL(18,4),
 currency CHAR(3) NOT NULL,metrics_json JSON NOT NULL,mode VARCHAR(16) NOT NULL,
 PRIMARY KEY(store_id,source_key,observed_at),FOREIGN KEY(store_id) REFERENCES store_marketplace(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
