CREATE TABLE IF NOT EXISTS ops_workspace (
  tenant CHAR(64) PRIMARY KEY, active_batch CHAR(32), version BIGINT NOT NULL DEFAULT 0
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS ops_batch (
  id CHAR(32) PRIMARY KEY, tenant CHAR(64) NOT NULL, actor VARCHAR(128) NOT NULL,
  digest CHAR(64) NOT NULL, base_version BIGINT NOT NULL, state VARCHAR(20) NOT NULL,
  report JSON NOT NULL, source_rows JSON, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  commit_key VARCHAR(100), committed_at TIMESTAMP NULL,
  UNIQUE(tenant,commit_key), KEY(tenant,digest,state)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS ops_product (
  tenant CHAR(64) NOT NULL, batch CHAR(32) NOT NULL, store VARCHAR(64) NOT NULL,
  sku VARCHAR(128) NOT NULL, product_ref VARCHAR(128) NOT NULL, platform VARCHAR(32) NOT NULL,
  item_id VARCHAR(128), mapping JSON NOT NULL,
  PRIMARY KEY(tenant,batch,store,sku), KEY(tenant,batch,product_ref)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS ops_daily (
  tenant CHAR(64) NOT NULL, batch CHAR(32) NOT NULL, store VARCHAR(64) NOT NULL,
  sample VARCHAR(16) NOT NULL, sku VARCHAR(128) NOT NULL, day DATE NOT NULL,
  units BIGINT NOT NULL, sales DECIMAL(22,2) NOT NULL, spend DECIMAL(22,2),
  profit DECIMAL(22,2), facts JSON NOT NULL,
  PRIMARY KEY(tenant,batch,store,sample,day,sku)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS ops_task (
  id CHAR(32) PRIMARY KEY, tenant CHAR(64) NOT NULL, store VARCHAR(64) NOT NULL,
  batch CHAR(32) NOT NULL, actor VARCHAR(128) NOT NULL, params JSON NOT NULL, state VARCHAR(20) NOT NULL,
  dedup CHAR(64) NOT NULL, result JSON, created_at TIMESTAMP(6) DEFAULT CURRENT_TIMESTAMP(6),
  UNIQUE(tenant,dedup), KEY(state,created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS ops_alert (
  id CHAR(64) PRIMARY KEY, tenant CHAR(64) NOT NULL, store VARCHAR(64) NOT NULL,
  batch CHAR(32) NOT NULL, sample VARCHAR(16) NOT NULL, record JSON NOT NULL,
  acknowledged_by VARCHAR(128), created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  KEY(tenant,batch,store,sample)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS ops_action (
  id CHAR(32) PRIMARY KEY, tenant CHAR(64) NOT NULL, store VARCHAR(64) NOT NULL,
  batch CHAR(32) NOT NULL, actor VARCHAR(128) NOT NULL, resource CHAR(64) NOT NULL,
  request_key VARCHAR(100) NOT NULL, payload JSON NOT NULL, payload_hash CHAR(64) NOT NULL,
  proposal_version INT NOT NULL, decision VARCHAR(20) NOT NULL, approver VARCHAR(128),
  state VARCHAR(24) NOT NULL, reason VARCHAR(255) NOT NULL, verification JSON,
  created_at TIMESTAMP(6) DEFAULT CURRENT_TIMESTAMP(6), expires_at DATETIME NOT NULL,
  updated_at TIMESTAMP(6) DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  UNIQUE(tenant,request_key), KEY(tenant,resource,state), KEY(state,updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS ops_mock_resource (
  tenant CHAR(64) NOT NULL, resource CHAR(64) NOT NULL, current_value JSON NOT NULL,
  last_change DATETIME NULL, PRIMARY KEY(tenant,resource)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS ops_event (
  seq BIGINT AUTO_INCREMENT PRIMARY KEY, tenant CHAR(64) NOT NULL, object_id CHAR(32) NOT NULL,
  actor VARCHAR(128) NOT NULL, stage VARCHAR(32) NOT NULL, detail JSON NOT NULL,
  created_at TIMESTAMP(6) DEFAULT CURRENT_TIMESTAMP(6), KEY(tenant,object_id,seq)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS ops_sync_job (
  id CHAR(32) PRIMARY KEY, tenant CHAR(64) NOT NULL, actor VARCHAR(128) NOT NULL,
  integration CHAR(64) NOT NULL, store VARCHAR(64) NOT NULL, dataset VARCHAR(16) NOT NULL,
  request_key VARCHAR(100) NOT NULL, window_start DATE NOT NULL, window_end DATE NOT NULL,
  state VARCHAR(24) NOT NULL, attempts INT NOT NULL DEFAULT 0, run_id CHAR(32), reason VARCHAR(160),
  next_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, rows_changed INT NOT NULL DEFAULT 0,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(tenant,request_key), KEY(state,next_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS ops_sync_cursor (
  integration CHAR(64) PRIMARY KEY, last_day DATE, last_success_at DATETIME,
  next_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS ops_read_fact (
  integration CHAR(64) NOT NULL, tenant CHAR(64) NOT NULL, day DATE NOT NULL, item_key CHAR(64) NOT NULL,
  revision BIGINT NOT NULL, payload JSON NOT NULL, expires_on DATE NOT NULL,
  PRIMARY KEY(integration,day,item_key), KEY(expires_on)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
