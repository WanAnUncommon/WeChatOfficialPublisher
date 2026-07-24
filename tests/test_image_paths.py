import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from wechat_publisher.wechat import WeChatClient


class ImagePathTests(unittest.TestCase):
    def test_loads_absolute_windows_path_as_local_file(self) -> None:
        client = WeChatClient("appid", "secret", session=Mock())

        with tempfile.TemporaryDirectory() as temporary_directory:
            image_path = Path(temporary_directory).resolve() / "image.png"
            image_path.write_bytes(b"\x89PNG\r\n\x1a\nsmall")
            asset = client.load_image(str(image_path), base_dir=Path.cwd())

        self.assertEqual(asset.source, str(image_path))
        self.assertEqual(asset.mime_type, "image/png")

    def test_image_signature_takes_priority_over_wrong_extension(self) -> None:
        client = WeChatClient("appid", "secret", session=Mock())

        with tempfile.TemporaryDirectory() as temporary_directory:
            image_path = Path(temporary_directory) / "wrong.jpg"
            image_path.write_bytes(b"\x89PNG\r\n\x1a\nsmall")
            asset = client.load_image(str(image_path), base_dir=Path.cwd())

        self.assertEqual(asset.mime_type, "image/png")


if __name__ == "__main__":
    unittest.main()
