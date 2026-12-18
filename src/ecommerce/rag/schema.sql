CREATE TABLE IF NOT EXISTS rag_products (
    tenant VARCHAR(128) NOT NULL,
    sku VARCHAR(64) NOT NULL,
    facts JSON NOT NULL,
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (tenant, sku)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS rag_documents (
    id CHAR(64) NOT NULL PRIMARY KEY,
    tenant VARCHAR(128) NOT NULL,
    marketplace VARCHAR(2) NOT NULL,
    locale VARCHAR(10) NOT NULL,
    sku VARCHAR(64),
    doc_type VARCHAR(32) NOT NULL,
    latest_version INT UNSIGNED NOT NULL DEFAULT 1,
    active_index CHAR(32),
    deleted_at DATETIME(6),
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    INDEX rag_document_scope (tenant, marketplace, locale, deleted_at, sku, doc_type)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS rag_versions (
    doc_id CHAR(64) NOT NULL,
    version INT UNSIGNED NOT NULL,
    label VARCHAR(80),
    name VARCHAR(200) NOT NULL,
    object_key VARCHAR(240) NOT NULL,
    digest CHAR(64) NOT NULL,
    note MEDIUMTEXT NOT NULL,
    status ENUM('UPLOADED','PROCESSING','CHUNKING','EMBEDDING','INDEXING','COMPLETED','FAILED','ARCHIVED') NOT NULL,
    index_id CHAR(32),
    attempts INT UNSIGNED NOT NULL DEFAULT 0,
    lease_until DATETIME(6),
    chunk_count INT UNSIGNED NOT NULL DEFAULT 0,
    error_code VARCHAR(80),
    uploaded_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    indexed_at DATETIME(6),
    PRIMARY KEY (doc_id, version),
    CONSTRAINT rag_versions_document FOREIGN KEY (doc_id) REFERENCES rag_documents(id),
    INDEX rag_ingestion_queue (status, lease_until, uploaded_at)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS rag_chunks (
    index_id CHAR(32) NOT NULL,
    chunk_index INT UNSIGNED NOT NULL,
    doc_id CHAR(64) NOT NULL,
    version INT UNSIGNED NOT NULL,
    location VARCHAR(300) NOT NULL,
    status ENUM('EMBEDDED','INDEXED','FAILED') NOT NULL,
    PRIMARY KEY (index_id, chunk_index)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS rag_index_gc (
    index_id CHAR(32) NOT NULL PRIMARY KEY,
    locale VARCHAR(10) NOT NULL,
    available_at DATETIME(6) NOT NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS rag_document_license (
    doc_id CHAR(64) NOT NULL PRIMARY KEY,
    tenant_id CHAR(64) NOT NULL,
    store_code VARCHAR(64) NOT NULL,
    source_ref VARCHAR(400) NOT NULL,
    permission_scope VARCHAR(64) NOT NULL,
    valid_from DATE NOT NULL,
    expires_at DATE NOT NULL,
    granted_by VARCHAR(128) NOT NULL,
    purged_at DATETIME(6),
    FOREIGN KEY(doc_id) REFERENCES rag_documents(id),
    INDEX (expires_at,purged_at),
    CHECK (valid_from < expires_at)
) ENGINE=InnoDB;

CREATE OR REPLACE SQL SECURITY INVOKER VIEW knowledge_document AS
SELECT d.id AS doc_id,d.tenant AS namespace,l.tenant_id,l.store_code,v.version,
       l.source_ref AS source_uri,v.digest AS checksum,l.permission_scope,l.valid_from,l.expires_at,
       v.status AS index_state,d.deleted_at,l.purged_at
FROM rag_documents d JOIN rag_versions v ON v.doc_id=d.id
LEFT JOIN rag_document_license l ON l.doc_id=d.id;
