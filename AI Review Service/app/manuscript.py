"""Turn a manuscript file into everything a reviewer looks at.

Plain text extraction loses most of what makes a paper reviewable: tables,
figures, charts and the reference list. This module keeps them:

* DOCX: paragraphs and tables in document order (tables as Markdown), headings,
  embedded pictures (sent to the model as images), native Word charts (their
  series data is read from the chart XML) and hyperlinks.
* PDF: text page by page, link annotations, and the original file, which the
  model receives whole so it sees every page as rendered, figures included.
  When the file is too large to attach, embedded images are sent instead.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from io import BytesIO
from xml.etree import ElementTree

from app import config

NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
R_EMBED = f"{{{NS['r']}}}embed"
R_ID = f"{{{NS['r']}}}id"

# Formats the vision models accept. EMF/WMF/TIFF pictures are listed but not sent.
SUPPORTED_IMAGE_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/gif", "image/webp"}

CAPTION_RE = re.compile(
    r"^\s*(рис(унок|\.)?|figure|fig\.?|сурет|диаграмма|график|chart|"
    r"табл(ица|\.)?|table|кесте)\s*[№#]?\s*\d+",
    re.IGNORECASE,
)
REFERENCES_HEADING_RE = re.compile(
    r"^\s*(\d+\.?\s*)?(список\s+(использованн(ой|ых)\s+)?(литературы|источников)|литература|"
    r"библиографи(я|ческий список)|references|bibliography|literature|"
    r"пайдаланылған\s+әдебиеттер(\s+тізімі)?|әдебиеттер(\s+тізімі)?)\s*:?\s*$",
    re.IGNORECASE,
)
DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s\"<>{}|\\^`]+", re.IGNORECASE)
URL_RE = re.compile(r"https?://[^\s<>\"'{}|\\^`\]\)]+", re.IGNORECASE)
TRAILING_PUNCT = ".,;:!?»”’'\")]}"


@dataclass
class ImageAsset:
    label: str
    mime: str
    data: bytes
    caption: str = ""


@dataclass
class ManuscriptBundle:
    text: str = ""
    file_kind: str = ""  # docx | pdf | text | ""
    file_name: str = ""
    pdf_bytes: bytes | None = None
    images: list[ImageAsset] = field(default_factory=list)
    tables_count: int = 0
    figures_count: int = 0
    charts_count: int = 0
    unsupported_figures: int = 0
    pages: int = 0
    links: list[str] = field(default_factory=list)
    dois: list[str] = field(default_factory=list)
    references: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def words(self) -> int:
        return len(self.text.split())

    def summary(self) -> dict:
        return {
            "file_kind": self.file_kind or None,
            "pages": self.pages or None,
            "words": self.words,
            "tables": self.tables_count,
            "figures": self.figures_count,
            "charts": self.charts_count,
            "images_sent": len(self.images),
            "pdf_attached": self.pdf_bytes is not None,
            "links": len(self.links),
            "dois": len(self.dois),
            "references": len(self.references),
            "warnings": self.warnings,
        }


def _clean_link(value: str) -> str:
    return value.rstrip(TRAILING_PUNCT)


def _unique(values) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value and value.lower() not in seen:
            seen.add(value.lower())
            result.append(value)
    return result


def find_dois(text: str) -> list[str]:
    return _unique(_clean_link(m.group(0)) for m in DOI_RE.finditer(text))


def find_urls(text: str) -> list[str]:
    return _unique(_clean_link(m.group(0)) for m in URL_RE.finditer(text))


def extract_references(text: str, limit: int = 200) -> list[str]:
    """Return the reference list: the entries after the last references heading."""
    lines = text.splitlines()
    start = None
    for index, line in enumerate(lines):
        if REFERENCES_HEADING_RE.match(line.strip().strip("#*").strip()):
            start = index + 1
    if start is None:
        return []
    body = [line.strip() for line in lines[start:] if line.strip() and not line.strip().startswith(("[[", "|", "---"))]
    numbered = re.compile(r"^(\[\d+\]|\d+[.)])\s+")
    is_numbered = any(numbered.match(line) for line in body[:5])
    entries: list[str] = []
    for line in body:
        starts_entry = bool(numbered.match(line)) if is_numbered else not line[:1].islower()
        if starts_entry or not entries:
            entries.append(line)
        else:
            entries[-1] = f"{entries[-1]} {line}"
        if len(entries) >= limit:
            break
    return [entry for entry in entries if len(entry) > 15]


def _table_to_markdown(rows: list[list[str]]) -> str:
    rows = [[cell.replace("|", "\\|").replace("\n", " ").strip() for cell in row] for row in rows if any(c.strip() for c in row)]
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(row) + " |" for row in rows[1:]]
    return "\n".join(lines)


def _docx_table_rows(table) -> list[list[str]]:
    rows: list[list[str]] = []
    for row in table.rows:
        cells: list[str] = []
        previous = None
        for cell in row.cells:
            # python-docx repeats merged cells; keep each one once.
            if cell._tc is previous:
                continue
            previous = cell._tc
            cells.append(cell.text)
        rows.append(cells)
    return rows


def _chart_to_text(xml: bytes) -> tuple[str, str]:
    """Read a native Word chart: its type, title and every series' values."""
    root = ElementTree.fromstring(xml)
    title = " ".join(t.text or "" for t in root.findall(".//c:title//a:t", NS)).strip()
    plot = root.find(".//c:plotArea", NS)
    kinds = []
    if plot is not None:
        kinds = [child.tag.split("}")[1] for child in plot if child.tag.endswith("Chart")]
    lines = [f"Тип: {', '.join(kinds) or 'неизвестен'}"]
    for axis in root.findall(".//c:valAx", NS) + root.findall(".//c:catAx", NS):
        axis_title = " ".join(t.text or "" for t in axis.findall(".//c:title//a:t", NS)).strip()
        if axis_title:
            lines.append(f"Ось: {axis_title}")
    for series in root.findall(".//c:ser", NS):
        name = " ".join(v.text or "" for v in series.findall("./c:tx//c:v", NS)).strip() or "без названия"
        cats = [v.text or "" for v in series.findall("./c:cat//c:pt/c:v", NS)]
        vals = [v.text or "" for v in series.findall("./c:val//c:pt/c:v", NS)]
        if not vals:
            vals = [v.text or "" for v in series.findall("./c:yVal//c:pt/c:v", NS)]
            cats = cats or [v.text or "" for v in series.findall("./c:xVal//c:pt/c:v", NS)]
        pairs = ", ".join(f"{c}={v}" if c else v for c, v in zip(cats or [""] * len(vals), vals))
        lines.append(f"Серия «{name}»: {pairs or 'данных нет'}")
    return title, "\n".join(lines)


def parse_docx(data: bytes, bundle: ManuscriptBundle) -> None:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(BytesIO(data))
    part = document.part
    parts: list[str] = []
    last_image: ImageAsset | None = None

    def add_drawings(element) -> None:
        nonlocal last_image
        for blip in element.iter(f"{{{NS['a']}}}blip"):
            rel_id = blip.get(R_EMBED)
            image_part = part.related_parts.get(rel_id) if rel_id else None
            if image_part is None:
                continue
            bundle.figures_count += 1
            label = f"Рисунок {bundle.figures_count}"
            mime = (getattr(image_part, "content_type", "") or "").lower()
            blob = image_part.blob
            if mime not in SUPPORTED_IMAGE_TYPES:
                bundle.unsupported_figures += 1
                parts.append(f"[[{label}: формат {mime or 'неизвестен'} не может быть показан модели]]")
                continue
            if len(blob) < config.AI_MIN_IMAGE_BYTES:
                bundle.figures_count -= 1  # icons, bullets and logos are not figures
                continue
            parts.append(f"[[{label} — изображение приложено ниже]]")
            if len(bundle.images) < config.AI_MAX_IMAGES and len(blob) <= config.AI_MAX_IMAGE_BYTES:
                last_image = ImageAsset(label=label, mime="image/jpeg" if mime == "image/jpg" else mime, data=blob)
                bundle.images.append(last_image)
            else:
                last_image = None
                parts[-1] = f"[[{label}: не передан модели из-за лимита изображений]]"
        for chart in element.iter(f"{{{NS['c']}}}chart"):
            rel_id = chart.get(R_ID)
            chart_part = part.related_parts.get(rel_id) if rel_id else None
            if chart_part is None:
                continue
            bundle.charts_count += 1
            try:
                chart_title, chart_text = _chart_to_text(chart_part.blob)
            except ElementTree.ParseError:
                chart_title, chart_text = "", "данные диаграммы не прочитаны"
            parts.append(f"[[Диаграмма {bundle.charts_count}{': ' + chart_title if chart_title else ''}]]\n{chart_text}")

    def add_hyperlinks(element) -> None:
        for link in element.iter(f"{{{NS['w']}}}hyperlink"):
            rel_id = link.get(R_ID)
            rel = part.rels.get(rel_id) if rel_id else None
            if rel is not None and rel.is_external:
                bundle.links.append(rel.target_ref)

    for child in document.element.body.iterchildren():
        tag = child.tag.split("}")[1]
        if tag == "p":
            paragraph = Paragraph(child, document)
            text = paragraph.text.strip()
            style = (paragraph.style.name if paragraph.style is not None else "") or ""
            add_hyperlinks(child)
            add_drawings(child)
            if not text:
                continue
            if CAPTION_RE.match(text):
                if last_image is not None and not last_image.caption and text.lower().startswith(("рис", "fig", "сурет")):
                    last_image.caption = text
                parts.append(f"**{text}**")
            elif style.lower().startswith(("heading", "заголовок", "title")):
                level = re.search(r"(\d)", style)
                parts.append(f"{'#' * min(int(level.group(1)) + 1 if level else 2, 4)} {text}")
            else:
                parts.append(text)
        elif tag == "tbl":
            table = Table(child, document)
            bundle.tables_count += 1
            add_hyperlinks(child)
            markdown = _table_to_markdown(_docx_table_rows(table))
            parts.append(f"[[Таблица {bundle.tables_count}]]\n{markdown}" if markdown else f"[[Таблица {bundle.tables_count}: пустая]]")
            add_drawings(child)

    # Footnotes and endnotes often hold the URLs of sources.
    for rel in part.rels.values():
        if rel.is_external and rel.reltype.endswith("/hyperlink"):
            bundle.links.append(rel.target_ref)

    bundle.text = "\n\n".join(parts)


def _pdf_links(page) -> list[str]:
    links: list[str] = []
    try:
        annotations = page.get("/Annots") or []
        for ref in annotations:
            annotation = ref.get_object()
            action = annotation.get("/A")
            action = action.get_object() if action is not None else None
            uri = action.get("/URI") if action is not None else None
            if uri:
                links.append(str(uri))
    except Exception:
        pass
    return links


def parse_pdf(data: bytes, bundle: ManuscriptBundle) -> None:
    from pypdf import PdfReader

    reader = PdfReader(BytesIO(data))
    bundle.pages = len(reader.pages)
    attach = config.AI_SEND_PDF_FILE and len(data) <= config.AI_MAX_PDF_BYTES
    if attach:
        bundle.pdf_bytes = data
    elif config.AI_SEND_PDF_FILE:
        bundle.warnings.append("PDF слишком большой для передачи целиком — модели переданы текст и извлечённые изображения")
    pages: list[str] = []
    for number, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        pages.append(f"--- Страница {number} ---\n{text}")
        bundle.links.extend(_pdf_links(page))
        bundle.tables_count += sum(1 for line in text.splitlines() if re.match(r"^\s*(табл(ица|\.)|table|кесте)\s*[№#]?\s*\d+", line, re.I))
        bundle.figures_count += sum(1 for line in text.splitlines() if re.match(r"^\s*(рис(унок|\.)|fig(ure|\.)|сурет)\s*[№#]?\s*\d+", line, re.I))
        if attach:
            continue
        try:
            for image in page.images:
                if len(bundle.images) >= config.AI_MAX_IMAGES:
                    break
                mime = "image/png" if image.name.lower().endswith(".png") else "image/jpeg" if image.name.lower().endswith((".jpg", ".jpeg")) else ""
                if not mime or not (config.AI_MIN_IMAGE_BYTES <= len(image.data) <= config.AI_MAX_IMAGE_BYTES):
                    continue
                bundle.images.append(ImageAsset(label=f"Изображение со страницы {number}", mime=mime, data=image.data))
        except Exception:
            bundle.warnings.append(f"Не удалось извлечь изображения со страницы {number}")
    bundle.text = "\n\n".join(pages)
    if bundle.pages and bundle.words < 20 * bundle.pages:
        bundle.warnings.append("В PDF почти нет текстового слоя — возможно, это скан")


def build_bundle(data: bytes, *, content_type: str = "", file_name: str = "") -> ManuscriptBundle:
    bundle = ManuscriptBundle(file_name=file_name)
    content_type = content_type.lower()
    name = file_name.lower()
    try:
        if "pdf" in content_type or name.endswith(".pdf") or data[:5] == b"%PDF-":
            bundle.file_kind = "pdf"
            parse_pdf(data, bundle)
        elif "wordprocessingml" in content_type or name.endswith(".docx") or (data[:2] == b"PK" and b"word/" in data[:4000]):
            bundle.file_kind = "docx"
            parse_docx(data, bundle)
        elif content_type.startswith("text/") or name.endswith((".txt", ".md")):
            bundle.file_kind = "text"
            bundle.text = data.decode("utf-8", errors="replace")
        else:
            bundle.warnings.append("Формат рукописи не поддерживается для анализа (нужен PDF, DOCX или TXT)")
            return bundle
    except Exception as exc:  # a broken file must not break the review
        bundle.warnings.append(f"Не удалось разобрать файл рукописи: {exc.__class__.__name__}")
    finalize(bundle)
    return bundle


def finalize(bundle: ManuscriptBundle) -> ManuscriptBundle:
    if bundle.unsupported_figures:
        bundle.warnings.append(
            f"{bundle.unsupported_figures} рисунк(а/ов) в формате, который модель не видит (EMF/WMF/TIFF) — проверьте их вручную"
        )
    bundle.links = _unique(_clean_link(link) for link in bundle.links + find_urls(bundle.text) if link.lower().startswith(("http://", "https://")))
    bundle.dois = find_dois(bundle.text + "\n" + "\n".join(bundle.links))
    bundle.references = extract_references(bundle.text)
    return bundle
