import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from wechat_publisher.wechat import WeChatClient, WeChatError


def response(data: dict, *, content: bytes = b"", content_type: str = "") -> Mock:
    mocked = Mock()
    mocked.status_code = 200
    mocked.json.return_value = data
    mocked.content = content
    mocked.headers = {"Content-Type": content_type}
    mocked.raise_for_status.return_value = None
    return mocked


class WeChatClientTests(unittest.TestCase):
    def test_publishes_local_image_and_uses_it_as_cover(self) -> None:
        session = Mock()
        session.get.return_value = response(
            {"access_token": "token", "expires_in": 7200}
        )
        session.post.side_effect = [
            response({"url": "https://mmbiz.qpic.cn/content.png"}),
            response({"media_id": "cover-media"}),
            response({"media_id": "draft-media"}),
        ]
        client = WeChatClient("appid", "secret", session=session)

        with tempfile.TemporaryDirectory() as temporary_directory:
            base_dir = Path(temporary_directory)
            (base_dir / "image.png").write_bytes(b"\x89PNG\r\n\x1a\nsmall")
            media_id = client.publish_draft(
                title="标题",
                content='<p>正文</p><img src="image.png"/>',
                base_dir=base_dir,
                digest="摘要",
            )

        self.assertEqual(media_id, "draft-media")
        self.assertEqual(session.post.call_count, 3)
        draft_call = session.post.call_args_list[-1]
        payload = json.loads(draft_call.kwargs["data"].decode("utf-8"))
        article = payload["articles"][0]
        self.assertEqual(article["thumb_media_id"], "cover-media")
        self.assertIn("https://mmbiz.qpic.cn/content.png", article["content"])

    def test_existing_thumb_allows_text_only_article(self) -> None:
        session = Mock()
        session.get.return_value = response({"access_token": "token"})
        session.post.return_value = response({"media_id": "draft-media"})
        client = WeChatClient("appid", "secret", session=session)

        media_id = client.publish_draft(
            title="标题",
            content="<p>正文</p>",
            base_dir=Path.cwd(),
            thumb_media_id="existing-thumb",
        )

        self.assertEqual(media_id, "draft-media")
        self.assertEqual(session.post.call_count, 1)

    def test_submits_content_longer_than_twenty_thousand_characters(self) -> None:
        session = Mock()
        session.get.return_value = response({"access_token": "token"})
        session.post.return_value = response({"media_id": "draft-media"})
        client = WeChatClient("appid", "secret", session=session)
        content = f"<p>{'正文' * 10_001}</p>"

        media_id = client.publish_draft(
            title="标题",
            content=content,
            base_dir=Path.cwd(),
            thumb_media_id="existing-thumb",
        )

        self.assertEqual(media_id, "draft-media")
        payload = json.loads(session.post.call_args.kwargs["data"].decode("utf-8"))
        self.assertEqual(payload["articles"][0]["content"], content)

    def test_text_only_article_without_cover_is_rejected(self) -> None:
        session = Mock()
        session.get.return_value = response({"access_token": "token"})
        client = WeChatClient("appid", "secret", session=session)

        with self.assertRaisesRegex(WeChatError, "没有可用封面"):
            client.publish_draft(
                title="标题",
                content="<p>正文</p>",
                base_dir=Path.cwd(),
            )
        session.post.assert_not_called()

    def test_token_error_has_friendly_ip_whitelist_message(self) -> None:
        session = Mock()
        session.get.return_value = response(
            {"errcode": 40164, "errmsg": "invalid ip"}
        )
        client = WeChatClient("appid", "secret", session=session)

        with self.assertRaisesRegex(WeChatError, "IP 白名单"):
            client.get_access_token()


if __name__ == "__main__":
    unittest.main()
