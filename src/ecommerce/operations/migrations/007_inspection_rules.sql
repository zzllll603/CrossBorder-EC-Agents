CREATE TABLE IF NOT EXISTS inspection_rule_revision (
  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  base_rule_id BIGINT UNSIGNED NOT NULL,
  revision INT UNSIGNED NOT NULL,
  actor VARCHAR(128) NOT NULL,
  valid_from DATE NOT NULL,
  valid_until DATE NOT NULL,
  max_acos DECIMAL(12,6) NOT NULL,
  min_profit_margin DECIMAL(12,6) NOT NULL,
  min_stock_days INT UNSIGNED NOT NULL,
  min_clicks INT UNSIGNED NOT NULL,
  created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
  UNIQUE KEY uq_rule_revision (base_rule_id,revision),
  FOREIGN KEY (base_rule_id) REFERENCES operation_rule(id) ON DELETE CASCADE,
  CHECK(valid_until >= valid_from)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
