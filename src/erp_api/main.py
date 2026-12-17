"""本地 ERP（企业资源计划）HTTP 服务。

它处在以下调用链最末端：

    浏览器 -> Agent API (:8000) -> MCP Server (:9000) -> 本服务 (:8181) -> MySQL

``src/motorparts_db.sql`` 提供 MySQL 的表和演示数据；本文件把这些表包装成 HTTP
接口。接口路径、查询参数和 JSON 字段名故意使用 MCP 工具已使用的 camelCase
命名，例如 ``supplierId``，而 MySQL 字段仍保持 snake_case，例如 ``supplier_id``。

FastAPI 的三个最重要概念：

* ``app = FastAPI(...)`` 创建 Web 应用对象；Uvicorn 会运行它。
* ``@app.get(...)`` / ``@app.post(...)`` 是“路由装饰器”：把 URL 与下面的 Python
  函数关联起来。GET 通常查询数据，POST 创建数据，PUT 更新完整资源，PATCH 更新
  一个字段。
* 函数参数会自动从 HTTP 请求取得：``/{id}`` 中的 ``id`` 来自路径，普通参数如
  ``current`` 来自 ``?current=1``，类型为 ``BaseModel`` 的 ``body`` 来自 JSON 请求体。

这是本地演示集成服务，不包含登录、权限、审计或生产级迁移机制；不要直接暴露到
公网。
"""
from __future__ import annotations

import os
from datetime import date, datetime
from decimal import Decimal
from math import ceil
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .db import connection

# ``app`` 会被 Uvicorn 导入。访问 http://127.0.0.1:8181/docs 可看到 FastAPI
# 根据下方路由和 Pydantic 模型自动生成的交互式 API 文档。
app = FastAPI(title="Motorparts ERP API", version="1.0.0")


def ok(data: Any = None, message: str = "success") -> dict[str, Any]:
    """将成功结果包装成统一 JSON 格式。

    MCP 只要求 ERP 返回 JSON；统一的 ``code/message/data`` 外壳让 Agent 更容易
    判断请求是否成功。FastAPI 会自动把本函数返回的字典序列化为 JSON。
    """
    return {"code": 200, "message": message, "data": data}


def fail(status: int, message: str) -> None:
    """中止当前请求，并让 FastAPI 返回指定 HTTP 错误码。

    例如 ``fail(404, "记录不存在")`` 会直接结束当前函数，调用处不需要再写
    ``return``。
    """
    raise HTTPException(status_code=status, detail={"code": status, "message": message})


def one(cursor: Any, sql: str, args: tuple[Any, ...] = ()) -> dict[str, Any]:
    """执行预期只返回一行的查询；没有记录时统一返回 404。

    SQL 中的 ``%s`` 是 PyMySQL 参数占位符；真实值通过 ``args`` 单独传入，避免把
    用户输入直接拼进 SQL，从而避免 SQL 注入。
    """
    cursor.execute(sql, args)
    row = cursor.fetchone()
    if row is None:
        fail(404, "记录不存在")
    return row


def page_query(cursor: Any, select_sql: str, count_sql: str, args: list[Any], current: int, size: int) -> dict[str, Any]:
    """执行通用分页查询。

    一次分页查询两次：第一次取得总数，第二次用 MySQL 的 ``LIMIT/OFFSET`` 取得当前
    页。``size`` 被限制到 1--100，避免一次请求读取过多数据。
    """
    current, size = max(current, 1), min(max(size, 1), 100)
    cursor.execute(count_sql, args)
    total = int(cursor.fetchone()["total"])
    cursor.execute(f"{select_sql} LIMIT %s OFFSET %s", [*args, size, (current - 1) * size])
    return {"records": cursor.fetchall(), "total": total, "current": current, "size": size, "pages": ceil(total / size) if total else 0}


class SupplierPayload(BaseModel):
    """创建供应商时 POST JSON 的结构。

    ``BaseModel`` 是 Pydantic 的数据校验模型。FastAPI 在进入路由函数前会自动把
    JSON 转成这个对象；缺少必填字段或类型不正确时自动返回 HTTP 422。
    """
    supplierCode: str
    name: str
    contactPerson: str | None = None
    phone: str | None = None
    email: str | None = None
    address: str | None = None
    creditRating: str | None = "B"
    status: int = 1


class PartPayload(BaseModel):
    """创建零部件的 JSON 结构；``Field(ge=0)`` 表示数值不得小于零。"""
    partCode: str
    name: str
    purchasePrice: Decimal = Field(ge=0)
    model: str | None = None
    specification: str | None = None
    unit: str | None = "个"
    suggestedRetailPrice: Decimal | None = Field(default=None, ge=0)
    stockWarningValue: int | None = Field(default=10, ge=0)
    supplierId: int | None = None
    category: str | None = None
    description: str | None = None


class OrderDetailPayload(BaseModel):
    """采购订单中一条明细：一个零件、数量、单价和可选备注。"""
    partId: int
    quantity: int = Field(ge=1)
    unitPrice: Decimal = Field(ge=0)
    remark: str | None = None


class OrderPayload(BaseModel):
    """创建或整体更新采购订单的 JSON 结构。

    客户端可提交 ``totalAmount``，但服务端不会信任它，而是根据每条明细的
    ``quantity * unitPrice`` 重新计算总金额，防止金额与明细不一致。
    """
    orderNumber: str
    totalAmount: Decimal | None = Field(default=None, ge=0)
    status: int = 0
    remark: str | None = None
    expectedDeliveryDate: date | None = None
    actualDeliveryDate: date | None = None
    orderDetail: list[OrderDetailPayload] = Field(min_length=1)


@app.get("/health")
def health() -> dict[str, str]:
    """健康检查：确认 HTTP 服务与 MySQL 均可连接。"""
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 AS ok")
            cur.fetchone()
    return {"status": "ok"}


# ===== 供应商接口 ===========================================================
# 每个 ``with connection()`` 块代表一个数据库事务。正常离开时 db.py 自动 commit；
# 路由抛出异常时自动 rollback，避免只写入一半的数据。
@app.get("/api/suppliers/search")
def supplier_search(name: str = "") -> dict[str, Any]:
    """按名称模糊搜索供应商，例如 ``?name=博世``。"""
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM supplier WHERE deleted=0 AND name LIKE %s ORDER BY id", (f"%{name}%",))
            return ok(cur.fetchall())


@app.get("/api/suppliers/page")
def supplier_page(current: int = 1, size: int = 10, name: str | None = None, status: int | None = None, creditRating: str | None = None) -> dict[str, Any]:
    """分页列出供应商，并按可选条件过滤。

    ``clauses`` 保存 WHERE 条件片段，``args`` 保存同顺序的参数；最后再组合 SQL，
    这样不必为每种过滤条件组合写一个独立接口。
    """
    clauses, args = ["deleted=0"], []
    if name: clauses.append("name LIKE %s"); args.append(f"%{name}%")
    if status is not None: clauses.append("status=%s"); args.append(status)
    if creditRating: clauses.append("credit_rating=%s"); args.append(creditRating)
    where = " WHERE " + " AND ".join(clauses)
    with connection() as conn:
        with conn.cursor() as cur:
            data = page_query(cur, "SELECT * FROM supplier" + where + " ORDER BY id", "SELECT COUNT(*) AS total FROM supplier" + where, args, current, size)
            return ok(data)


@app.get("/api/suppliers/get/{id}")
def supplier_get(id: int) -> dict[str, Any]:
    """通过 URL 路径中的供应商 ID 读取一条供应商记录。"""
    with connection() as conn:
        with conn.cursor() as cur:
            return ok(one(cur, "SELECT * FROM supplier WHERE id=%s AND deleted=0", (id,)))


@app.post("/api/suppliers/create")
def supplier_create(body: SupplierPayload) -> dict[str, Any]:
    """从 JSON 请求体创建供应商，并返回刚插入的完整记录。"""
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO supplier (supplier_code,name,contact_person,phone,email,address,credit_rating,status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", (body.supplierCode, body.name, body.contactPerson, body.phone, body.email, body.address, body.creditRating, body.status))
            return ok(one(cur, "SELECT * FROM supplier WHERE id=%s", (cur.lastrowid,)), "供应商已创建")


@app.patch("/api/suppliers/update-status/{id}")
def supplier_update_status(id: int, status: int) -> dict[str, Any]:
    """只更新供应商的合作状态；``status`` 来自查询参数。"""
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE supplier SET status=%s WHERE id=%s AND deleted=0", (status, id))
            if not cur.rowcount: fail(404, "供应商不存在")
            return ok(one(cur, "SELECT * FROM supplier WHERE id=%s", (id,)), "供应商状态已更新")


# ===== 零部件接口 ===========================================================
# 公共 SELECT 额外 LEFT JOIN supplier：即使零件还未绑定供应商，也仍会返回该零件；
# 已绑定时以 ``supplierName`` 一并返回供应商名称。
PART_SELECT = "SELECT p.*, s.name AS supplierName FROM part p LEFT JOIN supplier s ON s.id=p.supplier_id AND s.deleted=0"

@app.get("/api/parts/get/{id}")
def part_get(id: int) -> dict[str, Any]:
    """获取一个零部件，以及它关联的供应商名称（若存在）。"""
    with connection() as conn:
        with conn.cursor() as cur:
            return ok(one(cur, PART_SELECT + " WHERE p.id=%s AND p.deleted=0", (id,)))


@app.get("/api/parts/search")
def part_search(name: str = "") -> dict[str, Any]:
    """按零部件名称进行模糊搜索。"""
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute(PART_SELECT + " WHERE p.deleted=0 AND p.name LIKE %s ORDER BY p.id", (f"%{name}%",))
            return ok(cur.fetchall())


@app.get("/api/parts/supplier/{supplier_id}")
def parts_by_supplier(supplier_id: int) -> dict[str, Any]:
    """列出指定供应商提供的全部未软删除零部件。"""
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute(PART_SELECT + " WHERE p.deleted=0 AND p.supplier_id=%s ORDER BY p.id", (supplier_id,))
            return ok(cur.fetchall())


@app.get("/api/parts/page")
def part_page(current: int = 1, size: int = 10, name: str | None = None, category: str | None = None, supplierId: int | None = None) -> dict[str, Any]:
    """分页列出零部件，可按名称、分类和供应商过滤。"""
    clauses, args = ["p.deleted=0"], []
    if name: clauses.append("p.name LIKE %s"); args.append(f"%{name}%")
    if category: clauses.append("p.category=%s"); args.append(category)
    if supplierId is not None: clauses.append("p.supplier_id=%s"); args.append(supplierId)
    where = " WHERE " + " AND ".join(clauses)
    with connection() as conn:
        with conn.cursor() as cur:
            data = page_query(cur, PART_SELECT + where + " ORDER BY p.id", "SELECT COUNT(*) AS total FROM part p" + where, args, current, size)
            return ok(data)


@app.post("/api/parts/create")
def part_create(body: PartPayload) -> dict[str, Any]:
    """创建零部件；指定供应商时先验证供应商存在。

    原始 SQL 没有外键约束，因此服务层主动校验，避免 ``supplier_id`` 指向不存在的
    供应商。
    """
    with connection() as conn:
        with conn.cursor() as cur:
            if body.supplierId is not None:
                one(cur, "SELECT id FROM supplier WHERE id=%s AND deleted=0", (body.supplierId,))
            cur.execute("INSERT INTO part (part_code,name,model,specification,unit,purchase_price,suggested_retail_price,stock_warning_value,supplier_id,category,description) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", (body.partCode, body.name, body.model, body.specification, body.unit, body.purchasePrice, body.suggestedRetailPrice, body.stockWarningValue, body.supplierId, body.category, body.description))
            return ok(one(cur, PART_SELECT + " WHERE p.id=%s", (cur.lastrowid,)), "零部件已创建")


# ===== 库存接口 =============================================================
# 公共查询将 inventory 与 part JOIN，调用方可同时拿到库存数和零件名称/采购价。
INVENTORY_SELECT = "SELECT i.*, p.part_code AS partCode, p.name AS partName, p.category, p.purchase_price AS purchasePrice FROM inventory i JOIN part p ON p.id=i.part_id AND p.deleted=0"

@app.get("/api/inventory/warning")
def inventory_warning() -> dict[str, Any]:
    """返回当前数量小于安全库存量的记录，即库存预警。"""
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute(INVENTORY_SELECT + " WHERE i.deleted=0 AND i.current_quantity < i.safety_stock ORDER BY i.current_quantity")
            return ok(cur.fetchall())


@app.get("/api/inventory/page")
def inventory_page(current: int = 1, size: int = 10, partName: str | None = None, warehouseLocation: str | None = None) -> dict[str, Any]:
    """分页查询库存，可按零件名或仓库位置过滤。"""
    clauses, args = ["i.deleted=0"], []
    if partName: clauses.append("p.name LIKE %s"); args.append(f"%{partName}%")
    if warehouseLocation: clauses.append("i.warehouse_location=%s"); args.append(warehouseLocation)
    where = " WHERE " + " AND ".join(clauses)
    with connection() as conn:
        with conn.cursor() as cur:
            data = page_query(cur, INVENTORY_SELECT + where + " ORDER BY i.id", "SELECT COUNT(*) AS total FROM inventory i JOIN part p ON p.id=i.part_id AND p.deleted=0" + where, args, current, size)
            return ok(data)


@app.get("/api/inventory/check")
def inventory_check() -> dict[str, Any]:
    """计算库存总览：SKU 数、预警数量和按采购价计算的库存总价值。"""
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS totalSku, SUM(current_quantity < safety_stock) AS warningCount, COALESCE(SUM(i.current_quantity*p.purchase_price),0) AS totalInventoryValue FROM inventory i JOIN part p ON p.id=i.part_id WHERE i.deleted=0 AND p.deleted=0")
            return ok(cur.fetchone())


def move_inventory(part_id: int, quantity: int, inbound: bool, warehouse_location: str | None = None) -> dict[str, Any]:
    """入库和出库共用的事务函数。

    ``FOR UPDATE`` 会在事务结束前锁住当前库存行。两个请求同时修改同一零件时，
    后一个请求必须等待，避免它们都从旧库存计算而导致数量错误。出库还会校验库存
    是否充足；没有库存记录的零件只允许通过入库来创建首条库存记录。
    """
    if quantity <= 0: fail(422, "quantity 必须大于 0")
    with connection() as conn:
        with conn.cursor() as cur:
            one(cur, "SELECT id FROM part WHERE id=%s AND deleted=0", (part_id,))
            cur.execute("SELECT * FROM inventory WHERE part_id=%s AND deleted=0 FOR UPDATE", (part_id,))
            row = cur.fetchone()
            if row is None:
                if not inbound: fail(404, "该零部件没有库存记录")
                cur.execute("INSERT INTO inventory (part_id,current_quantity,safety_stock,warehouse_location,last_inbound_time) VALUES (%s,%s,10,%s,NOW())", (part_id, quantity, warehouse_location or "A区-1号库"))
                inventory_id = cur.lastrowid
            else:
                if not inbound and row["current_quantity"] < quantity: fail(409, "库存不足")
                field = "last_inbound_time" if inbound else "last_outbound_time"
                delta = quantity if inbound else -quantity
                location_sql = ", warehouse_location=%s" if warehouse_location and inbound else ""
                args: list[Any] = [delta]
                if warehouse_location and inbound: args.append(warehouse_location)
                args.append(row["id"])
                cur.execute(f"UPDATE inventory SET current_quantity=current_quantity+%s, {field}=NOW(){location_sql} WHERE id=%s", args)
                inventory_id = row["id"]
            return ok(one(cur, INVENTORY_SELECT + " WHERE i.id=%s", (inventory_id,)), "入库成功" if inbound else "出库成功")


@app.post("/api/inventory/inbound")
def inventory_inbound(partId: int, quantity: int, warehouseLocation: str | None = None) -> dict[str, Any]:
    """入库入口；FastAPI 将 query 参数传给公共 ``move_inventory`` 函数。"""
    return move_inventory(partId, quantity, True, warehouseLocation)


@app.post("/api/inventory/outbound")
def inventory_outbound(partId: int, quantity: int) -> dict[str, Any]:
    """出库入口；出库不允许创建新库存记录，也不允许库存变成负数。"""
    return move_inventory(partId, quantity, False)


@app.get("/api/inventory/get/{id}")
def inventory_get(id: int) -> dict[str, Any]:
    """按库存记录 ID 获取一条库存及其零部件信息。"""
    with connection() as conn:
        with conn.cursor() as cur:
            return ok(one(cur, INVENTORY_SELECT + " WHERE i.id=%s AND i.deleted=0", (id,)))


# ===== 采购订单接口 =========================================================
ORDER_SELECT = "SELECT po.* FROM purchase_order po"

def order_with_details(cur: Any, order_id: int) -> dict[str, Any]:
    """读取订单主表，再读取明细表，组合为 MCP 需要的 ``orderDetail`` 数组。"""
    order = one(cur, ORDER_SELECT + " WHERE po.id=%s AND po.deleted=0", (order_id,))
    cur.execute("SELECT od.*, p.part_code AS partCode, p.name AS partName FROM order_detail od JOIN part p ON p.id=od.part_id WHERE od.order_id=%s AND od.deleted=0 ORDER BY od.id", (order_id,))
    order["orderDetail"] = cur.fetchall()
    return order


def validate_details(cur: Any, details: list[OrderDetailPayload]) -> Decimal:
    """验证每个明细的零件存在，并计算可信的订单总金额。"""
    total = Decimal("0")
    for detail in details:
        one(cur, "SELECT id FROM part WHERE id=%s AND deleted=0", (detail.partId,))
        total += detail.quantity * detail.unitPrice
    return total


def replace_details(cur: Any, order_id: int, details: list[OrderDetailPayload]) -> None:
    """用软删除旧明细、插入新明细的方式整体替换订单明细。

    普通查询总是使用 ``od.deleted=0``，所以旧明细不会再次返回；这也为后续审计或
    恢复保留了数据基础。
    """
    cur.execute("UPDATE order_detail SET deleted=1 WHERE order_id=%s", (order_id,))
    for detail in details:
        cur.execute("INSERT INTO order_detail (order_id,part_id,quantity,unit_price,remark) VALUES (%s,%s,%s,%s,%s)", (order_id, detail.partId, detail.quantity, detail.unitPrice, detail.remark))


@app.post("/api/orders/create")
def order_create(body: OrderPayload) -> dict[str, Any]:
    """创建订单主记录和所有明细；整个过程在一个事务中完成。"""
    with connection() as conn:
        with conn.cursor() as cur:
            total = validate_details(cur, body.orderDetail)
            cur.execute("INSERT INTO purchase_order (order_number,total_amount,status,remark,expected_delivery_date,actual_delivery_date) VALUES (%s,%s,%s,%s,%s,%s)", (body.orderNumber, total, body.status, body.remark, body.expectedDeliveryDate, body.actualDeliveryDate))
            order_id = cur.lastrowid
            replace_details(cur, order_id, body.orderDetail)
            return ok(order_with_details(cur, order_id), "采购订单已创建")


@app.put("/api/orders/update/{id}")
def order_update(id: int, body: OrderPayload) -> dict[str, Any]:
    """整体更新订单及明细，并先锁住订单行以避免并发修改相互覆盖。"""
    with connection() as conn:
        with conn.cursor() as cur:
            one(cur, "SELECT id FROM purchase_order WHERE id=%s AND deleted=0 FOR UPDATE", (id,))
            total = validate_details(cur, body.orderDetail)
            cur.execute("UPDATE purchase_order SET order_number=%s,total_amount=%s,status=%s,remark=%s,expected_delivery_date=%s,actual_delivery_date=%s WHERE id=%s", (body.orderNumber, total, body.status, body.remark, body.expectedDeliveryDate, body.actualDeliveryDate, id))
            replace_details(cur, id, body.orderDetail)
            return ok(order_with_details(cur, id), "采购订单已更新")


@app.get("/api/orders/page")
def order_page(current: int = 1, size: int = 10, orderNumber: str | None = None, status: int | None = None, startDate: date | None = None, endDate: date | None = None) -> dict[str, Any]:
    """分页查询采购订单；结束日期加一天以包含该日期当天的全部订单。"""
    clauses, args = ["po.deleted=0"], []
    if orderNumber: clauses.append("po.order_number LIKE %s"); args.append(f"%{orderNumber}%")
    if status is not None: clauses.append("po.status=%s"); args.append(status)
    if startDate: clauses.append("po.order_time >= %s"); args.append(startDate)
    if endDate: clauses.append("po.order_time < DATE_ADD(%s, INTERVAL 1 DAY)"); args.append(endDate)
    where = " WHERE " + " AND ".join(clauses)
    with connection() as conn:
        with conn.cursor() as cur:
            data = page_query(cur, ORDER_SELECT + where + " ORDER BY po.order_time DESC", "SELECT COUNT(*) AS total FROM purchase_order po" + where, args, current, size)
            return ok(data)


@app.get("/api/orders/get/{id}")
def order_get(id: int) -> dict[str, Any]:
    """读取一张订单以及其全部未删除明细。"""
    with connection() as conn:
        with conn.cursor() as cur:
            return ok(order_with_details(cur, id))


@app.get("/api/orders/search-details")
def order_search_details(partName: str | None = None, startDate: datetime | None = None, endDate: datetime | None = None) -> dict[str, Any]:
    """跨订单搜索明细，同时返回订单、零件和供应商的关联信息。"""
    clauses, args = ["od.deleted=0", "po.deleted=0", "p.deleted=0"], []
    if partName: clauses.append("p.name LIKE %s"); args.append(f"%{partName}%")
    if startDate: clauses.append("po.order_time >= %s"); args.append(startDate)
    if endDate: clauses.append("po.order_time <= %s"); args.append(endDate)
    sql = "SELECT od.*, po.order_number AS orderNumber, po.order_time AS orderTime, po.status AS orderStatus, p.part_code AS partCode, p.name AS partName, s.id AS supplierId, s.name AS supplierName FROM order_detail od JOIN purchase_order po ON po.id=od.order_id JOIN part p ON p.id=od.part_id LEFT JOIN supplier s ON s.id=p.supplier_id WHERE " + " AND ".join(clauses) + " ORDER BY po.order_time DESC"
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return ok(cur.fetchall())


@app.get("/api/orders/statistics")
def order_statistics(startDate: date | None = None, endDate: date | None = None) -> dict[str, Any]:
    """按时间范围汇总订单数、总金额和各状态数量。"""
    clauses, args = ["deleted=0"], []
    if startDate: clauses.append("order_time >= %s"); args.append(startDate)
    if endDate: clauses.append("order_time < DATE_ADD(%s, INTERVAL 1 DAY)"); args.append(endDate)
    where = " WHERE " + " AND ".join(clauses)
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS totalOrders, COALESCE(SUM(total_amount),0) AS totalAmount, COALESCE(SUM(status=0),0) AS pendingCount, COALESCE(SUM(status=1),0) AS approvedCount, COALESCE(SUM(status=2),0) AS shippedCount, COALESCE(SUM(status=3),0) AS receivedCount, COALESCE(SUM(status=4),0) AS completedCount FROM purchase_order" + where, args)
            return ok(cur.fetchone())


@app.patch("/api/orders/update-status/{id}")
def order_update_status(id: int, status: int) -> dict[str, Any]:
    """只变更订单状态：0待审核、1已审核、2已发货、3已收货、4已完成。"""
    if status not in {0, 1, 2, 3, 4}: fail(422, "订单状态必须是 0 到 4")
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE purchase_order SET status=%s WHERE id=%s AND deleted=0", (status, id))
            if not cur.rowcount: fail(404, "采购订单不存在")
            return ok(order_with_details(cur, id), "采购订单状态已更新")


if __name__ == "__main__":
    # 仅当执行 ``python -m src.erp_api.main`` 时运行开发服务器；被其他模块导入时
    # 不会自动启动。host/port 从 .env 读取，方便 Windows 端口被保留时改为 8181。
    import uvicorn
    uvicorn.run(
        "src.erp_api.main:app",
        host=os.getenv("ERP_API_HOST", "0.0.0.0"),
        port=int(os.getenv("ERP_API_PORT", "8081")),
        reload=False,
    )
