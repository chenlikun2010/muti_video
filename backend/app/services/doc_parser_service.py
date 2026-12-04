"""通用办公与知识库多格式文档解析器（支持 PDF / Word / Excel / PPT / Markdown / TXT / CSV / JSON）。"""

from __future__ import annotations

import io
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any


SUPPORTED_KB_UPLOAD_EXTS = {
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".xlsm",
    ".ppt",
    ".pptx",
    ".md",
    ".txt",
    ".csv",
    ".json",
}


def _extract_pdf(raw_bytes: bytes) -> tuple[str, dict[str, Any]]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw_bytes))
    pages_text: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        txt = (page.extract_text() or "").strip()
        if txt:
            pages_text.append(f"--- 第 {idx} 页 ---\n{txt}")
    return "\n\n".join(pages_text).strip(), {"format": "pdf", "pages": len(reader.pages)}


def _extract_docx(raw_bytes: bytes) -> tuple[str, dict[str, Any]]:
    try:
        from docx import Document

        doc = Document(io.BytesIO(raw_bytes))
        blocks: list[str] = []
        for p in doc.paragraphs:
            t = (p.text or "").strip()
            if t:
                blocks.append(t)
        for tbl in doc.tables:
            rows_txt: list[str] = []
            for row in tbl.rows:
                cells = [(c.text or "").strip().replace("\n", " ") for c in row.cells]
                if any(cells):
                    rows_txt.append(" | ".join(cells))
            if rows_txt:
                blocks.append("\n".join(rows_txt))
        return "\n\n".join(blocks).strip(), {"format": "docx", "paragraphs": len(doc.paragraphs), "tables": len(doc.tables)}
    except ImportError:
        # 零依赖 XML 兜底
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        texts = [el.text for el in root.iter() if el.tag.endswith("}t") and el.text]
        return "\n".join(texts).strip(), {"format": "docx"}


def _extract_legacy_doc_macos(raw_bytes: bytes, suffix: str) -> tuple[str, dict[str, Any]]:
    """使用 macOS 内置 textutil 提取旧版 .doc / .rtf 文档文本。"""
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=True) as tf:
        tf.write(raw_bytes)
        tf.flush()
        res = subprocess.run(
            ["/usr/bin/textutil", "-convert", "txt", "-stdout", tf.name],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if res.returncode == 0 and (res.stdout or "").strip():
            return res.stdout.strip(), {"format": suffix.lstrip("."), "engine": "macos_textutil"}
    raise ValueError(f"无法直接解析旧版 {suffix} 二进制格式，建议另存为 {suffix}x 或配置 WeKnora Docker 解析")


def _extract_xlsx(raw_bytes: bytes) -> tuple[str, dict[str, Any]]:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    sheets_out: list[str] = []
    total_rows = 0
    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        lines: list[str] = [f"### 工作表: {sheet_name}"]
        row_cnt = 0
        for row in ws.iter_rows(values_only=True):
            vals = [str(v).strip() if v is not None else "" for v in row]
            if any(vals):
                lines.append(" | ".join(vals))
                row_cnt += 1
                total_rows += 1
                if row_cnt >= 500:
                    lines.append("...（已截断超过 500 行的数据）")
                    break
        if row_cnt > 0:
            sheets_out.append("\n".join(lines))
    wb.close()
    return "\n\n".join(sheets_out).strip(), {"format": "xlsx", "sheets": len(wb.sheetnames), "rows": total_rows}


def _extract_pptx(raw_bytes: bytes) -> tuple[str, dict[str, Any]]:
    try:
        from pptx import Presentation

        prs = Presentation(io.BytesIO(raw_bytes))
        slides_out: list[str] = []
        for idx, slide in enumerate(prs.slides, start=1):
            parts: list[str] = []
            for shape in slide.shapes:
                if shape.has_text_frame:
                    t = (shape.text_frame.text or "").strip()
                    if t:
                        parts.append(t)
                if shape.has_table:
                    for row in shape.table.rows:
                        cells = [(c.text or "").strip().replace("\n", " ") for c in row.cells]
                        if any(cells):
                            parts.append(" | ".join(cells))
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                nt = (slide.notes_slide.notes_text_frame.text or "").strip()
                if nt:
                    parts.append(f"[备注] {nt}")
            if parts:
                slides_out.append(f"### 幻灯片 {idx}\n" + "\n".join(parts))
        return "\n\n".join(slides_out).strip(), {"format": "pptx", "slides": len(prs.slides)}
    except ImportError:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            slide_files = sorted(n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml"))
            blocks: list[str] = []
            for idx, sf in enumerate(slide_files, start=1):
                root = ET.fromstring(zf.read(sf))
                txts = [el.text for el in root.iter() if el.tag.endswith("}t") and el.text]
                if txts:
                    blocks.append(f"### 幻灯片 {idx}\n" + "\n".join(txts))
        return "\n\n".join(blocks).strip(), {"format": "pptx"}


def extract_document_text(filename: str, raw_bytes: bytes) -> tuple[str, dict[str, Any]]:
    """根据文件后缀自动提取 Word/PDF/Excel/PPT/文本格式内容，返回 (extracted_text, meta)。"""
    ext = Path(filename or "upload.txt").suffix.lower()
    if ext not in SUPPORTED_KB_UPLOAD_EXTS:
        raise ValueError(
            f"不支持的文件格式: {ext or '未知'}。当前支持 PDF / Word (.docx/.doc) / Excel (.xlsx) / PPT (.pptx) / MD / TXT / CSV / JSON"
        )
    if ext == ".pdf":
        return _extract_pdf(raw_bytes)
    if ext == ".docx":
        return _extract_docx(raw_bytes)
    if ext == ".doc":
        return _extract_legacy_doc_macos(raw_bytes, ".doc")
    if ext in (".xlsx", ".xlsm"):
        return _extract_xlsx(raw_bytes)
    if ext == ".xls":
        raise ValueError("暂不支持旧版二进制 .xls，请在 Excel/WPS 中另存为 .xlsx 后上传")
    if ext == ".pptx":
        return _extract_pptx(raw_bytes)
    if ext == ".ppt":
        raise ValueError("暂不支持旧版二进制 .ppt，请在 PowerPoint/WPS 中另存为 .pptx 后上传")

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = raw_bytes.decode("gb18030", errors="ignore")
    return text.strip(), {"format": ext.lstrip(".")}
