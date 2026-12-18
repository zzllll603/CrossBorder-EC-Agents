CREATE TABLE IF NOT EXISTS ops_import_job (
    batch_id CHAR(32) PRIMARY KEY,
    tenant CHAR(64) NOT NULL,
    actor VARCHAR(128) NOT NULL,
    request_key VARCHAR(100) NOT NULL,
    state VARCHAR(16) NOT NULL,
    error_message VARCHAR(200),
    requested_at TIMESTAMP(6) DEFAULT CURRENT_TIMESTAMP(6),
    UNIQUE(tenant,request_key),
    INDEX(state,requested_at),
    FOREIGN KEY(batch_id) REFERENCES ops_batch(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
