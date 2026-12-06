import importlib.util
import os
import struct
import unittest
import zlib
from io import BytesIO

from app.manuscript import build_bundle, extract_references, find_dois, find_urls


def make_png(width: int = 48, height: int = 48) -> bytes:
    raw = b"".join(b"\x00" + os.urandom(width * 3) for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def add_hyperlink(paragraph, url: str, text: str) -> None:
    from docx.opc.constants import RELATIONSHIP_TYPE
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    rel_id = paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), rel_id)
    run = OxmlElement("w:r")
    text_el = OxmlElement("w:t")
    text_el.text = text
    run.append(text_el)
    link.append(run)
    paragraph._p.append(link)


def make_docx() -> bytes:
    from docx import Document

    document = Document()
    document.add_heading("Введение", level=1)
    document.add_paragraph("Результаты приведены в таблице 1 и на рисунке 1.")
    table = document.add_table(rows=3, cols=2)
    for row, values in enumerate((("Группа", "Среднее"), ("A", "12,5"), ("B", "14,1"))):
        for col, value in enumerate(values):
            table.cell(row, col).text = value
    document.add_picture(BytesIO(make_png()))
    document.add_paragraph("Рисунок 1 — Динамика показателя")
    add_hyperlink(document.add_paragraph("Данные: "), "https://example.org/dataset", "набор данных")
    document.add_paragraph("Список литературы")
    document.add_paragraph("1. Иванов И. И. Статья о методе // Журнал. 2020. doi:10.1234/abcd.5678.")
    document.add_paragraph("2. Smith J. Another paper. Nature, 2021. https://doi.org/10.1038/s41586-021-00001-x")
    out = BytesIO()
    document.save(out)
    return out.getvalue()


class DocxExtractionTests(unittest.TestCase):
    def setUp(self):
        self.bundle = build_bundle(make_docx(), file_name="paper.docx")

    def test_tables_are_kept_as_markdown_in_document_order(self):
        text = self.bundle.text
        self.assertEqual(self.bundle.tables_count, 1)
        self.assertIn("[[Таблица 1]]", text)
        self.assertIn("| Группа | Среднее |", text)
        self.assertIn("| B | 14,1 |", text)
        self.assertLess(text.index("таблице 1"), text.index("[[Таблица 1]]"))

    def test_figures_are_sent_as_images_with_captions(self):
        self.assertEqual(self.bundle.figures_count, 1)
        self.assertEqual(len(self.bundle.images), 1)
        self.assertEqual(self.bundle.images[0].mime, "image/png")
        self.assertEqual(self.bundle.images[0].caption, "Рисунок 1 — Динамика показателя")
        self.assertIn("[[Рисунок 1", self.bundle.text)

    def test_headings_links_dois_and_references(self):
        self.assertIn("## Введение", self.bundle.text)
        self.assertIn("https://example.org/dataset", self.bundle.links)
        self.assertEqual(self.bundle.dois, ["10.1234/abcd.5678", "10.1038/s41586-021-00001-x"])
        self.assertEqual(len(self.bundle.references), 2)


@unittest.skipUnless(importlib.util.find_spec("reportlab"), "reportlab is needed only to build a test PDF")
class PdfExtractionTests(unittest.TestCase):
    def test_pdf_is_attached_and_text_paged(self):
        from reportlab.pdfgen import canvas

        out = BytesIO()
        pdf = canvas.Canvas(out)
        pdf.drawString(72, 750, "Table 1 Results of the experiment")
        pdf.linkURL("https://example.com/source", (72, 700, 200, 720))
        pdf.showPage()
        pdf.drawString(72, 750, "Figure 1 Growth curve")
        pdf.save()
        bundle = build_bundle(out.getvalue(), content_type="application/pdf", file_name="paper.pdf")
        self.assertEqual(bundle.file_kind, "pdf")
        self.assertEqual(bundle.pages, 2)
        self.assertIsNotNone(bundle.pdf_bytes)
        self.assertIn("--- Страница 2 ---", bundle.text)
        self.assertEqual((bundle.tables_count, bundle.figures_count), (1, 1))
        self.assertIn("https://example.com/source", bundle.links)


class TextHelpersTests(unittest.TestCase):
    def test_trailing_punctuation_is_stripped(self):
        self.assertEqual(find_dois("см. (doi:10.1000/xyz123)."), ["10.1000/xyz123"])
        self.assertEqual(find_urls("site https://a.org/page, and more"), ["https://a.org/page"])

    def test_unnumbered_references_join_wrapped_lines(self):
        text = "Текст\nReferences\nSmith J. A long title\nthat wraps to the next line. 2020.\nDoe A. Second work. 2019."
        self.assertEqual(extract_references(text), [
            "Smith J. A long title that wraps to the next line. 2020.",
            "Doe A. Second work. 2019.",
        ])

    def test_unsupported_format_is_reported(self):
        bundle = build_bundle(b"\x00\x01binary", file_name="paper.odt")
        self.assertTrue(bundle.warnings)


if __name__ == "__main__":
    unittest.main()
