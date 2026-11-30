from __future__ import annotations

import io
import re
import subprocess
import tempfile
from pathlib import Path

from PIL import Image
from docx import Document
from pypdf import PdfReader
import pytesseract

from .schemas import ExtractedField, ExtractedForm


def extract_text(path: Path, mime: str) -> tuple[str, int]:
    if mime == "application/pdf":
        reader = PdfReader(str(path))
        if len(reader.pages) > 25:
            raise ValueError("PDF exceeds the 25-page demo limit")
        pages = [page.extract_text() or "" for page in reader.pages]
        if sum(len(page.strip()) for page in pages) < max(30, len(pages) * 10):
            with tempfile.TemporaryDirectory(prefix="formsaathi-ocr-") as temp:
                prefix = Path(temp) / "page"
                subprocess.run(
                    ["pdftoppm", "-png", "-r", "150", "-f", "1", "-l", str(len(pages)), str(path), str(prefix)],
                    check=True,
                    capture_output=True,
                    timeout=180,
                )
                rendered = sorted(Path(temp).glob("page-*.png"))
                if not rendered:
                    raise ValueError("Scanned PDF rendering produced no pages")
                pages = []
                for image_path in rendered:
                    with Image.open(image_path) as image:
                        pages.append(pytesseract.image_to_string(image, lang="eng+hin"))
        return "\n\n".join(f"[Page {i}]\n{text}" for i, text in enumerate(pages, 1)), len(pages)
    if mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        document = Document(str(path))
        return "\n".join(p.text for p in document.paragraphs), 1
    if mime in {"image/jpeg", "image/png"}:
        with Image.open(path) as image:
            if image.width * image.height > 25_000_000:
                raise ValueError("Image exceeds the 25 megapixel demo limit")
            return pytesseract.image_to_string(image, lang="eng+hin"), 1
    raise ValueError("Unsupported file type")


def heuristic_extract(text: str, title: str, department: str) -> ExtractedForm:
    fields: list[ExtractedField] = []
    current_page = 1
    for raw in text.splitlines():
        line = " ".join(raw.split()).strip()
        page_match = re.match(r"\[Page (\d+)\]", line)
        if page_match:
            current_page = int(page_match.group(1))
            continue
        candidate = ""
        if ":" in line and 2 <= len(line.split(":", 1)[0]) <= 100:
            candidate = line.split(":", 1)[0]
        elif re.search(r"_{3,}|\.{4,}|\[\s*\]", line) and len(line) <= 160:
            candidate = re.split(r"_{3,}|\.{4,}|\[", line)[0]
        if candidate and candidate.casefold() not in {f.original_label.casefold() for f in fields}:
            required = True if "required" in line.casefold() or "*" in line else None
            fields.append(ExtractedField(original_label=candidate.strip(" -*"), required=required, source_page=current_page, source_excerpt=line[:500]))
        if len(fields) >= 60:
            break
    if not fields:
        fields = [ExtractedField(original_label="Field 1 — review and rename", source_page=1, source_excerpt=text[:500])]
    return ExtractedForm(title=title, department=department, fields=fields)


def magic_mime(data: bytes, filename: str) -> str | None:
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"PK\x03\x04") and filename.lower().endswith(".docx"):
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    return None
