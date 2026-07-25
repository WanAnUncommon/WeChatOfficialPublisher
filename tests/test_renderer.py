import tempfile
import unittest
from pathlib import Path

from wechat_publisher.renderer import render_markdown


class RendererTests(unittest.TestCase):
    def test_extracts_title_and_removes_it_from_body(self) -> None:
        rendered = render_markdown(
            "# 示例标题\n\n正文内容。\n\n## 小节",
            source_path=Path("article.md"),
        )

        self.assertEqual(rendered.title, "示例标题")
        self.assertNotIn("<h1", rendered.body_html)
        self.assertIn("正文内容。", rendered.body_html)
        self.assertIn("<title>示例标题</title>", rendered.full_html)
        self.assertIn("border-left: 4px solid #07c160", rendered.body_html)

    def test_uses_filename_and_plain_text_digest(self) -> None:
        rendered = render_markdown(
            "这是一段正文。\n\n第二段。",
            source_path=Path("fallback-name.md"),
        )

        self.assertEqual(rendered.title, "fallback-name")
        self.assertEqual(rendered.digest, "这是一段正文。 第二段。")

    def test_appends_bold_footer_without_adding_it_to_digest(self) -> None:
        rendered = render_markdown(
            "正文。",
            source_path=Path("article.md"),
            footer_text="自定义结尾 <内容>",
        )

        self.assertIn("<strong", rendered.body_html)
        self.assertIn("自定义结尾 &lt;内容&gt;", rendered.body_html)
        self.assertTrue(rendered.body_html.endswith("</strong></p>"))
        self.assertEqual(rendered.digest, "正文。")

    def test_can_disable_footer(self) -> None:
        rendered = render_markdown(
            "正文。",
            source_path=Path("article.md"),
            footer_text=None,
        )

        self.assertNotIn("感谢你读到这里", rendered.body_html)

    def test_removes_executable_html(self) -> None:
        rendered = render_markdown(
            '# 标题\n\n<script>alert(1)</script><p onclick="run()">正文</p>',
            source_path=Path("article.md"),
        )

        self.assertNotIn("<script", rendered.body_html)
        self.assertNotIn("onclick", rendered.body_html)

    def test_renders_table_and_relative_image(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            source = Path(temporary_directory) / "article.md"
            rendered = render_markdown(
                "# 标题\n\n| A | B |\n| - | - |\n| 1 | 2 |\n\n![图](images/a.png)",
                source_path=source,
            )

        self.assertIn("<table", rendered.body_html)
        self.assertIn('src="images/a.png"', rendered.body_html)


if __name__ == "__main__":
    unittest.main()

