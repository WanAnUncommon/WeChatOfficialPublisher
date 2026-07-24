import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from wechat_publisher.cli import main


class CliTests(unittest.TestCase):
    def test_render_only_writes_sibling_html(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            source = Path(temporary_directory) / "article.md"
            source.write_text("# 标题\n\n正文", encoding="utf-8")

            result = main([str(source), "--render-only"])

            self.assertEqual(result, 0)
            output = source.with_suffix(".html")
            self.assertTrue(output.is_file())
            self.assertIn("正文", output.read_text(encoding="utf-8"))

    def test_publish_passes_resolved_defaults_to_client(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            source = Path(temporary_directory) / "article.md"
            source.write_text("# 标题\n\n正文", encoding="utf-8")

            with (
                patch.dict(
                    os.environ,
                    {
                        "WECHAT_APPID": "appid",
                        "WECHAT_APPSECRET": "secret",
                        "WECHAT_AUTHOR": "默认作者",
                        "WECHAT_THUMB_MEDIA_ID": "existing-thumb",
                    },
                    clear=True,
                ),
                patch("wechat_publisher.cli._load_environment"),
                patch("wechat_publisher.cli.WeChatClient") as client_class,
            ):
                client_class.return_value.publish_draft.return_value = "draft-id"
                result = main([str(source)])

            self.assertEqual(result, 0)
            client_class.assert_called_once_with("appid", "secret")
            client_class.return_value.publish_draft.assert_called_once()
            arguments = client_class.return_value.publish_draft.call_args.kwargs
            self.assertEqual(arguments["title"], "标题")
            self.assertEqual(arguments["author"], "默认作者")
            self.assertEqual(arguments["thumb_media_id"], "existing-thumb")

    def test_missing_input_returns_failure(self) -> None:
        result = main(["missing.md", "--render-only"])
        self.assertEqual(result, 1)


if __name__ == "__main__":
    unittest.main()

