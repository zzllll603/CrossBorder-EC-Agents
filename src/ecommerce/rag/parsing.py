"""Structure-aware extraction and LangChain document chunking."""
from collections import Counter
from contextlib import closing
from io import BytesIO, StringIO
import os
from pathlib import PurePosixPath
import re
import subprocess
from threading import Lock
import unicodedata
from zipfile import ZipFile

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter
from .config import MAX_CHUNKS, MAX_FILE_BYTES

MAX_TEXT_CHARS = 600_000
MAX_OCR_PDF_PAGES = 8
_PDF_RENDER_LOCK = Lock()
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
TEXT_EXTENSIONS = {".md", ".txt"}
SUPPORTED = IMAGE_EXTENSIONS | TEXT_EXTENSIONS | {".pdf", ".docx", ".xlsx", ".csv", ".html"}

def safe_office_zip(content):
    with ZipFile(BytesIO(content)) as archive:
        if sum(item.file_size for item in archive.infolist()) > 100 * 1024 * 1024:
            raise ValueError("Office archive exceeds extracted size limit")

def table_sections(location, rows):
    header = None
    result = []
    for number, row in enumerate(rows, 1):
        if number > 10000 or len(row) > 100:
            raise ValueError("Table exceeds row or column limit")
        values = ["" if cell is None else str(cell).strip() for cell in row]
        if not any(values):
            continue
        if header is None:
            header = values
        else:
            fields = [f"{(header[i] if i < len(header) else '') or f'Column {i+1}'}: {value}"
                      for i, value in enumerate(values) if value]
            result.append((f"{location} / row {number}"[:300], " | ".join(fields)))
    if header and not result:
        result.append((location, " | ".join(header)))
    return result

def _ocr(content: bytes, executable: str) -> str:
    result = subprocess.run(
        [executable, "stdin", "stdout", "-l", os.getenv("RAG_OCR_LANGUAGES", "eng")],
        input=content, capture_output=True, check=True, timeout=15,
    )
    return result.stdout.decode("utf-8").strip()


def _ocr_pdf_pages(content: bytes, pages: list[int], executable: str) -> list[tuple[str, str]]:
    if len(pages) > MAX_OCR_PDF_PAGES:
        raise ValueError(f"单个 PDF 最多识别 {MAX_OCR_PDF_PAGES} 个扫描页面，请拆分文件")
    import pypdfium2

    recognized = []
    for page_number in pages:
        with _PDF_RENDER_LOCK:
            with closing(pypdfium2.PdfDocument(content)) as pdf:
                with closing(pdf[page_number - 1]) as page:
                    width, height = page.get_size()
                    scale = min(2.0, (8_000_000 / (width * height)) ** 0.5)
                    with closing(page.render(scale=scale)) as bitmap:
                        buffer = BytesIO()
                        bitmap.to_pil().save(buffer, format="PNG")
        recognized.append((f"Page {page_number} (OCR)", _ocr(buffer.getvalue(), executable)))
    return recognized



def extract_sections(name, content, note):
    suffix = PurePosixPath(name).suffix.lower()
    if suffix not in SUPPORTED or not content or len(content) > MAX_FILE_BYTES:
        raise ValueError("unsupported file format, empty file, or size limit exceeded")
    if suffix in TEXT_EXTENSIONS:
        sections = [("Text", content.decode("utf-8-sig"))]
    elif suffix == ".csv":
        import csv
        sections = table_sections("CSV", csv.reader(StringIO(content.decode("utf-8-sig"))))
    elif suffix == ".html":
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(content, "html.parser")
        for node in soup.select("script, style, iframe, template, nav, footer, noscript"):
            node.decompose()
        for heading in soup.select("h1, h2, h3, h4, h5, h6"):
            heading.string = "## " + heading.get_text(" ", strip=True)
        tables = []
        for number, table in enumerate(soup.select("table"), 1):
            rows = ([cell.get_text(" ", strip=True) for cell in row.find_all(["th", "td"])]
                    for row in table.select("tr"))
            tables.extend(table_sections(f"HTML table {number}", rows))
            table.decompose()
        sections = [("HTML", soup.get_text("\n", strip=True)), *tables]
    elif suffix == ".docx":
        from docx import Document as WordDocument
        safe_office_zip(content)
        document = WordDocument(BytesIO(content))
        sections = [("Word", "\n".join(("## " if p.style and "Heading" in p.style.name else "") + p.text
                                       for p in document.paragraphs))]
        for number, table in enumerate(document.tables, 1):
            sections.extend(table_sections(f"Table {number}", ([cell.text for cell in row.cells] for row in table.rows)))
    elif suffix == ".xlsx":
        from openpyxl import load_workbook
        safe_office_zip(content)
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True, keep_links=False)
        try:
            sections = []
            for sheet in workbook.worksheets:
                if (sheet.max_row or 0) > 10000 or (sheet.max_column or 0) > 100:
                    raise ValueError("Excel worksheet exceeds row or column limit")
                sections.extend(table_sections(sheet.title, sheet.iter_rows(values_only=True)))
        finally:
            workbook.close()
    elif suffix == ".pdf":
        from pypdf import PdfReader
        pdf = PdfReader(BytesIO(content))
        if pdf.is_encrypted or len(pdf.pages) > 200:
            raise ValueError("PDF encrypted or exceeds page limit")
        pages = [(page.extract_text() or "").strip().splitlines() for page in pdf.pages]
        repeated = Counter(line for lines in pages if len(lines) >= 4
                           for line in {lines[0].strip(), lines[-1].strip()})
        sections = []
        for i, lines in enumerate(pages, 1):
            trimmed = [line for j, line in enumerate(lines) if
                       not (j in {0, len(lines)-1} and repeated[line.strip()] >= max(3, len(pages)*.6))]
            sections.append((f"Page {i}", "\n".join(trimmed)))
        empty = [i for i, (_, text) in enumerate(sections, 1) if not text.strip()]
        if empty and (executable := os.getenv("RAG_TESSERACT_EXECUTABLE")):
            for i, recognized in zip(empty, _ocr_pdf_pages(content, empty, executable), strict=True):
                sections[i-1] = recognized
    else:
        from PIL import Image
        with Image.open(BytesIO(content)) as image:
            if image.width * image.height > 20_000_000:
                raise ValueError("Image exceeds pixel limit")
            image.verify()
        executable = os.getenv("RAG_TESSERACT_EXECUTABLE")
        sections = [("Image OCR", _ocr(content, executable))] if executable else []
    if note.strip():
        sections.append(("Operator note", note.strip()))
    sections = [(location, text.strip()) for location, text in sections if text.strip()]
    if not sections or sum(len(text) for _, text in sections) > MAX_TEXT_CHARS:
        raise ValueError("No readable text or extracted text exceeds the limit")
    return sections


def parse_chunks(name, body, note, doc_type):
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=600, chunk_overlap=100, keep_separator="end",
        separators=["\n\n", "\n", "\u3002", "\uff1b", "\uff0c", ". ", "; ", ", ", " ", ""],
    )
    chunks = []
    section = ""
    for location, text in extract_sections(name, body, note):
        text = unicodedata.normalize("NFC", text)
        text = re.sub(r"[^\S\n]+", " ", text)
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
        for block in re.split(r"(?m)(?=^#{1,6}[ \t]+)", text):
            block = block.strip()
            if not block:
                continue
            first, newline, rest = block.partition("\n")
            if newline and first.startswith("#"):
                section, block = first.lstrip("# ").strip()[:220], rest.strip()
            groups = [block]
            if doc_type == "faq":
                groups = re.split(r"(?im)(?=^(?:Q[.:]|\u95ee[\uff1a:]|Frage[.:]))", block)
            elif doc_type in {"platform_policy", "customer_review"}:
                groups = re.split(r"\n\s*\n", block)
            page = re.match(r"Page (\d+)", location)
            metadata = {"section": section, "location": location[:300], "page": int(page[1]) if page else 0}
            for group in groups:
                if group.strip():
                    chunks.extend(splitter.split_documents([Document(page_content=group.strip(), metadata=metadata)]))
    if not chunks or len(chunks) > MAX_CHUNKS:
        raise ValueError("Invalid number of parsed chunks")
    return chunks
