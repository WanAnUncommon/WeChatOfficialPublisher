from __future__ import annotations

import io
import json
import mimetypes
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests
from bs4 import BeautifulSoup
from PIL import Image, UnidentifiedImageError


TOKEN_URL = "https://api.weixin.qq.com/cgi-bin/token"
CONTENT_IMAGE_URL = "https://api.weixin.qq.com/cgi-bin/media/uploadimg"
MATERIAL_URL = "https://api.weixin.qq.com/cgi-bin/material/add_material"
DRAFT_URL = "https://api.weixin.qq.com/cgi-bin/draft/add"

CONTENT_IMAGE_MAX_BYTES = 1_000_000
COVER_IMAGE_MAX_BYTES = 2_000_000

CONTENT_IMAGE_MIMES = {"image/jpeg", "image/png"}
COVER_IMAGE_MIMES = CONTENT_IMAGE_MIMES | {"image/gif", "image/bmp"}

ERROR_MESSAGES = {
    40001: "access_token 无效或已过期",
    40007: "封面素材 media_id 无效",
    40014: "access_token 不合法",
    40164: "当前公网 IP 不在微信公众号后台的 IP 白名单中",
    41001: "请求缺少 access_token",
    42001: "access_token 已过期",
    45003: "文章标题超过微信限制",
    45004: "文章摘要超过微信限制",
}


class WeChatError(RuntimeError):
    """A user-facing WeChat request or validation error."""


@dataclass(frozen=True)
class ImageAsset:
    source: str
    filename: str
    mime_type: str
    data: bytes


def _truncate_utf8(value: str, max_bytes: int) -> str:
    encoded = value.encode("utf-8")
    if len(encoded) <= max_bytes:
        return value
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def _guess_mime(filename: str, data: bytes, response_mime: str = "") -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"BM"):
        return "image/bmp"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"

    candidate = response_mime.partition(";")[0].strip().lower()
    if candidate.startswith("image/"):
        return "image/jpeg" if candidate == "image/jpg" else candidate
    guessed, _ = mimetypes.guess_type(filename)
    if guessed:
        return "image/jpeg" if guessed == "image/jpg" else guessed
    return "application/octet-stream"


def _filename_for_url(url: str, mime_type: str) -> str:
    filename = Path(unquote(urlparse(url).path)).name
    if filename and Path(filename).suffix:
        return filename
    extension = mimetypes.guess_extension(mime_type) or ".jpg"
    return f"remote-image{extension}"


def _webp_has_transparency(image: Image.Image) -> bool:
    return image.mode in {"RGBA", "LA"} or (
        image.mode == "P" and "transparency" in image.info
    )


def _next_smaller_size(size: tuple[int, int]) -> tuple[int, int]:
    width, height = size
    smaller = (max(1, round(width * 0.85)), max(1, round(height * 0.85)))
    if smaller == size:
        return max(1, width - 1), max(1, height - 1)
    return smaller


def _convert_webp_for_wechat(asset: ImageAsset) -> ImageAsset:
    if asset.mime_type != "image/webp":
        return asset

    try:
        with Image.open(io.BytesIO(asset.data)) as image:
            image.seek(0)
            image.load()
            has_transparency = _webp_has_transparency(image)
            converted = image.convert("RGBA" if has_transparency else "RGB")

            while True:
                if has_transparency:
                    for colors in (256, 192, 128, 96, 64, 32):
                        candidate = io.BytesIO()
                        quantized = converted.quantize(
                            colors=colors,
                            method=Image.Quantize.FASTOCTREE,
                            dither=Image.Dither.FLOYDSTEINBERG,
                        )
                        quantized.save(candidate, format="PNG", optimize=True)
                        data = candidate.getvalue()
                        if len(data) <= CONTENT_IMAGE_MAX_BYTES:
                            return ImageAsset(
                                source=asset.source,
                                filename=f"{Path(asset.filename).stem}.png",
                                mime_type="image/png",
                                data=data,
                            )
                else:
                    for quality in (90, 85, 80, 75, 70, 60, 50, 40, 30, 20):
                        candidate = io.BytesIO()
                        converted.save(
                            candidate,
                            format="JPEG",
                            quality=quality,
                            optimize=True,
                            progressive=True,
                        )
                        data = candidate.getvalue()
                        if len(data) <= CONTENT_IMAGE_MAX_BYTES:
                            return ImageAsset(
                                source=asset.source,
                                filename=f"{Path(asset.filename).stem}.jpg",
                                mime_type="image/jpeg",
                                data=data,
                            )

                smaller_size = _next_smaller_size(converted.size)
                if smaller_size == converted.size:
                    break
                converted = converted.resize(smaller_size, Image.Resampling.LANCZOS)
    except (OSError, ValueError, UnidentifiedImageError) as exc:
        raise WeChatError(f"无法转换或压缩 WebP 图片：{asset.source}") from exc

    raise WeChatError(
        f"WebP 图片转换后仍超过 1 MB 微信限制：{asset.source}"
    )


def _compress_cover_for_wechat(asset: ImageAsset) -> ImageAsset:
    """Compress an oversized cover into a supported JPEG or PNG under 2 MB."""
    if len(asset.data) <= COVER_IMAGE_MAX_BYTES:
        return asset

    try:
        with Image.open(io.BytesIO(asset.data)) as image:
            # Static cover encodings keep transparent artwork when possible. Animated
            # formats use their first frame because WeChat cover material is static.
            image.seek(0)
            image.load()
            has_transparency = (
                image.mode in {"RGBA", "LA"}
                or (image.mode == "P" and "transparency" in image.info)
            )
            converted = image.convert("RGBA" if has_transparency else "RGB")

            while True:
                if has_transparency:
                    for colors in (256, 192, 128, 96, 64, 32):
                        candidate = io.BytesIO()
                        converted.quantize(
                            colors=colors,
                            method=Image.Quantize.FASTOCTREE,
                        ).save(candidate, format="PNG", optimize=True)
                        data = candidate.getvalue()
                        if len(data) <= COVER_IMAGE_MAX_BYTES:
                            return ImageAsset(
                                source=asset.source,
                                filename=f"{Path(asset.filename).stem}.png",
                                mime_type="image/png",
                                data=data,
                            )
                else:
                    for quality in (90, 85, 80, 75, 70, 60, 50, 40, 30, 20):
                        candidate = io.BytesIO()
                        converted.save(
                            candidate,
                            format="JPEG",
                            quality=quality,
                            optimize=True,
                            progressive=True,
                        )
                        data = candidate.getvalue()
                        if len(data) <= COVER_IMAGE_MAX_BYTES:
                            return ImageAsset(
                                source=asset.source,
                                filename=f"{Path(asset.filename).stem}.jpg",
                                mime_type="image/jpeg",
                                data=data,
                            )

                smaller_size = _next_smaller_size(converted.size)
                if smaller_size == converted.size:
                    break
                converted = converted.resize(smaller_size, Image.Resampling.LANCZOS)
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise WeChatError(f"无法压缩封面图片：{asset.source}") from exc

    raise WeChatError(f"封面图片压缩后仍超过 2 MB 微信限制：{asset.source}")


class WeChatClient:
    def __init__(
        self,
        appid: str,
        appsecret: str,
        *,
        timeout: float = 30,
        session: requests.Session | None = None,
    ) -> None:
        if not appid or not appsecret:
            raise ValueError("未配置 WECHAT_APPID 或 WECHAT_APPSECRET")
        self.appid = appid
        self.appsecret = appsecret
        self.timeout = timeout
        self.session = session or requests.Session()
        self._token: str | None = None
        self._token_expires_at = 0.0

    def _response_json(self, response: requests.Response, operation: str) -> dict:
        try:
            response.raise_for_status()
        except requests.RequestException as exc:
            raise WeChatError(f"{operation}失败：HTTP {response.status_code}") from exc
        try:
            data = response.json()
        except ValueError as exc:
            raise WeChatError(f"{operation}失败：微信返回了无法解析的响应") from exc
        if not isinstance(data, dict):
            raise WeChatError(f"{operation}失败：微信返回格式不正确")
        return data

    def _raise_api_error(self, data: dict, operation: str) -> None:
        code = int(data.get("errcode", 0) or 0)
        raw_message = str(data.get("errmsg", data))
        friendly = ERROR_MESSAGES.get(code, raw_message)
        raise WeChatError(f"{operation}失败：[{code}] {friendly}；原始信息：{raw_message}")

    def get_access_token(self) -> str:
        now = time.time()
        if self._token and self._token_expires_at > now + 60:
            return self._token

        response = self.session.get(
            TOKEN_URL,
            params={
                "grant_type": "client_credential",
                "appid": self.appid,
                "secret": self.appsecret,
            },
            timeout=self.timeout,
        )
        data = self._response_json(response, "获取 access_token")
        token = data.get("access_token")
        if not token:
            self._raise_api_error(data, "获取 access_token")
        self._token = str(token)
        self._token_expires_at = now + int(data.get("expires_in", 7200))
        return self._token

    def load_image(self, source: str, *, base_dir: Path) -> ImageAsset:
        source = source.strip()
        if not source:
            raise WeChatError("图片地址为空")

        image_path = Path(source).expanduser()
        parsed = None if image_path.is_absolute() else urlparse(source)
        if parsed and parsed.scheme in {"http", "https"}:
            try:
                response = self.session.get(source, timeout=self.timeout)
                response.raise_for_status()
            except requests.RequestException as exc:
                raise WeChatError(f"下载网络图片失败：{source}") from exc
            data = response.content
            response_mime = response.headers.get("Content-Type", "")
            preliminary_name = Path(unquote(parsed.path)).name or "remote-image"
            mime_type = _guess_mime(preliminary_name, data, response_mime)
            filename = _filename_for_url(source, mime_type)
        elif parsed and parsed.scheme:
            raise WeChatError(f"不支持的图片地址协议：{source}")
        else:
            if not image_path.is_absolute():
                image_path = base_dir / image_path
            image_path = image_path.resolve()
            if not image_path.is_file():
                raise WeChatError(f"找不到图片文件：{image_path}")
            try:
                data = image_path.read_bytes()
            except OSError as exc:
                raise WeChatError(f"无法读取图片文件：{image_path}") from exc
            filename = image_path.name
            mime_type = _guess_mime(filename, data)

        if not data:
            raise WeChatError(f"图片内容为空：{source}")
        return _convert_webp_for_wechat(
            ImageAsset(
                source=source,
                filename=filename,
                mime_type=mime_type,
                data=data,
            )
        )

    def _upload_content_image(self, token: str, asset: ImageAsset) -> str:
        if asset.mime_type not in CONTENT_IMAGE_MIMES:
            raise WeChatError(
                f"正文图片仅支持 JPG/PNG：{asset.source}（识别为 {asset.mime_type}）"
            )
        if len(asset.data) > CONTENT_IMAGE_MAX_BYTES:
            raise WeChatError(
                f"正文图片超过 1 MB 微信限制：{asset.source}（{len(asset.data)} 字节）"
            )

        response = self.session.post(
            CONTENT_IMAGE_URL,
            params={"access_token": token},
            files={
                "media": (
                    asset.filename,
                    io.BytesIO(asset.data),
                    asset.mime_type,
                )
            },
            timeout=self.timeout,
        )
        data = self._response_json(response, f"上传正文图片 {asset.filename}")
        url = data.get("url")
        if not url:
            self._raise_api_error(data, f"上传正文图片 {asset.filename}")
        return str(url)

    def _upload_cover(self, token: str, asset: ImageAsset) -> str:
        if asset.mime_type not in COVER_IMAGE_MIMES:
            raise WeChatError(
                f"封面图片仅支持 JPG/PNG/GIF/BMP：{asset.source}（识别为 {asset.mime_type}）"
            )
        asset = _compress_cover_for_wechat(asset)

        response = self.session.post(
            MATERIAL_URL,
            params={"access_token": token, "type": "image"},
            files={
                "media": (
                    asset.filename,
                    io.BytesIO(asset.data),
                    asset.mime_type,
                )
            },
            timeout=self.timeout,
        )
        data = self._response_json(response, f"上传封面图片 {asset.filename}")
        media_id = data.get("media_id")
        if not media_id:
            self._raise_api_error(data, f"上传封面图片 {asset.filename}")
        return str(media_id)

    def _process_content_images(
        self,
        token: str,
        content: str,
        *,
        base_dir: Path,
    ) -> tuple[str, ImageAsset | None]:
        soup = BeautifulSoup(content, "html.parser")
        first_asset: ImageAsset | None = None
        asset_cache: dict[str, ImageAsset] = {}
        url_cache: dict[str, str] = {}

        for image in soup.find_all("img"):
            source = str(image.get("src", "")).strip()
            if not source:
                raise WeChatError("正文中存在没有 src 的图片")
            asset = asset_cache.get(source)
            if asset is None:
                asset = self.load_image(source, base_dir=base_dir)
                asset_cache[source] = asset
            if first_asset is None:
                first_asset = asset
            wechat_url = url_cache.get(source)
            if wechat_url is None:
                wechat_url = self._upload_content_image(token, asset)
                url_cache[source] = wechat_url
            image["src"] = wechat_url
            image.attrs.pop("srcset", None)

        return str(soup), first_asset

    def publish_draft(
        self,
        *,
        title: str,
        content: str,
        base_dir: Path,
        author: str = "",
        digest: str = "",
        cover_source: str | None = None,
        thumb_media_id: str = "",
    ) -> str:
        if not title.strip():
            raise WeChatError("文章标题不能为空")

        token = self.get_access_token()
        content, first_asset = self._process_content_images(
            token, content, base_dir=base_dir
        )

        selected_thumb_media_id = thumb_media_id.strip()
        if cover_source:
            cover_asset = self.load_image(cover_source, base_dir=base_dir)
            selected_thumb_media_id = self._upload_cover(token, cover_asset)
        elif first_asset is not None:
            selected_thumb_media_id = self._upload_cover(token, first_asset)
        if not selected_thumb_media_id:
            raise WeChatError(
                "文章没有可用封面，请选择封面图片，或在公众号设置中填写备用封面素材 ID。"
            )

        article: dict[str, object] = {
            "article_type": "news",
            "title": _truncate_utf8(title.strip(), 64),
            "content": content,
            "thumb_media_id": selected_thumb_media_id,
            "need_open_comment": 1,
            "only_fans_can_comment": 0,
        }
        if author.strip():
            article["author"] = author.strip()[:16]
        if digest.strip():
            article["digest"] = digest.strip()[:100]

        response = self.session.post(
            DRAFT_URL,
            params={"access_token": token},
            data=json.dumps(
                {"articles": [article]}, ensure_ascii=False
            ).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=self.timeout,
        )
        data = self._response_json(response, "创建微信草稿")
        media_id = data.get("media_id")
        if not media_id:
            self._raise_api_error(data, "创建微信草稿")
        return str(media_id)
