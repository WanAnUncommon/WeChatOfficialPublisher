from __future__ import annotations

import base64
import io
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import markdown
import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageOps

from .csdn import (
    CsdnArticle, CsdnError, _image_key, _image_path, _image_spans, _local_images, _prepare_images,
    _replace_image_spans,
)

from .browser import DATA_DIR, browser_tab

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page


class WebDraftError(RuntimeError):
    """可在桌面窗口直接展示的草稿操作错误。"""


class RemoteImageError(WebDraftError):
    """网络图片未能下载或解码，调用方可以继续保存草稿。"""


@dataclass(frozen=True)
class WebDraftArticle(CsdnArticle):
    cover: str = ""
    digest: str = ""


@dataclass(frozen=True)
class WebDraft:
    url: str
    image_warnings: tuple[str, ...] = ()


@contextmanager
def draft_browser(
    platform: str, profile_name: str, editor_url: str,
    status: Callable[[str], None], *, restore_session: bool = False, keep_open: bool = False,
) -> Iterator[Page]:
    try:
        from playwright.sync_api import Error
    except ImportError as error:
        raise WebDraftError("当前 Python 环境无法加载 Playwright，请按 README 安装依赖。") from error

    profile = DATA_DIR / profile_name

    def launch(chromium):
        for channel in ("chrome", "msedge"):
            try:
                return chromium.launch_persistent_context(
                    profile / channel, channel=channel, headless=False, timeout=15_000,
                    args=["--restore-last-session"] if restore_session else [],
                )
            except Error as error:
                if "Executable doesn't exist" not in str(error):
                    raise WebDraftError(f"无法打开{platform}专用浏览器，请关闭已有专用窗口后重试。") from error
        raise WebDraftError("找不到 Google Chrome 或 Microsoft Edge。")

    try:
        with browser_tab(profile_name, launch, keep_open=keep_open) as page:
            page.set_default_timeout(10_000)
            status(f"正在检查{platform}登录状态…")
            page.goto(editor_url, wait_until="domcontentloaded", timeout=30_000)
            yield page
    except Error as error:
        raise WebDraftError(f"{platform}编辑器操作中断，请检查登录状态及网页提示后重试。") from error


def local_body(
    article: WebDraftArticle, upload: Callable[[Path], str], status: Callable[[str], None], platform: str,
    *, warnings: list[str] | None = None,
) -> str:
    # 沿用 Markdown 图片地址的解析与替换，只替换正文中实际渲染的本地图片。
    if warnings is None:
        spans, paths = _prepare_images(article, platform=platform)
    else:
        sources = _local_images(article.body)
        spans = _image_spans(article.body, sources)
        located = dict.fromkeys(key for _, _, key in spans)
        for source in sorted(sources - located.keys()):
            warnings.append(f"无法定位 Markdown 图片地址，已保留原地址：{source}")
        paths = {}
        for source in located:
            try:
                paths[source] = _image_path(article.source.parent, source, label=f"{platform}正文图片")
            except CsdnError as error:
                warnings.append(f"正文图片保留原地址。{error}")

    uploaded: dict[Path, str | None] = {}
    urls = {}
    for source, path in paths.items():
        if path not in uploaded:
            status(f"正在上传{platform}正文图片：{path.name}")
            try:
                uploaded[path] = upload(path)
            except WebDraftError as error:
                if warnings is None:
                    raise
                warnings.append(f"正文图片保留原地址：{path.name}。{error}")
                uploaded[path] = None
        if uploaded[path] is not None:
            urls[source] = uploaded[path]
    replacements = [span for span in spans if span[2] in urls]
    return _replace_image_spans(article.body, replacements, urls)


def cover_file(article: WebDraftArticle, platform: str, warnings: list[str]) -> Path | dict | None:
    source = article.cover
    if not source:
        return None
    if not source.lower().startswith(("http://", "https://", "//")):
        return _image_path(article.source.parent, _image_key(source), label=f"{platform}封面")
    try:
        return remote_image(source)
    except RemoteImageError as error:
        warnings.append(f"封面未上传。{error}")
        return None


def download_image(source: str, *, limit_mb: int = 5) -> bytes:
    if source.startswith("//"):
        source = "https:" + source
    # 保留原始地址的编码和查询参数。有些图床允许直接访问，但会拒绝带 Referer 的请求。
    headers = {"Accept": "image/*,*/*;q=0.8"}
    try:
        origin = urlsplit(source)
        if not origin.hostname or origin.scheme not in {"http", "https"}:
            raise ValueError
    except ValueError as error:
        raise RemoteImageError("网络图片地址无效。") from error
    # 错误提示保留图片路径供定位，省略可能含访问令牌的查询参数。
    label = f"{origin.hostname}{origin.path}"
    for attempt in range(2):
        try:
            with requests.get(source, stream=True, timeout=(4, 8), headers=headers) as response:
                response.raise_for_status()
                data = bytearray()
                for chunk in response.iter_content(65536):
                    data.extend(chunk)
                    if len(data) > limit_mb * 1024 * 1024:
                        raise RemoteImageError(f"网络图片超过 {limit_mb} MB：{label}")
                return bytes(data)
        except requests.HTTPError as error:
            code = error.response.status_code
            if attempt == 0 and code in {403, 408, 500, 502, 503, 504}:
                if code == 403:
                    headers["Referer"] = f"{origin.scheme}://{origin.hostname}/"
                continue
            raise RemoteImageError(f"图片源站返回 HTTP {code}：{label}") from error
        except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError) as error:
            if attempt == 0 and not isinstance(error, requests.exceptions.SSLError):
                continue
            # 流式读取超时时，Requests 可能把底层 ReadTimeoutError 包装成 ConnectionError。
            read_timeout = error.args and isinstance(error.args[0], requests.packages.urllib3.exceptions.ReadTimeoutError)
            reason = "连接或读取超时" if isinstance(error, requests.Timeout) or read_timeout else "连接或读取失败"
            raise RemoteImageError(f"网络图片{reason}：{label}") from error
        except requests.RequestException as error:
            raise RemoteImageError(f"网络图片请求失败（{type(error).__name__}）：{label}") from error


def remote_image(source: str) -> dict:
    data = download_image(source)
    try:
        with Image.open(io.BytesIO(data)) as image:
            format_name = image.format
            image.verify()
        mime, suffix = {"JPEG": ("image/jpeg", "jpg"), "PNG": ("image/png", "png"),
                        "GIF": ("image/gif", "gif"), "WEBP": ("image/webp", "webp"),
                        "BMP": ("image/bmp", "bmp")}[format_name]
    except (OSError, ValueError, KeyError, Image.DecompressionBombError) as error:
        label = source.split("?", 1)[0].split("#", 1)[0]
        raise RemoteImageError(f"源站返回的内容无效或图片格式不受支持：{label}") from error
    return {"name": f"image.{suffix}", "mimeType": mime, "buffer": data}


def remote_body(
    article: WebDraftArticle, body: str, upload: Callable[[dict], str], status: Callable[[str], None],
    warnings: list[str], *, platform: str = "掘金", keep_original_on_failure: bool = False,
    allow_missing_cover: bool = False,
) -> tuple[str, Path | dict | None]:
    # 使用原始 URL（包括百分号编码和查询参数）下载外链图片。
    rendered = markdown.markdown(article.body, extensions=["extra", "sane_lists"], output_format="html5")
    sources = {_image_key(str(img["src"])): str(img["src"])
               for img in BeautifulSoup(rendered, "html.parser").select("img[src]")
               if str(img["src"]).lower().startswith(("https://", "http://", "//"))}
    spans = _image_spans(body, set(sources))
    # 只缓存兼作封面的下载结果，其余图片上传后即可释放。
    cover_source = "https:" + article.cover if article.cover.startswith("//") else article.cover
    shared_cover = None
    shared_cover_attempted = False
    attempted = set()
    urls: dict[str, str] = {}
    for _, _, key in spans:
        if key in attempted:
            continue
        attempted.add(key)
        source = sources[key]
        shared = ("https:" + source if source.startswith("//") else source) == cover_source
        shared_cover_attempted |= shared
        status(f"正在转存{platform}外链图片…")
        try:
            image = remote_image(source)
        except RemoteImageError as error:
            warnings.append(f"正文图片保留原链接。{error}")
            if shared:
                warnings.append("封面与该正文图片相同，封面未上传。")
            continue
        if shared:
            shared_cover = image
        try:
            urls[key] = upload(image)
        except WebDraftError as error:
            if not keep_original_on_failure:
                raise
            label = source.split("?", 1)[0].split("#", 1)[0]
            warnings.append(f"正文图片保留原链接：{label}。{error}")
    for key in sorted(set(sources) - attempted):
        label = sources[key].split("?", 1)[0].split("#", 1)[0]
        warnings.append(f"无法定位 Markdown 图片地址，已保留原链接：{label}")
    replacements = [span for span in spans if span[2] in urls]
    try:
        cover = shared_cover if shared_cover_attempted else cover_file(article, platform, warnings)
    except CsdnError as error:
        if not allow_missing_cover:
            raise
        warnings.append(f"{platform}封面未上传。{error}")
        cover = None
    return _replace_image_spans(body, replacements, urls), cover


def compatible_image(file: Path | dict, platform: str, *, force_jpeg: bool = False) -> dict:
    # 将实际字节重新编码为 PNG 或 JPEG，同时统一文件名、MIME 与内容。
    try:
        data = file.read_bytes() if isinstance(file, Path) else file["buffer"]
        with Image.open(io.BytesIO(data)) as original:
            image = ImageOps.exif_transpose(original)
            image.load()
            output = io.BytesIO()
            if not force_jpeg and ("A" in image.getbands() or "transparency" in image.info):
                image.convert("RGBA").save(output, format="PNG", optimize=True)
                if output.tell() < 5 * 1024 * 1024:
                    return {"name": "image.png", "mimeType": "image/png", "buffer": output.getvalue()}
            rgba = image.convert("RGBA")
            rgb = Image.new("RGB", rgba.size, "white")
            rgb.paste(rgba, mask=rgba.getchannel("A"))
            for _ in range(8):
                output = io.BytesIO()
                rgb.save(output, format="JPEG", quality=90, optimize=True)
                if output.tell() < 5 * 1024 * 1024:
                    return {"name": "image.jpg", "mimeType": "image/jpeg", "buffer": output.getvalue()}
                rgb.thumbnail((max(1, int(rgb.width * 0.8)), max(1, int(rgb.height * 0.8))))
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise WebDraftError(f"无法转换{platform}图片。") from error
    raise WebDraftError(f"{platform}图片转换后仍超过 5 MB。")


def fill_title(control: Locator, title: str, platform: str) -> None:
    length = control.get_attribute("maxlength")
    if length and length.isdecimal() and len(title.encode("utf-16-le")) // 2 > int(length):
        raise WebDraftError(f"{platform}标题超过编辑器允许的长度（{length}）。")
    control.fill(title)
    if control.input_value() != title:
        raise WebDraftError(f"{platform}编辑器未完整接收标题。")


def read_codemirror(editor: Locator) -> str:
    return editor.evaluate("(element) => element.CodeMirror.getValue()")


def write_codemirror(editor: Locator, body: str) -> None:
    # 使用编辑器的变更事件，让页面同步预览和保存所需的文章状态。
    editor.evaluate("(element, body) => element.CodeMirror.setValue(body)", body)


def paste_image(editor: Locator, file: Path | dict) -> None:
    if isinstance(file, Path):
        mime = {
            ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
            ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
        }[file.suffix.lower()]
        name, data = file.name, file.read_bytes()
    else:
        name, mime, data = file["name"], file["mimeType"], file["buffer"]
    # 通过编辑器的粘贴上传入口传入文件，系统剪贴板保持可用。
    editor.evaluate("""(element, {name, mime, data}) => {
        const transfer = new DataTransfer();
        const bytes = Uint8Array.from(atob(data), char => char.charCodeAt(0));
        transfer.items.add(new File([bytes], name, {type: mime}));
        element.dispatchEvent(new ClipboardEvent('paste', {clipboardData: transfer, bubbles: true, cancelable: true}));
    }""", {"name": name, "mime": mime, "data": base64.b64encode(data).decode("ascii")})


def inserted_image(
    page: Page, read: Callable[[], str], path: Path | dict, platform: str,
    *, matches: Callable[[str, str], bool] | None = None,
) -> str:
    for _ in range(80):
        rendered = markdown.markdown(read(), extensions=["extra", "sane_lists"], output_format="html5")
        for image in BeautifulSoup(rendered, "html.parser").select("img[src]"):
            url = str(image["src"])
            if matches is not None:
                if url.startswith("//"):
                    url = "https:" + url
                if not matches(url, str(image.get("alt", ""))):
                    continue
            if urlsplit(url).scheme in ("http", "https"):
                # 对 Markdown 目标中的空格及括号编码，兼容行内和引用式图片。
                return url.replace(" ", "%20").replace("(", "%28").replace(")", "%29")
        page.wait_for_timeout(400)
    name = path.name if isinstance(path, Path) else path["name"]
    raise WebDraftError(f"{platform}未返回正文图片的地址：{name}")
