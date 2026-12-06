from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from email.utils import formatdate
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote, unquote, urlsplit
from urllib.request import url2pathname

from bs4 import BeautifulSoup

if TYPE_CHECKING:
    from playwright.sync_api import APIRequestContext, BrowserType, Page

ORIGIN = "https://zhuanlan.zhihu.com"
WRITE_URL = f"{ORIGIN}/write"
WRITE_PAGE = re.compile(r"^https://zhuanlan\.zhihu\.com/write/?(?:[?#]|$)")
IMAGE_API = "https://api.zhihu.com/images"
IMAGE_LIMIT = 20 * 1024 * 1024
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
               ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp"}
OBJECT_KEY = re.compile(r"[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9]+)?")


class ZhihuError(RuntimeError):
    """可在桌面窗口直接展示的知乎操作错误。"""

    def __init__(self, message: str, *, draft_url: str = ""):
        super().__init__(message)
        self.draft_url = draft_url


@dataclass(frozen=True)
class ZhihuArticle:
    source: Path
    title: str
    body_html: str
    cover: str = ""


@dataclass(frozen=True)
class ZhihuDraft:
    url: str


def render_zhihu_body(fragment: str) -> BeautifulSoup:
    soup = BeautifulSoup(fragment, "html.parser")
    # 知乎的编辑器读取正文结构，代码语言和表格块需要单独标记。
    for element in soup.select("iframe, object, embed, form, input, button, link, meta, svg, script, style, template"):
        element.decompose()
    for tag in soup.find_all(True):
        tag.attrs = {key: value for key, value in tag.attrs.items()
                     if key in {"href", "src", "alt", "title", "class", "lang", "colspan", "rowspan", "start"}}
        if tag.name == "a" and str(tag.get("href", "")).lstrip().lower().startswith(
                ("javascript:", "vbscript:", "data:")
        ):
            tag.unwrap()
    for pre in soup.find_all("pre"):
        code = pre.find("code", recursive=False)
        if code:
            language = next((item[9:] for item in code.get("class", []) if item.startswith("language-")), "")
            if language:
                pre["lang"] = language
            code.attrs.pop("class", None)
    for table in soup.find_all("table"):
        rows = [row.extract() for row in table.find_all("tr") if row.find_parent("table") is table]
        body = soup.new_tag("tbody")
        body.extend(rows)
        table.clear()
        table.append(body)
        table.attrs.update({"data-draft-node": "block", "data-draft-type": "table",
                            "data-size": "normal", "data-row-style": "normal"})
    return soup


def _hosted_image(url: str) -> str | None:
    if url.startswith("//"):
        url = "https:" + url
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme == "https" and parsed.hostname and parsed.hostname.endswith(".zhimg.com"):
        return url
    return None


def _local_image(source: str, directory: Path) -> tuple[bytes, str]:
    if source.lower().startswith("file:"):
        parsed = urlsplit(source)
        network = f"//{parsed.netloc}" if parsed.netloc.lower() not in ("", "localhost") else ""
        source = url2pathname(network + parsed.path)
    else:
        source = unquote(source)
    path = directory / Path(source).expanduser()
    mime = IMAGE_TYPES.get(path.suffix.lower())
    if not mime:
        raise ZhihuError(f"知乎正文图片格式不受支持：{path}")
    try:
        with path.open("rb") as image:
            data = image.read(IMAGE_LIMIT + 1)
    except OSError as error:
        raise ZhihuError(f"无法读取知乎正文图片：{path}") from error
    if not data or len(data) > IMAGE_LIMIT:
        raise ZhihuError(f"知乎正文图片为空或超过 20 MB：{path}")
    return data, mime


def _embedded_image(source: str) -> tuple[bytes, str]:
    header, separator, encoded = source.partition(",")
    mime, _, encoding = header[5:].lower().partition(";")
    if not separator or encoding != "base64" or mime not in IMAGE_TYPES.values():
        raise ZhihuError("知乎正文内嵌图片需要使用受支持的 Base64 图片格式。")
    if len(encoded) > 4 * ((IMAGE_LIMIT + 2) // 3):
        raise ZhihuError("知乎正文内嵌图片超过 20 MB。")
    try:
        data = base64.b64decode(encoded, validate=True)
    except binascii.Error as error:
        raise ZhihuError("知乎正文内嵌图片的 Base64 编码无效。") from error
    if not data or len(data) > IMAGE_LIMIT:
        raise ZhihuError("知乎正文内嵌图片为空或超过 20 MB。")
    return data, mime


def _browser_request(page: Page, endpoint: str, method: str, data: dict | None = None, *, form: bool = False) -> dict:
    # 由知乎页面发起同源请求，登录信息保留在浏览器中。
    return page.evaluate("""async ({endpoint, method, data, form}) => {
        const response = await fetch(endpoint, {
            method,
            credentials: 'same-origin',
            redirect: 'error',
            signal: AbortSignal.timeout(20000),
            headers: {
                'Content-Type': form ? 'application/x-www-form-urlencoded' : 'application/json',
                'X-Requested-With': 'fetch',
            },
            body: data === null ? undefined : (form ? new URLSearchParams(data) : JSON.stringify(data)),
        });
        const text = await response.text();
        let payload = null;
        try {
            payload = JSON.parse(text, (key, value, context) => {
                // 大于 JS 安全整数范围的草稿编号必须按原始字符串读取。
                if (key === 'id' && typeof value === 'number') {
                    return context?.source ?? (Number.isSafeInteger(value) ? String(value) : null);
                }
                return value;
            });
        } catch {
        }
        return {status: response.status, ok: response.ok, payload, empty: !text.trim()};
    }""", {"endpoint": endpoint, "method": method, "data": data, "form": form})


def _upload_remote(page: Page, source: str) -> str:
    url = f"https:{source}" if source.startswith("//") else source
    response = _browser_request(page, "/api/uploaded_images", "POST", {"url": url, "source": "article"}, form=True)
    payload = response["payload"]
    result = _hosted_image(str(payload.get("src", ""))) if isinstance(payload, dict) else None
    if not response["ok"] or not result:
        raise ZhihuError("知乎未返回有效的图片地址。")
    return result


def _image_json(request: APIRequestContext, url: str, data: dict | None = None) -> dict:
    params = {"timeout": 12_000, "max_redirects": 0}
    response = request.get(url, **params) if data is None else request.post(url, data=data, **params)
    try:
        if not response.ok:
            raise ZhihuError(f"知乎图片请求失败（HTTP {response.status}）。")
        payload = response.json()
    except ValueError as error:
        raise ZhihuError("知乎图片接口返回了无法解析的确认。") from error
    finally:
        response.dispose()
    if not isinstance(payload, dict):
        raise ZhihuError("知乎图片接口返回格式异常。")
    return payload


def _put_image(request: APIRequestContext, object_key: str, token: dict, data: bytes, mime: str) -> None:
    if not all(isinstance(token.get(name), str) and token[name]
               for name in ("access_id", "access_key", "access_token")):
        raise ZhihuError("知乎未提供可用的图片上传凭证。")
    date = formatdate(usegmt=True)
    headers = {
        "x-oss-date": date,
        "x-oss-security-token": token["access_token"],
        "x-oss-user-agent": "aliyun-sdk-js/6.8.0",
    }
    # 知乎分配的临时凭证只用于此次图片对象上传。
    canonical = "".join(f"{name}:{value}\n" for name, value in sorted(headers.items()))
    message = f"PUT\n\n{mime}\n{date}\n{canonical}/zhihu-pics/{object_key}"
    signature = hmac.new(token["access_key"].encode(), message.encode(), hashlib.sha1).digest()
    headers.update({
        "Content-Type": mime,
        "Authorization": f"OSS {token['access_id']}:{base64.b64encode(signature).decode('ascii')}",
        "Origin": ORIGIN,
        "Referer": f"{ORIGIN}/",
    })
    response = request.put(f"https://zhihu-pics-upload.zhimg.com/{object_key}",
                           headers=headers, data=data, timeout=30_000, max_redirects=0)
    try:
        if not response.ok:
            raise ZhihuError(f"知乎图片上传失败（HTTP {response.status}）。")
    finally:
        response.dispose()


def _upload_local(request: APIRequestContext, data: bytes, mime: str) -> str:
    payload = _image_json(request, IMAGE_API, {
        "image_hash": hashlib.md5(data, usedforsecurity=False).hexdigest(), "source": "article",
    })
    upload = payload.get("upload_file")
    if not isinstance(upload, dict):
        raise ZhihuError("知乎未返回图片上传信息。")
    key = str(upload.get("object_key", ""))
    if str(upload.get("state")) == "1":
        image_id = str(upload.get("image_id", ""))
        if not image_id:
            raise ZhihuError("知乎未返回已上传图片的编号。")
        # 知乎可能已保存同一份图片，查询确认后的对象名供正文引用。
        for attempt in range(8):
            image = _image_json(request, f"{IMAGE_API}/{quote(image_id, safe='')}")
            key = str(image.get("original_hash", ""))
            if OBJECT_KEY.fullmatch(key):
                return f"https://pic4.zhimg.com/{key}"
            if attempt < 7:
                time.sleep(1)
        raise ZhihuError("等待知乎处理图片超时。")
    token = payload.get("upload_token")
    if not OBJECT_KEY.fullmatch(key) or not isinstance(token, dict):
        raise ZhihuError("知乎返回的图片上传信息不完整。")
    _put_image(request, key, token, data, mime)
    if mime == "image/gif" and not key.lower().endswith(".gif"):
        key += ".gif"
    return f"https://pic4.zhimg.com/{key}"


def _upload_image(page: Page, source: str, directory: Path) -> str:
    hosted = _hosted_image(source)
    if hosted:
        return hosted
    if source.lower().startswith(("https://", "http://", "//")):
        return _upload_remote(page, source)
    if source.lower().startswith("data:"):
        data, mime = _embedded_image(source)
    else:
        data, mime = _local_image(source, directory)
    return _upload_local(page.context.request, data, mime)


def _prepare_images(page: Page, fragment: BeautifulSoup, directory: Path, status: Callable[[str], None],*, cover: str = "") -> str:
    from playwright.sync_api import Error

    uploaded: dict[str, str] = {}
    images = fragment.find_all("img")
    for index, image in enumerate(images, 1):
        source = str(image.get("src", "")).strip()
        label = source if len(source) <= 150 else f"{source[:147]}…"
        if source.lower().startswith("data:"):
            label = "内嵌图片"
        if not source:
            raise ZhihuError(f"第 {index} 张知乎正文图片缺少地址。")
        try:
            if source not in uploaded:
                status(f"正在处理知乎正文图片 {index}/{len(images)}…")
                uploaded[source] = _upload_image(page, source, directory)
        except Error as error:
            raise ZhihuError(f"知乎正文图片上传请求失败：{label}") from error
        except (ValueError, ZhihuError) as error:
            raise ZhihuError(f"第 {index} 张知乎正文图片处理失败（{label}）：{error}") from error
        image["src"] = uploaded[source]
        if image.find_parent("figure") is None:
            # 独立图片用块级节点，行内图片保留与周围文字的顺序。
            parent = image.parent
            if parent and parent.name == "p" and len(parent.find_all(recursive=False)) == 1 and not parent.get_text(
                    strip=True):
                parent.name = "figure"
            elif image.find_parent(["p", "a", "code", "em", "strong"]) is None:
                image.wrap(fragment.new_tag("figure"))

    # 正文和题图使用同一个来源时，直接复用已上传的地址。
    if not cover or cover in uploaded:
        return uploaded.get(cover, "")
    status("正在处理知乎题图…")
    try:
        return _upload_image(page, cover, directory)
    except Error as error:
        raise ZhihuError("知乎题图上传请求失败。") from error
    except (ValueError, ZhihuError) as error:
        raise ZhihuError(f"知乎题图处理失败：{error}") from error


def _open_browser(chromium: BrowserType):
    from playwright.sync_api import Error

    profile = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "WeChatOfficialPublisher" / "zhihu-browser"
    for channel in ("chrome", "msedge"):
        try:
            return chromium.launch_persistent_context(profile / channel, channel=channel, headless=False,
                                                      timeout=15_000)
        except Error as error:
            if "Executable doesn't exist" not in str(error):
                raise ZhihuError("无法打开知乎专用浏览器，请关闭已打开的专用窗口后重试。") from error
    raise ZhihuError("找不到 Microsoft Edge 或 Google Chrome，请安装其中一个后重试。")


def _has_cover(response: dict, cover_url: str) -> bool:
    payload = response["payload"]
    if not response["ok"] or not isinstance(payload, dict) or payload.get("error"):
        return False
    # 知乎可能在回执中换用另一个图片 CDN 域名。
    for key in ("titleImage", "title_image", "title_image_url"):
        value = payload.get(key)
        hosted = _hosted_image(value) if isinstance(value, str) else None
        if hosted and urlsplit(hosted).path == urlsplit(cover_url).path:
            return True
    return False


def _save_draft(page: Page, title: str, content: str, status: Callable[[str], None],*, cover_url: str = "") -> ZhihuDraft:
    from playwright.sync_api import Error

    status("正在创建知乎专栏草稿…")
    try:
        created = _browser_request(page, "/api/articles/drafts", "POST",
                                   {"title": title, "content": "", "delta_time": 0})
    except Error as error:
        raise ZhihuError("未收到知乎的建稿确认，请先到知乎草稿箱核对再重试。",draft_url="https://www.zhihu.com/creator/manage/creation/article") from error
    if not created["ok"]:
        raise ZhihuError(f"知乎创建草稿失败（HTTP {created['status']}），请检查登录状态后再试。")
    payload = created["payload"]
    draft_id = str(payload.get("id", "")) if isinstance(payload, dict) and not payload.get("error") else ""
    if not re.fullmatch(r"[1-9][0-9]*", draft_id):
        raise ZhihuError("知乎未返回草稿编号，请先到知乎草稿箱核对再重试。",draft_url="https://www.zhihu.com/creator/manage/creation/article")
    url = f"{ORIGIN}/p/{draft_id}/edit"
    endpoint = f"/api/articles/{draft_id}/draft"

    status("正在写入知乎草稿正文…")
    try:
        updated = _browser_request(page, endpoint, "PATCH",{"title": title, "content": content})
    except Error as error:
        raise ZhihuError(f"已创建知乎草稿，但正文保存结果未知。请先打开草稿核对：{url}", draft_url=url) from error
    returned = updated["payload"]
    if not updated["ok"] or (isinstance(returned, dict) and returned.get("error")):
        raise ZhihuError(f"已创建知乎草稿，但正文写入失败（HTTP {updated['status']}）。草稿地址：{url}", draft_url=url)
    if not updated["empty"] and not isinstance(returned, dict):
        raise ZhihuError(f"知乎返回了无法识别的正文保存确认。请先打开草稿核对：{url}", draft_url=url)
    if cover_url:
        status("正在保存知乎草稿题图…")
        try:
            cover_saved = _browser_request(page, endpoint, "PATCH", {
                "titleImage": cover_url, "isTitleImageFullScreen": False, "delta_time": 30,
            })
            saved_payload = cover_saved["payload"]
            if not cover_saved["ok"] or (isinstance(saved_payload, dict) and saved_payload.get("error")):
                raise ZhihuError(f"知乎草稿正文已保存，但题图写入失败（HTTP {cover_saved['status']}）。草稿地址：{url}",draft_url=url)
            # 写入响应未返回题图时，尝试回读草稿以确认保存结果。
            if not _has_cover(cover_saved, cover_url):
                cover_saved = _browser_request(page, endpoint, "GET")
            if not _has_cover(cover_saved, cover_url):
                raise ZhihuError(f"知乎草稿正文已保存，但未能确认题图。请打开草稿核对：{url}", draft_url=url)
        except Error as error:
            raise ZhihuError(f"知乎草稿正文已保存，但题图保存结果未知。请打开草稿核对：{url}", draft_url=url) from error
    return ZhihuDraft(url)


def save_zhihu_draft(article: ZhihuArticle, status: Callable[[str], None]) -> ZhihuDraft:
    try:
        from playwright.sync_api import Error, TimeoutError, sync_playwright
    except ImportError as error:
        raise ZhihuError("当前 Python 环境无法加载 Playwright，请按 README 检查项目依赖。") from error

    fragment = render_zhihu_body(article.body_html)
    if not fragment.get_text(strip=True) and not fragment.find("img", src=True):
        raise ZhihuError("知乎草稿正文不能为空。")
    try:
        with sync_playwright() as playwright:
            browser = _open_browser(playwright.chromium)
            try:
                page = browser.pages[0] if browser.pages else browser.new_page()
                page.goto(WRITE_URL, wait_until="domcontentloaded", timeout=25_000)
                if not WRITE_PAGE.match(page.url):
                    status("请在打开的浏览器中登录知乎，登录后会自动继续。")
                    try:
                        page.wait_for_url(WRITE_PAGE, timeout=180_000)
                    except TimeoutError as error:
                        raise ZhihuError("等待知乎登录超时，请重新点击保存。") from error
                cover_url = _prepare_images(page, fragment, article.source.parent, status, cover=article.cover)
                return _save_draft(page, article.title, str(fragment), status, cover_url=cover_url)
            finally:
                browser.close()
    except Error as error:
        raise ZhihuError("无法访问知乎写文章页面，请检查网络、浏览器及登录状态。") from error
