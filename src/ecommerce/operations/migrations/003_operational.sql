CREATE TABLE IF NOT EXISTS ad_profile (
 batch_id CHAR(32) NOT NULL,store_id BIGINT UNSIGNED NOT NULL,sample_set VARCHAR(16) NOT NULL,
 profile_id VARCHAR(64) NOT NULL,currency CHAR(3) NOT NULL,timezone VARCHAR(64) NOT NULL,
 integration_id BIGINT UNSIGNED,PRIMARY KEY(batch_id,store_id,sample_set,profile_id),
 FOREIGN KEY(batch_id) REFERENCES ops_batch(id) ON DELETE CASCADE,FOREIGN KEY(store_id) REFERENCES store_marketplace(id),
 FOREIGN KEY(integration_id) REFERENCES integration_account(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS ad_group (
 batch_id CHAR(32) NOT NULL,store_id BIGINT UNSIGNED NOT NULL,sample_set VARCHAR(16) NOT NULL,
 profile_id VARCHAR(64) NOT NULL,campaign_id VARCHAR(64) NOT NULL,ad_group_id VARCHAR(64) NOT NULL,
 default_bid DECIMAL(18,4),state VARCHAR(24),observed_at DATETIME(6),
 PRIMARY KEY(batch_id,store_id,sample_set,profile_id,campaign_id,ad_group_id),
 FOREIGN KEY(batch_id) REFERENCES ops_batch(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS ad_target (
 batch_id CHAR(32) NOT NULL,store_id BIGINT UNSIGNED NOT NULL,sample_set VARCHAR(16) NOT NULL,
 profile_id VARCHAR(64) NOT NULL,campaign_id VARCHAR(64) NOT NULL,ad_group_id VARCHAR(64) NOT NULL,
 target_id VARCHAR(64) NOT NULL,kind VARCHAR(32),expression_json JSON,bid DECIMAL(18,4),
 mapping_state VARCHAR(24) NOT NULL,observed_at DATETIME(6),
 PRIMARY KEY(batch_id,store_id,sample_set,profile_id,campaign_id,ad_group_id,target_id),
 FOREIGN KEY(batch_id) REFERENCES ops_batch(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE OR REPLACE SQL SECURITY INVOKER VIEW agent_task AS
 SELECT id AS task_id,tenant AS tenant_id,store AS store_code,batch AS batch_id,actor AS user_id,params AS request_json,state AS status,result,created_at FROM ops_task;

CREATE OR REPLACE SQL SECURITY INVOKER VIEW task_event AS
 SELECT e.seq,t.tenant AS tenant_id,t.id AS task_id,e.stage AS event_type,e.detail AS payload_json,e.created_at
 FROM ops_event e JOIN ops_task t ON t.id=e.object_id AND t.tenant=e.tenant;

CREATE OR REPLACE SQL SECURITY INVOKER VIEW metric_alert AS
 SELECT id AS alert_id,tenant AS tenant_id,store AS store_code,batch AS batch_id,sample AS sample_set,record AS evidence,acknowledged_by,created_at FROM ops_alert;

CREATE OR REPLACE SQL SECURITY INVOKER VIEW action_proposal AS
 SELECT id AS action_id,tenant AS tenant_id,store AS store_code,resource AS resource_key,
 JSON_UNQUOTE(JSON_EXTRACT(payload,'$.action_type')) AS action_type,
 JSON_UNQUOTE(JSON_EXTRACT(payload,'$.mode')) AS execution_mode,proposal_version,payload_hash,
 payload,decision AS status,expires_at,created_at FROM ops_action;

CREATE OR REPLACE SQL SECURITY INVOKER VIEW approval_record AS
 SELECT e.seq AS approval_id,a.tenant AS tenant_id,a.id AS action_id,a.proposal_version,a.payload_hash AS approved_hash,
 e.actor AS approver_id,e.stage AS decision,e.detail,e.created_at AS decided_at FROM ops_event e JOIN ops_action a
 ON a.id=e.object_id AND a.tenant=e.tenant WHERE e.stage IN ('APPROVED','REJECTED');

CREATE OR REPLACE SQL SECURITY INVOKER VIEW execution_ledger AS
 SELECT id AS action_id,tenant AS tenant_id,request_key AS idempotency_key,state,verification,reason,updated_at FROM ops_action;

CREATE OR REPLACE SQL SECURITY INVOKER VIEW resource_lease AS
 SELECT tenant AS tenant_id,resource AS resource_key,id AS action_id,state AS conflict_state,expires_at
 FROM ops_action WHERE state IN ('VERIFYING','UNKNOWN','PARTIAL','QUEUED') OR (decision='PENDING' AND expires_at>UTC_TIMESTAMP());

CREATE OR REPLACE SQL SECURITY INVOKER VIEW sync_watermark AS
 SELECT integration AS integration_id,last_day,last_success_at,next_at FROM ops_sync_cursor;

CREATE OR REPLACE SQL SECURITY INVOKER VIEW dataset_quality AS
 SELECT id AS sync_id,tenant AS tenant_id,state AS status,report AS quality_report,created_at AS checked_at FROM ops_batch;

CREATE OR REPLACE SQL SECURITY INVOKER VIEW effect_tracking AS
 SELECT e.seq AS id,e.tenant AS tenant_id,e.object_id AS action_id,e.detail AS metric_snapshot,e.created_at
 FROM ops_event e WHERE e.stage='EFFECT_REPLAY';
