CREATE TABLE IF NOT EXISTS tenant (
 id CHAR(64) PRIMARY KEY, name VARCHAR(160), status VARCHAR(24) NOT NULL DEFAULT 'ACTIVE',
 FOREIGN KEY(id) REFERENCES ops_workspace(tenant) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS app_user (
 id VARCHAR(128) PRIMARY KEY, identity_ref VARCHAR(160) NOT NULL UNIQUE, status VARCHAR(24) NOT NULL DEFAULT 'ACTIVE'
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS user_tenant_role (
 tenant_id CHAR(64) NOT NULL, user_id VARCHAR(128) NOT NULL, role_name VARCHAR(32) NOT NULL,
 scope_json JSON NOT NULL, PRIMARY KEY(tenant_id,user_id,role_name),
 FOREIGN KEY(tenant_id) REFERENCES tenant(id) ON DELETE CASCADE, FOREIGN KEY(user_id) REFERENCES app_user(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS store_marketplace (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY, tenant_id CHAR(64) NOT NULL, platform VARCHAR(24) NOT NULL,
 store_code VARCHAR(64) NOT NULL,seller_id VARCHAR(128) NOT NULL,marketplace_id VARCHAR(64) NOT NULL,
 marketplace CHAR(2) NOT NULL,currency CHAR(3) NOT NULL,timezone VARCHAR(64) NOT NULL,status VARCHAR(24) NOT NULL,
 UNIQUE(tenant_id,platform,seller_id,marketplace_id),UNIQUE(tenant_id,id),UNIQUE(tenant_id,store_code),
 FOREIGN KEY(tenant_id) REFERENCES tenant(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS master_product (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,tenant_id CHAR(64) NOT NULL,product_ref VARCHAR(128) NOT NULL,
 name VARCHAR(500) NOT NULL,status VARCHAR(24) NOT NULL,UNIQUE(tenant_id,id),UNIQUE(tenant_id,product_ref),
 FOREIGN KEY(tenant_id) REFERENCES tenant(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS product_sku (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,tenant_id CHAR(64) NOT NULL,store_id BIGINT UNSIGNED NOT NULL,
 master_product_id BIGINT UNSIGNED NOT NULL,sku VARCHAR(128) NOT NULL,platform_item_id VARCHAR(128),
 asin VARCHAR(16),parent_asin VARCHAR(16),product_name VARCHAR(500) NOT NULL,category VARCHAR(128),
 fulfillment VARCHAR(24),status VARCHAR(32) NOT NULL,ingested_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
 UNIQUE(store_id,sku),UNIQUE(store_id,id),KEY(store_id,asin),
 FOREIGN KEY(tenant_id,store_id) REFERENCES store_marketplace(tenant_id,id) ON DELETE CASCADE,
 FOREIGN KEY(tenant_id,master_product_id) REFERENCES master_product(tenant_id,id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS product_batch_mapping (
 batch_id CHAR(32) NOT NULL,product_id BIGINT UNSIGNED NOT NULL,sample_set VARCHAR(16) NOT NULL,
 PRIMARY KEY(batch_id,product_id),FOREIGN KEY(product_id) REFERENCES product_sku(id),
 FOREIGN KEY(batch_id) REFERENCES ops_batch(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS product_spec (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,master_product_id BIGINT UNSIGNED NOT NULL,
 batch_id CHAR(32),version VARCHAR(64) NOT NULL,attribute_json JSON NOT NULL,verified_by VARCHAR(128),
 verification_status VARCHAR(24) NOT NULL,UNIQUE(master_product_id,version),
 FOREIGN KEY(master_product_id) REFERENCES master_product(id) ON DELETE CASCADE,
 FOREIGN KEY(batch_id) REFERENCES ops_batch(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS integration_account (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,tenant_id CHAR(64) NOT NULL,provider VARCHAR(64) NOT NULL,
 external_account_id VARCHAR(128) NOT NULL,secret_ref VARCHAR(255),scope_json JSON NOT NULL,status VARCHAR(24) NOT NULL,
 UNIQUE(tenant_id,provider,external_account_id),FOREIGN KEY(tenant_id) REFERENCES tenant(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS listing_draft (
 draft_id VARCHAR(128) PRIMARY KEY,product_id BIGINT UNSIGNED NOT NULL,platform VARCHAR(24) NOT NULL,
 content_json JSON NOT NULL,spec_version VARCHAR(128),policy_version VARCHAR(128),parent_id VARCHAR(128),
 content_hash CHAR(64) NOT NULL,review_status VARCHAR(32) NOT NULL,FOREIGN KEY(product_id) REFERENCES product_sku(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS inventory_pool_mapping (
 store_id BIGINT UNSIGNED NOT NULL,sku VARCHAR(128) NOT NULL,pool_key VARCHAR(128) NOT NULL,
 inventory_scope VARCHAR(128) NOT NULL, PRIMARY KEY(store_id,sku,pool_key),
 FOREIGN KEY(store_id,sku) REFERENCES product_sku(store_id,sku) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS fx_rate (
 base_currency CHAR(3) NOT NULL,quote_currency CHAR(3) NOT NULL,rate_date DATE NOT NULL,
 provider VARCHAR(64) NOT NULL,rate DECIMAL(20,10) NOT NULL CHECK(rate>0),
 PRIMARY KEY(base_currency,quote_currency,rate_date,provider)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS outbox_event (
 id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,tenant_id CHAR(64) NOT NULL,aggregate_id VARCHAR(128) NOT NULL,
 event_type VARCHAR(64) NOT NULL,payload_json JSON NOT NULL,publish_state VARCHAR(24) NOT NULL,
 available_at DATETIME(6) NOT NULL,KEY(publish_state,available_at),FOREIGN KEY(tenant_id) REFERENCES tenant(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
