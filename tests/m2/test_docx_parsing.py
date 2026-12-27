# Verifies Word paragraph order, headings, table anchors and bounded package parsing.

import sys
import unittest
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from docx import Document
from docx.document import Document as WordDocument
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml.ns import qn

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from app.docx_parsing import parse_docx
from app.parsing import InvalidDocument
from app.settings import Settings


def docx_bytes(document: WordDocument) -> bytes:
    """Serialize the actual Word package consumed by the parser."""
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


class WordParsing(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = Settings.model_construct(docx_max_expanded_bytes=4 * 1024 * 1024)

    def test_heading_path_logical_lines_and_interleaved_table(self) -> None:
        document = Document()
        title = document.add_heading("保养手册", level=1)
        title._p.set(qn("w14:paraId"), "15AA002C")
        document.add_paragraph()
        custom = document.styles.add_style("自定义二级标题", WD_STYLE_TYPE.PARAGRAPH)
        custom.base_style = document.styles["Heading 2"]
        document.add_paragraph("检查周期", custom)
        document.add_paragraph("请定期检查。\n按登记日期计算。")
        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "动力电池"
        table.cell(0, 1).text = "90 天"
        document.add_heading("附录", level=1)
        document.add_paragraph("记录编号")

        sections = parse_docx(docx_bytes(document), self.settings)
        self.assertEqual([s.text for s in sections], [
            "保养手册", "检查周期", "请定期检查。\n按登记日期计算。", "动力电池", "90 天", "附录", "记录编号",
        ])
        self.assertEqual([s.line_start for s in sections], [1, 3, 4, 6, 7, 8, 9])
        self.assertEqual(sections[0].locator["word_paragraph_id"], "15AA002C")
        self.assertEqual(sections[4].heading, "保养手册 / 检查周期")
        self.assertEqual(sections[4].locator, {
            "source_type": "docx_cell", "paragraph_id": "p6", "table": 1, "row": 1, "column": 2,
        })
        self.assertEqual(sections[-1].heading, "附录")
        self.assertEqual(sections[-1].locator, {"source_type": "docx_paragraph", "paragraph_id": "p8"})
        self.assertTrue(all("page_no" not in section.locator for section in sections))

    def test_merged_cells_are_visited_once_and_nested_table_has_own_number(self) -> None:
        document = Document()
        table = document.add_table(rows=2, cols=3)
        table.cell(0, 0).merge(table.cell(1, 1)).text = "合并内容"
        outer = table.cell(0, 2)
        outer.text = "嵌套前"
        nested = outer.add_table(rows=1, cols=1)
        nested.cell(0, 0).text = "表中表"
        outer.add_paragraph("嵌套后")
        table.cell(1, 2).text = "末格"

        sections = parse_docx(docx_bytes(document), self.settings)
        self.assertEqual([s.text for s in sections], ["合并内容", "嵌套前", "表中表", "嵌套后", "末格"])
        self.assertEqual(
            [(s.locator["table"], s.locator["row"], s.locator["column"]) for s in sections],
            [(1, 1, 1), (1, 1, 3), (2, 1, 1), (1, 1, 3), (1, 2, 3)],
        )

    def test_empty_malformed_and_oversize_docx_have_durable_errors(self) -> None:
        valid = docx_bytes(Document())
        malformed = BytesIO()
        with ZipFile(malformed, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", "<bad")
        for blob, expected in [
            (valid, "invalid_or_empty_text"),
            (b"wrong format", "invalid_docx"),
            (malformed.getvalue(), "invalid_docx"),
        ]:
            with self.subTest(expected=expected), self.assertRaisesRegex(InvalidDocument, f"^{expected}$"):
                parse_docx(blob, self.settings)
        limited = self.settings.model_copy(update={"docx_max_expanded_bytes": 1024})
        with self.assertRaisesRegex(InvalidDocument, "^docx_expansion_limit$"):
            parse_docx(valid, limited)
