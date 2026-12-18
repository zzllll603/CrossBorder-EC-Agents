CREATE TABLE IF NOT EXISTS inspection_action (
    action_id CHAR(32) PRIMARY KEY,
    task_id CHAR(32) NOT NULL,
    FOREIGN KEY(action_id) REFERENCES ops_action(id) ON DELETE CASCADE,
    FOREIGN KEY(task_id) REFERENCES ops_task(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE OR REPLACE SQL SECURITY INVOKER VIEW resource_lease AS
SELECT tenant AS tenant_id,resource AS resource_key,id AS action_id,state AS conflict_state,expires_at
FROM ops_action WHERE state IN ('VERIFYING','UNKNOWN','PARTIAL','QUEUED','WAITING_GRAPH')
OR (decision='PENDING' AND expires_at>UTC_TIMESTAMP());
