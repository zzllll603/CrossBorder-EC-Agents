CREATE TABLE IF NOT EXISTS sync_report_reference (
    job_id CHAR(32) PRIMARY KEY,
    provider VARCHAR(32) NOT NULL,
    report_id VARCHAR(128) NOT NULL,
    FOREIGN KEY(job_id) REFERENCES ops_sync_job(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
