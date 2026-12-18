"""Strict V2 import. Never evaluate formulas or use Excel's cached values."""

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from openpyxl import load_workbook

TEMPLATE = Path(__file__).parents[3] / "docs/自动化运营设计文件/amazon_automation_data_model.xlsx"
SCHEMA = json.loads(Path(__file__).with_name("workbook.json").read_text(encoding="utf8"))
SHEETS = ["", *SCHEMA]
MAX_BYTES = 6_000_000
OPTIONAL = {
    "parent_asin",
    "sponsored_rank",
    "error_message",
    "eta",
    "platform_item_id",
    "before_bid",
    "desired_bid",
    "read_bid",
    "change_limit",
}
DATES = {"date", "eta", "valid_from", "valid_until", "week_start", "week_end", "captured_at"}
AD = "profile_id campaign_id ad_group_id target_id"
KEYS = [
    "",
    "store_code",
    "sku",
    "sku version",
    "sku date",
    "order_id order_item_id",
    "sku snapshot_date scope_key",
    "po_id po_line_id",
    "profile_id campaign_id",
    "profile_id campaign_id ad_group_id ad_id",
    AD + " date",
    AD + " date search_term",
    "asin week_start search_query",
    "marketplace keyword snapshot_date provider scope_key",
    "asin keyword provider snapshot_date scope_key",
    "own_asin competitor_asin snapshot_date provider scope_key",
    "asin snapshot_date topic sentiment provider",
    "return_id",
    "sku effective_date cost_version",
    "transaction_id line_key",
    "sku date",
    "sku",
    "promotion_id sku",
    "task_id event_seq",
    "sku snapshot_date scope_key",
    "sync_id attempt_no",
    AD + " report_date ad_id sku",
    "sku",
    "sku date",
    AD + " report_date",
    "sku snapshot_date scope_key",
    "sku date",
    "date",
    "store_code seller_sku",
    "product_ref seller_sku",
    "action_id",
    "test_id",
    AD + " report_date revision",
]


def normalize(k, v, kind, sheet):
    if v is None or v == "":
        if k in OPTIONAL:
            return None
        raise ValueError("缺少必填值")
    if kind == "b":
        if type(v) is not bool or (k in ("executable", "advance_watermark") and v):
            raise ValueError("布尔值无效，历史记录不可执行")
    elif kind == "n":
        if type(v) not in (int, float) or not abs(v) <= 10**10:
            raise ValueError("需要有效数值")
        if v < 0 and sheet not in (19, 36):
            raise ValueError("不得为负数")
        if k.endswith(("_qty", "_count", "_days", "_hours")) or k in {
            "units_ordered",
            "sessions",
            "page_views",
            "impressions",
            "clicks",
            "orders_7d",
            "quantity",
            "attributed_purchases",
            "stock",
            "revision",
            "order_items",
        }:
            if v != int(v):
                raise ValueError("需要整数")
        if (k.endswith("_rate") or k in {"allocation_share", "buy_box_pct", "min_profit_margin"}) and v > 1:
            raise ValueError("比例超出范围")
    elif k == "purchase_date":
        v = datetime.fromisoformat(str(v)).isoformat()
    elif k in DATES or k.endswith("_date"):
        if isinstance(v, datetime):
            v = v.date()
        v = date.fromisoformat(str(v)).isoformat()
    elif not isinstance(v, str) or len(v) > 4096 or not v.strip() or v.strip() != v:
        raise ValueError("需要文本且首尾无空格")
    if (
        isinstance(v, str)
        and k in {"sku", "seller_sku", "product_ref", "platform_item_id"}
        and len(v) > 128
    ):
        raise ValueError("标识最长 128 字符")
    if (
        k in {"date", "report_date", "snapshot_date", "valid_from", "valid_until"}
        and not "2000-01-01" <= v < "2100-01-01"
    ):
        raise ValueError("日期超出经营范围")
    return v


def parse(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("文件超过 6 MB")
    with ZipFile(BytesIO(raw)) as z:
        if len(z.namelist()) > 200 or sum(f.file_size for f in z.infolist()) > 32_000_000:
            raise ValueError("工作簿解压后过大")
        for entry in z.namelist():
            if (
                entry.lower().endswith(".bin")
                or "externalLinks/" in entry
                or b"<!DOCTYPE" in z.read(entry).upper()
            ):
                raise ValueError("不允许宏、外部引用或 DTD")
    wb = load_workbook(BytesIO(raw), read_only=True, keep_links=False)
    data, errors = {}, []

    def error(i, row, key, reason):
        if len(errors) < 100:
            errors.append(
                dict(
                    sheet=SHEETS[i],
                    row=row,
                    column=key,
                    code="INVALID_FIELD" if key else "INVALID_SHEET",
                    message=reason,
                )
            )

    for i, (name, schema) in enumerate(SCHEMA.items(), 1):
        data[i] = []
        if name not in wb.sheetnames:
            error(i, 1, "", "缺少工作表")
            continue
        t = wb[name]
        if (t.max_row or 0) > 5001 or (t.max_column or 0) > 80:
            raise ValueError("工作表超出导入范围")
        rows = t.iter_rows()
        header = [str(c.value or "").split("\n")[0].strip() for c in next(rows, ())]
        if sorted(header) != sorted(schema):
            for key in sorted(set(schema) - set(header)):
                error(i, 1, key, "缺少模板列，请恢复该列")
            for index, key in enumerate(header):
                if key not in schema or key in header[:index]:
                    error(i, 1, key or str(index + 1), "未知或重复表头，请核对模板")
            continue
        seen = set()
        for n, cells in enumerate(rows, 2):
            if all(c.value is None for c in cells):
                continue
            item = {"_row": n}
            for k, cell in zip(header, cells):
                if schema[k] == "f":
                    continue
                try:
                    if cell.data_type in ("f", "e"):
                        raise ValueError("输入列不能使用公式或错误值")
                    item[k] = normalize(k, cell.value, schema[k], i)
                except (TypeError, ValueError) as exc:
                    error(i, n, k, str(exc) if k not in DATES and not k.endswith("_date") else "日期无效")
            if any(k not in item for k in KEYS[i].split()):
                continue
            expected = {"mode": "MOCK", "tenant_code": "DEMO-01"}
            if i != 33:
                expected["sample_set"] = (
                    "BASE" if i <= 26 else "SIM90" if i <= 32 else "REPLAY" if i == 37 else "SANDBOX"
                )
            if i != 1:
                expected.update(store_id="S-DE", currency="EUR")
            for k, v in expected.items():
                if item.get(k, v) != v:
                    error(i, n, k, f"V2 样本要求 {v}")
            key = tuple(item[k] for k in KEYS[i].split())
            if key in seen:
                error(i, n, KEYS[i], "重复业务键")
            seen.add(key)
            data[i].append(item)
        if not seen and not errors:
            error(i, 2, "", "样本表为空")
    wb.close()
    if not errors:
        validate(data, error)
    return data, errors


def validate(data, error):
    stores = {r["store_code"]: r for r in data[1]}
    products = {r["sku"]: r for r in data[2]}
    mappings = {(r["store_code"], r["seller_sku"]): r for r in data[33]}
    for r in data[33]:
        shop = stores.get(r["store_code"])
        if shop and any(shop[k] != r[k] for k in ("seller_id", "platform", "marketplace")):
            error(33, r["_row"], "store_code", "卖家或站点不一致")
        if r["sample_set"] not in ("SANDBOX", "BASE") or r["store_code"] not in {
            "S-DE",
            "T-DE",
            "L-CN",
            "S-DE-B",
        }:
            error(33, r["_row"], "store_code", "映射超出模拟店铺范围")
    identities = {}
    codes_by_seller = {(r["platform"], r["marketplace"], r["seller_id"]): r["store_code"] for r in data[1]}
    for r in data[33]:
        identity = (r["platform"], r["marketplace"], r["seller_id"])
        if codes_by_seller.setdefault(identity, r["store_code"]) != r["store_code"]:
            error(33, r["_row"], "store_code", "同一卖家站点绑定了不同店铺编码")
        if identity != identities.setdefault(r["store_code"], identity):
            error(33, r["_row"], "store_code", "店铺不能关联多个卖家身份")
        if r["sample_set"] == "BASE" and (r["seller_sku"] not in products or r["store_code"] != "S-DE"):
            error(33, r["_row"], "seller_sku", "未匹配基础商品")
        if r["platform"] not in ("amazon", "tiktok", "local"):
            error(33, r["_row"], "platform", "未知平台")
    for r in data[1]:
        if r["store_id"] != r["store_code"] or r["store_code"] not in {
            "S-DE",
            "S-ES",
            "S-IT",
            "S-FR",
            "S-UK",
        }:
            error(1, r["_row"], "store_code", "店铺编码不匹配")
    if stores.get("S-DE", {}).get("currency") != "EUR" or stores.get("S-DE", {}).get("marketplace") != "DE":
        error(1, 2, "currency", "缺少德国站欧元店铺")
    costs = {r["sku"]: r for r in data[27]}
    for r in data[2]:
        m = mappings.get(("S-DE", r["sku"]), {})
        if (r["asin"], r["product_ref"], r["fulfillment"]) != (
            m.get("platform_item_id"),
            m.get("product_ref"),
            m.get("fulfillment"),
        ):
            error(2, r["_row"], "sku", "与 33 表商品映射不一致")
    calendar = {r["date"] for r in data[32]}
    for i in range(3, 33):
        for r in data[i]:
            sku = r.get("sku")
            if sku and (
                sku not in products or r.get("asin", products[sku]["asin"]) != products[sku]["asin"]
            ):
                error(i, r["_row"], "sku", "未匹配商品或 ASIN")
            if 28 <= i <= 31:
                day = r.get("date") or r.get("report_date") or r["snapshot_date"]
                if day not in calendar:
                    error(i, r["_row"], "date", "日期不在周期日历内")
                cfg = costs.get(sku)
                if not cfg or not cfg["valid_from"] <= day <= cfg["valid_until"]:
                    error(i, r["_row"], "sku", "缺少有效周期配置")
                elif i == 29 and any(cfg[k] != r[k] for k in (AD + " ad_id").split()):
                    error(i, r["_row"], "target_id", "与周期投放配置不匹配")
            if i in (10, 11, 26, 29):
                scope = "SAME_SKU" if i == 29 else "TOTAL_MOCK"
                if r["report_scope"] != scope or r["attribution_days"] != 7:
                    error(i, r["_row"], "report_scope", "报告范围或归因窗口不一致")
            if i in (6, 30) and r["scope_key"] != "DE-FBA":
                error(i, r["_row"], "scope_key", "V2 样本只接受德国站同一库存池")
            if i == 29 and r["maturity_status"] not in {"MATURE", "PENDING"}:
                error(i, r["_row"], "maturity_status", "归因状态无效")
            if i == 30 and r["opening_qty"] + r["received_qty"] < r["shipped_qty"]:
                error(i, r["_row"], "shipped_qty", "库存不足")
    balances = {}
    for r in sorted(data[30], key=lambda r: r["snapshot_date"]):
        day = date.fromisoformat(r["snapshot_date"])
        prior = balances.get((r["sku"], day - timedelta(days=1)))
        if prior is not None and prior != r["opening_qty"]:
            error(30, r["_row"], "opening_qty", "期初与前一日结存不一致")
        balances[r["sku"], day] = r["opening_qty"] + r["received_qty"] - r["shipped_qty"]
    for r in data[37]:
        cfg = costs.get(r["sku"])
        if (
            not cfg
            or any(cfg[k] != r[k] for k in AD.split())
            or r["revision"] < 1
            or r["observed_date"] < r["report_date"]
            or r["attribution_days"] != 7
            or r["report_scope"] != "SAME_SKU"
        ):
            error(37, r["_row"], "revision", "回放对象、范围或版本不匹配")

    def target(r):
        return tuple(r[k] for k in AD.split()) + (r.get("date") or r["report_date"],)

    targets = {target(r) for r in data[10]}
    shares = {}
    for r in data[26]:
        if target(r) not in targets or not any(
            all(r[k] == a[k] for k in "profile_id campaign_id ad_group_id ad_id sku".split())
            for a in data[9]
        ):
            error(26, r["_row"], "target_id", "缺少对应的投放或广告商品")
        shares[target(r)] = shares.get(target(r), 0) + Decimal(str(r["allocation_share"]))
    if set(shares) != targets or any(v != 1 for v in shares.values()):
        error(26, 2, "allocation_share", "每个目标每日分摊合计必须为 1")
