CREATE TABLE IF NOT EXISTS product_test_reports (
    id VARCHAR(32) NOT NULL,
    source_id VARCHAR(64) NOT NULL,
    source_name VARCHAR(200) NOT NULL,
    product VARCHAR(3) NOT NULL,
    version_id VARCHAR(100) NOT NULL,
    run_id VARCHAR(128) NOT NULL,
    content_hash VARCHAR(64) NOT NULL,
    status VARCHAR(16) NOT NULL,
    started_at DATETIME NOT NULL,
    received_at DATETIME NOT NULL,
    payload JSON NOT NULL,
    summary JSON NOT NULL,
    artifacts JSON NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_product_test_report_run UNIQUE (source_id, product, run_id),
    INDEX ix_product_test_report_version (product, version_id, started_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
