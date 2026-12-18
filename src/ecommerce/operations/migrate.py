"""Versioned, resumable MySQL installation and atomic backfill of committed V2 imports."""

from hashlib import sha256
from pathlib import Path
import json

from . import metrics, relational


def install(database):
    directory = Path(__file__).with_name("migrations")
    with database.transaction() as c:
        c.execute("SELECT GET_LOCK(CONCAT(LEFT(DATABASE(),40),':ops-schema'),30) acquired")
        if not c.fetchone()["acquired"]:
            raise RuntimeError("经营数据库迁移锁不可用")
        c.execute(
            "CREATE TABLE IF NOT EXISTS ops_schema_version (version VARCHAR(80) PRIMARY KEY,"
            "checksum CHAR(64) NOT NULL,installed_at DATETIME DEFAULT CURRENT_TIMESTAMP) ENGINE=InnoDB"
        )
        for path in sorted(directory.glob("*.sql")):
            sql = path.read_text(encoding="utf8")
            checksum = sha256(sql.encode()).hexdigest()
            c.execute("SELECT checksum FROM ops_schema_version WHERE version=%s", (path.name,))
            old = c.fetchone()
            if old:
                if old["checksum"] != checksum:
                    raise RuntimeError("已执行的经营迁移内容发生变更 " + path.name)
                continue
            for stmt in sql.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            c.execute(
                "INSERT INTO ops_schema_version(version,checksum) VALUES (%s,%s)", (path.name, checksum)
            )
        c.execute(
            "SELECT id,tenant FROM ops_batch WHERE state='COMMITTED' AND NOT EXISTS "
            "(SELECT 1 FROM product_batch_mapping m WHERE m.batch_id=ops_batch.id) "
            "ORDER BY committed_at,id"
        )
        batches = c.fetchall()
    for item in batches:
        with database.transaction() as c:
            c.execute("SELECT tenant FROM ops_workspace WHERE tenant=%s FOR UPDATE", (item["tenant"],))
            c.execute("SELECT 1 FROM product_batch_mapping WHERE batch_id=%s LIMIT 1", (item["id"],))
            if c.fetchone():
                continue
            c.execute("SELECT source_rows FROM ops_batch WHERE id=%s", (item["id"],))
            data = {int(k): v for k, v in json.loads(c.fetchone()["source_rows"]).items()}
            relational.materialize(c, item["tenant"], item["id"], data, metrics.build(data))


if __name__ == "__main__":
    from .service import db
    from ...agent import env_utils

    db().install()
    print("经营数据库迁移完成")
