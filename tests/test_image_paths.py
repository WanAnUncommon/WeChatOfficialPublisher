import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from PIL import Image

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

    def test_converts_opaque_webp_to_jpeg_without_a_temporary_file(self) -> None:
        client = WeChatClient("appid", "secret", session=Mock())

        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory)
            image_path = directory / "image.webp"
            Image.new("RGB", (2, 2), "red").save(image_path, format="WEBP")

            asset = client.load_image("image.webp", base_dir=directory)
            remaining_files = list(directory.iterdir())

        self.assertEqual(asset.source, "image.webp")
        self.assertEqual(asset.filename, "image.jpg")
        self.assertEqual(asset.mime_type, "image/jpeg")
        self.assertTrue(asset.data.startswith(b"\xff\xd8\xff"))
        self.assertLessEqual(len(asset.data), 1_000_000)
        self.assertEqual(remaining_files, [image_path])

    def test_preserves_webp_transparency_with_png(self) -> None:
        client = WeChatClient("appid", "secret", session=Mock())

        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory)
            image_path = directory / "transparent.webp"
            Image.new("RGBA", (2, 2), (255, 0, 0, 128)).save(
                image_path, format="WEBP", lossless=True
            )

            asset = client.load_image("transparent.webp", base_dir=directory)

        self.assertEqual(asset.filename, "transparent.png")
        self.assertEqual(asset.mime_type, "image/png")
        self.assertTrue(asset.data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertLessEqual(len(asset.data), 1_000_000)


if __name__ == "__main__":
    unittest.main()
