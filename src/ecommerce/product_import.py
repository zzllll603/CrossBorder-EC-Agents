"""Validate an entire spreadsheet before updating the structured product catalogue."""
import csv
from io import BytesIO, StringIO
from pathlib import PurePosixPath
from zipfile import ZipFile

from openpyxl import load_workbook
from pydantic import ValidationError
from .catalog import ProductFacts

MAX_PRODUCT_ROWS = 500
MAX_PRODUCT_IMPORT_BYTES = 2 * 1024 * 1024
MAX_EXPANDED_BYTES = 10 * 1024 * 1024
COLUMNS = set(ProductFacts.model_fields)


class ProductImportError(ValueError):
    def __init__(self, message, issues=None):
        super().__init__(message)
        self.issues = issues or []


def _validate_table(rows) -> list[ProductFacts]:
    try:
        headings = [str(value or "").strip() for value in next(rows)]
    except StopIteration as exc:
        raise ProductImportError("表格缺少表头") from exc
    required = {field for field, schema in ProductFacts.model_fields.items() if schema.is_required()}
    if (len(headings) != len(set(headings)) or set(headings) - COLUMNS or required - set(headings)):
        raise ProductImportError("表头需使用 ProductFacts 字段名，必填字段须齐全且不可重复",
                                 [{"missing": sorted(required - set(headings)),
                                   "unknown": sorted(set(headings) - COLUMNS)}])
    products, seen, issues = [], set(), []
    for number, line in enumerate(rows, start=2):
        if number > MAX_PRODUCT_ROWS + 1:
            raise ProductImportError(f"产品表最多允许 {MAX_PRODUCT_ROWS} 行")
        if not any(value is not None and str(value).strip() for value in line):
            continue
        if any(value is not None and str(value).strip() for value in line[len(headings):]):
            issues.append({"row": number, "message": "存在超出表头的值"})
            continue
        data = {field: value for field, value in zip(headings, line)
                if value is not None and str(value).strip()}
        try:
            facts = ProductFacts.model_validate(data)
        except ValidationError as exc:
            issues.append({"row": number, "fields": [
                {"field": error["loc"][0], "message": error["msg"]} for error in exc.errors()
            ]})
            continue
        if facts.sku in seen:
            issues.append({"row": number, "fields": [{"field": "sku", "message": "SKU 重复"}]})
        else:
            products.append(facts)
            seen.add(facts.sku)
    if issues:
        raise ProductImportError("未导入任何产品，先修正表格中的错误", issues)
    if not products:
        raise ProductImportError("表格中没有产品记录")
    return products


def parse_product_table(name: str, content: bytes) -> list[ProductFacts]:
    if len(content) > MAX_PRODUCT_IMPORT_BYTES:
        raise ProductImportError("产品表超过 2 MB")
    suffix = PurePosixPath(name).suffix.casefold()
    if suffix == ".csv":
        return _validate_table(csv.reader(StringIO(content.decode("utf-8-sig"), newline="")))
    if suffix != ".xlsx":
        raise ProductImportError("产品批量导入支持 UTF-8 CSV 或 XLSX")
    with ZipFile(BytesIO(content)) as archive:
        if sum(item.file_size for item in archive.infolist()) > MAX_EXPANDED_BYTES:
            raise ProductImportError("XLSX 解压体积超过 10 MB")
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=True, keep_links=False)
    try:
        sheet = workbook.worksheets[0]
        if ((sheet.max_row or 0) > MAX_PRODUCT_ROWS + 1 or (sheet.max_column or 0) > len(COLUMNS)):
            raise ProductImportError("首张工作表的行数或列数超过限制")
        return _validate_table(sheet.iter_rows(values_only=True))
    finally:
        workbook.close()


async def put_products(user_id: str, products: list[ProductFacts]) -> list[str]:
    import asyncio
    from .rag.service import get_knowledge_service

    return await asyncio.to_thread(get_knowledge_service().metadata.save_products, user_id, products)
