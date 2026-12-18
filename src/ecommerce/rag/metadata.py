"""MySQL 是产品事实、版本可见性和入库任务的权威来源。"""
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import ssl
from uuid import uuid4

from .config import LEASE_SECONDS, RagConflict, RagError, Settings


class Metadata:
    def __init__(self, settings: Settings):
        self.settings = settings

    @contextmanager
    def transaction(self):
        import pymysql
        from pymysql.cursors import DictCursor

        cfg = self.settings
        tls = ssl.create_default_context(cafile=cfg.mysql_tls_ca) if cfg.mysql_tls_ca else None
        connection = pymysql.connect(
            host=cfg.mysql_host, port=cfg.mysql_port, user=cfg.mysql_user,
            password=cfg.mysql_password, database=cfg.mysql_database, charset="utf8mb4",
            cursorclass=DictCursor, connect_timeout=5, read_timeout=15, write_timeout=15,
            init_command="SET time_zone = '+00:00'",
            ssl=tls,
        )
        try:
            with connection.cursor() as cursor:
                yield cursor
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def install(self):
        with self.transaction() as cursor:
            cursor.execute("SELECT GET_LOCK(CONCAT(DATABASE(), ':rag-schema'), 10) AS acquired")
            if cursor.fetchone()["acquired"] != 1:
                raise RagError("MySQL RAG schema lock unavailable")
            sql = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
            for statement in sql.split(";"):
                if statement.strip():
                    cursor.execute(statement)

    def product(self, tenant, sku):
        with self.transaction() as cursor:
            cursor.execute("SELECT facts FROM rag_products WHERE tenant=%s AND sku=%s", (tenant, sku))
            result = cursor.fetchone()
        return {"source": "catalog", "facts": json.loads(result["facts"])} if result else None

    def save_products(self, tenant, products):
        rows = [(tenant, facts.sku, facts.model_dump_json()) for facts in products]
        with self.transaction() as cursor:
            cursor.executemany(
                "INSERT INTO rag_products(tenant,sku,facts) VALUES(%s,%s,%s) "
                "ON DUPLICATE KEY UPDATE facts=VALUES(facts)", rows,
            )
        return [row[1] for row in rows]

    def market_product(self, tenant, marketplace, facts, source_version):
        """Materialize the current site-specific product facts in the MySQL catalog."""
        market_tenant = f"market:{marketplace}:{sha256(tenant.encode()).hexdigest()}"
        key = (market_tenant, facts.sku)
        query = "SELECT facts FROM rag_products WHERE tenant=%s AND sku=%s"
        payload = json.dumps({"source_version": source_version, "facts": facts.model_dump(mode="json")},
                             ensure_ascii=False)
        with self.transaction() as cursor:
            cursor.execute(query, key)
            previous = cursor.fetchone()
            if previous:
                snapshot = json.loads(previous["facts"])
                if tuple(snapshot["source_version"]) >= source_version:
                    return snapshot["facts"]

            cursor.execute(
                "INSERT INTO rag_products(tenant,sku,facts) VALUES(%s,%s,%s) "
                "ON DUPLICATE KEY UPDATE facts=rag_products.facts", (*key, payload),
            )
            cursor.execute(query + " FOR UPDATE", key)
            snapshot = json.loads(cursor.fetchone()["facts"])
            if tuple(snapshot["source_version"]) >= source_version:
                return snapshot["facts"]
            cursor.execute("UPDATE rag_products SET facts=%s WHERE tenant=%s AND sku=%s", (payload, *key))
        return facts.model_dump(mode="json")

    def enqueue(self, tenant, doc_id, scope, upload, expected=None):
        with self.transaction() as cur:
            if expected is None:
                cur.execute(
                    "INSERT INTO rag_documents(id,tenant,marketplace,locale,sku,doc_type) VALUES(%s,%s,%s,%s,%s,%s) "
                    "ON DUPLICATE KEY UPDATE id=id",
                    (doc_id, tenant, scope["marketplace"], scope["locale"], scope["sku"], scope["doc_type"]),
                )
            cur.execute("SELECT * FROM rag_documents WHERE id=%s AND tenant=%s FOR UPDATE", (doc_id, tenant))
            doc = cur.fetchone()
            if not doc or doc["deleted_at"]:
                raise RagConflict("资料不存在或已归档")
            if "license" in scope and expected is None:
                license = scope["license"]
                cur.execute(
                    "INSERT INTO rag_document_license(doc_id,tenant_id,store_code,source_ref,permission_scope,"
                    "valid_from,expires_at,granted_by) VALUES(%s,%s,%s,%s,%s,%s,%s,%s) "
                    "ON DUPLICATE KEY UPDATE doc_id=doc_id",
                    (doc_id,license["tenant_id"],license["store_code"],license["source_ref"],
                     license["permission_scope"],license["valid_from"],license["expires_at"],license["granted_by"]),
                )
            version = doc["latest_version"]
            cur.execute("SELECT * FROM rag_versions WHERE doc_id=%s AND version=%s", (doc_id, version))
            last = cur.fetchone()
            if last:
                if expected is not None and expected != version:
                    raise RagConflict("版本已变化，请刷新后提交")
                if (last["digest"], last["note"], last["label"], last["name"]) == (
                    upload["digest"], upload["note"], upload["label"], upload["name"],
                ):
                    return {**doc, **last}
                if expected is None:
                    raise RagConflict("相同资料已登记，请通过版本接口更新")
                if last["status"] not in {"COMPLETED", "FAILED"}:
                    raise RagConflict("当前版本正在处理，请等待任务结束")
                version += 1
                cur.execute("UPDATE rag_documents SET latest_version=%s WHERE id=%s", (version, doc_id))
            cur.execute(
                "INSERT INTO rag_versions(doc_id,version,label,name,object_key,digest,note,status) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s,'UPLOADED')",
                (doc_id, version, upload["label"], upload["name"], upload["object_key"],
                 upload["digest"], upload["note"]),
            )
            return {**doc, **upload, "version": version, "status": "UPLOADED", "chunk_count": 0}

    def documents(self, tenant, archived, limit, offset):
        with self.transaction() as cur:
            deleted = "IS NOT NULL" if archived else "IS NULL"
            cur.execute(
                "SELECT d.*,v.version,v.label,v.name,v.status,v.error_code,v.chunk_count,v.uploaded_at,v.indexed_at "
                "FROM rag_documents d JOIN rag_versions v ON d.id=v.doc_id AND d.latest_version=v.version "
                f"WHERE d.tenant=%s AND d.deleted_at {deleted} ORDER BY d.created_at DESC,d.id LIMIT %s OFFSET %s",
                (tenant, limit, offset),
            )
            return list(cur.fetchall())

    def versions(self, tenant, doc_id, version=None):
        sql = ("SELECT d.*,v.* FROM rag_documents d JOIN rag_versions v ON d.id=v.doc_id "
               "WHERE d.tenant=%s AND d.id=%s")
        args = (tenant, doc_id)
        if version is not None:
            sql += " AND v.version=%s"
            args += (version,)
        with self.transaction() as cur:
            cur.execute(sql + " ORDER BY v.version DESC", args)
            return list(cur.fetchall())

    def _queue_gc(self, cur, index_id, locale, delay=300):
        if index_id:
            cur.execute(
                "INSERT IGNORE INTO rag_index_gc VALUES(%s,%s,DATE_ADD(UTC_TIMESTAMP(6),INTERVAL %s SECOND))",
                (index_id, locale, delay),
            )

    def archive(self, tenant, doc_id, version):
        with self.transaction() as cur:
            cur.execute("SELECT * FROM rag_documents WHERE tenant=%s AND id=%s FOR UPDATE", (tenant, doc_id))
            doc = cur.fetchone()
            if not doc or doc["deleted_at"]:
                return False
            if doc["latest_version"] != version:
                raise RagConflict("版本已变化，请刷新后提交")
            cur.execute("UPDATE rag_documents SET deleted_at=UTC_TIMESTAMP(6),active_index=NULL WHERE id=%s",
                        (doc_id,))
            cur.execute("SELECT index_id FROM rag_versions WHERE doc_id=%s AND index_id IS NOT NULL", (doc_id,))
            for row in cur.fetchall():
                self._queue_gc(cur, row["index_id"], doc["locale"])
            cur.execute("UPDATE rag_versions SET status='ARCHIVED',lease_until=NULL WHERE doc_id=%s", (doc_id,))
            return True

    def retry(self, tenant, doc_id):
        with self.transaction() as cur:
            cur.execute(
                "UPDATE rag_versions v JOIN rag_documents d ON d.id=v.doc_id AND d.latest_version=v.version "
                "SET v.status='UPLOADED',v.attempts=0,v.error_code=NULL "
                "WHERE d.tenant=%s AND d.id=%s AND d.deleted_at IS NULL AND v.status='FAILED'", (tenant, doc_id),
            )
            return bool(cur.rowcount)

    def claim(self):
        with self.transaction() as cur:
            cur.execute(
                "SELECT d.*,v.* FROM rag_versions v JOIN rag_documents d ON d.id=v.doc_id "
                "AND d.latest_version=v.version LEFT JOIN rag_document_license l ON l.doc_id=d.id "
                "WHERE d.deleted_at IS NULL AND (l.doc_id IS NULL OR "
                "(UTC_DATE()>=l.valid_from AND UTC_DATE()<l.expires_at)) AND "
                "(v.status='UPLOADED' OR (v.lease_until<UTC_TIMESTAMP(6) AND "
                "v.status IN ('PROCESSING','CHUNKING','EMBEDDING','INDEXING'))) "
                "ORDER BY v.uploaded_at LIMIT 1 FOR UPDATE SKIP LOCKED"
            )
            task = cur.fetchone()
            if not task:
                return None
            self._queue_gc(cur, task["index_id"], task["locale"])
            if task["attempts"] >= 3:
                cur.execute(
                    "UPDATE rag_versions SET status='FAILED',error_code='LEASE_EXHAUSTED',lease_until=NULL "
                    "WHERE doc_id=%s AND version=%s", (task["doc_id"], task["version"]),
                )
                return None
            index_id = uuid4().hex
            cur.execute(
                "UPDATE rag_versions SET status='PROCESSING',index_id=%s,attempts=attempts+1,"
                "lease_until=DATE_ADD(UTC_TIMESTAMP(6),INTERVAL %s SECOND),error_code=NULL "
                "WHERE doc_id=%s AND version=%s", (index_id, LEASE_SECONDS, task["doc_id"], task["version"]),
            )
            return {**task, "index_id": index_id}

    def stage(self, task, status):
        with self.transaction() as cur:
            cur.execute(
                "UPDATE rag_versions SET status=%s,lease_until=DATE_ADD(UTC_TIMESTAMP(6),INTERVAL %s SECOND) "
                "WHERE doc_id=%s AND version=%s AND index_id=%s AND lease_until>UTC_TIMESTAMP(6) "
                "AND NOT EXISTS (SELECT 1 FROM rag_document_license l WHERE l.doc_id=rag_versions.doc_id "
                "AND (UTC_DATE()<l.valid_from OR UTC_DATE()>=l.expires_at))",
                (status, LEASE_SECONDS, task["doc_id"], task["version"], task["index_id"]),
            )
            if not cur.rowcount:
                raise RagConflict("入库任务已失去租约")

    def publish(self, task, chunks):
        doc_id, version, index_id = (task[key] for key in ("doc_id", "version", "index_id"))
        with self.transaction() as cur:
            cur.execute("SELECT * FROM rag_documents WHERE id=%s FOR UPDATE", (doc_id,))
            doc = cur.fetchone()
            if doc["deleted_at"] or version != doc["latest_version"]:
                raise RagConflict("资料范围或版本已变更")
            cur.execute(
                "UPDATE rag_versions SET status='COMPLETED',chunk_count=%s,indexed_at=UTC_TIMESTAMP(6),lease_until=NULL "
                "WHERE doc_id=%s AND version=%s AND index_id=%s AND lease_until>UTC_TIMESTAMP(6)",
                (len(chunks), doc_id, version, index_id),
            )
            if not cur.rowcount:
                raise RagConflict("入库任务已失去租约")
            cur.execute("SELECT COUNT(*) AS total FROM rag_chunks WHERE index_id=%s AND status='INDEXED'", (index_id,))
            if cur.fetchone()["total"] != len(chunks):
                raise RagError("CHUNK_INDEX_COUNT_MISMATCH")
            cur.execute("UPDATE rag_documents SET active_index=%s WHERE id=%s", (index_id, doc_id))
            self._queue_gc(cur, doc["active_index"], task["locale"])

    def record_batch(self, task, rows, status):
        index_id = task["index_id"]
        with self.transaction() as cur:
            cur.execute(
                "SELECT index_id FROM rag_versions WHERE doc_id=%s AND version=%s AND index_id=%s "
                "AND lease_until>UTC_TIMESTAMP(6) FOR UPDATE", (task["doc_id"], task["version"], index_id),
            )
            if not cur.fetchone():
                raise RagConflict("入库任务已失去租约")
            cur.executemany(
                "INSERT INTO rag_chunks VALUES(%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE status=VALUES(status)",
                [(index_id, row["chunk_index"], task["doc_id"], task["version"], row["location"], status)
                 for row in rows],
            )

    def fail(self, task, error):
        with self.transaction() as cur:
            cur.execute(
                "UPDATE rag_versions SET status='FAILED',lease_until=NULL,error_code=%s "
                "WHERE doc_id=%s AND version=%s AND index_id=%s AND lease_until>UTC_TIMESTAMP(6)",
                (error[:80], task["doc_id"], task["version"], task["index_id"]),
            )
            # 只清理未发布的 generation，避免连接中断导致未知事务结果时误删已发布的索引。
            cur.execute("SELECT id FROM rag_documents WHERE active_index=%s", (task["index_id"],))
            if not cur.fetchone():
                cur.execute("UPDATE rag_chunks SET status='FAILED' WHERE index_id=%s AND status='EMBEDDED'",
                            (task["index_id"],))
                self._queue_gc(cur, task["index_id"], task["locale"])

    def active_indexes(self, tenant, marketplace, locale, sku, types):
        if not types:
            return []
        placeholders = ",".join(["%s"] * len(types))
        with self.transaction() as cur:
            cur.execute(
                "SELECT active_index FROM rag_documents d LEFT JOIN rag_document_license l ON l.doc_id=d.id "
                "WHERE tenant=%s AND marketplace=%s AND locale=%s AND (l.doc_id IS NULL OR "
                "(UTC_DATE()>=l.valid_from AND UTC_DATE()<l.expires_at)) "
                "AND deleted_at IS NULL AND active_index IS NOT NULL AND (sku IS NULL OR sku=%s) "
                f"AND doc_type IN ({placeholders})", (tenant, marketplace, locale, sku, *types),
            )
            return [row["active_index"] for row in cur.fetchall()]

    def pending_gc(self):
        with self.transaction() as cur:
            cur.execute("SELECT index_id, locale FROM rag_index_gc WHERE available_at<UTC_TIMESTAMP(6) LIMIT 20")
            return cur.fetchall()

    def clear_gc(self, index_id):
        with self.transaction() as cur:
            cur.execute("DELETE FROM rag_chunks WHERE index_id=%s",(index_id,))
            cur.execute("DELETE FROM rag_index_gc WHERE index_id=%s", (index_id,))

    def licensed_cleanup(self):
        with self.transaction() as c:
            c.execute("SELECT l.doc_id,d.tenant,d.latest_version,d.deleted_at FROM rag_document_license l "
                      "JOIN rag_documents d ON d.id=l.doc_id WHERE l.purged_at IS NULL "
                      "AND (l.expires_at<=UTC_DATE() OR d.deleted_at IS NOT NULL) ORDER BY l.expires_at LIMIT 20")
            return c.fetchall()

    def finish_purge(self, doc_id):
        with self.transaction() as c:
            c.execute("SELECT id FROM rag_documents WHERE id=%s AND deleted_at IS NOT NULL FOR UPDATE",(doc_id,))
            if not c.fetchone():
                return
            c.execute("UPDATE rag_versions SET note='',name='[purged]' WHERE doc_id=%s",(doc_id,))
            c.execute("UPDATE rag_document_license SET purged_at=UTC_TIMESTAMP(6) WHERE doc_id=%s "
                      "AND NOT EXISTS (SELECT 1 FROM rag_chunks WHERE doc_id=%s) AND NOT EXISTS "
                      "(SELECT 1 FROM rag_versions v JOIN rag_index_gc g ON g.index_id=v.index_id "
                      "WHERE v.doc_id=%s)",(doc_id,doc_id,doc_id))
