"""Immutable inspection thresholds, scoped to the source workbook and effective business day."""

BASE_SCOPE = """
 FROM operation_rule r JOIN store_marketplace s ON s.id=r.store_id
 WHERE r.tenant_id=%s AND r.batch_id=%s AND s.store_code=%s AND r.sample_set='BASE'
"""


def revision_marker(c, tenant, batch, store):
    c.execute(
        "SELECT COALESCE(MAX(v.id),0) AS marker FROM inspection_rule_revision v "
        "WHERE v.base_rule_id IN (SELECT r.id " + BASE_SCOPE + ")",
        (tenant, batch, store),
    )
    return c.fetchone()["marker"]


def effective(c, tenant, batch, store, day):
    c.execute(
        "SELECT r.id,r.sku,r.rule_version,r.max_acos,r.min_profit_margin,r.min_stock_days,r.min_clicks "
        + BASE_SCOPE,
        (tenant, batch, store),
    )
    rows = {r["sku"]: dict(r, revision=0) for r in c.fetchall()}
    c.execute(
        "SELECT r.sku,v.revision,v.max_acos,v.min_profit_margin,v.min_stock_days,v.min_clicks "
        "FROM inspection_rule_revision v JOIN operation_rule r ON v.base_rule_id=r.id "
        "JOIN store_marketplace s ON s.id=r.store_id WHERE r.tenant_id=%s AND r.batch_id=%s "
        "AND s.store_code=%s AND %s BETWEEN v.valid_from AND v.valid_until ORDER BY v.revision",
        (tenant, batch, store, day),
    )
    for r in c.fetchall():
        rows[r["sku"]].update(r)
    return rows
