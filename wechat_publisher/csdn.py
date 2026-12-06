from __future__ import annotations

import html
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit
from urllib.request import url2pathname

import markdown
from bs4 import BeautifulSoup

if TYPE_CHECKING:
    from playwright.sync_api import BrowserType, Page, Response, Route

EDITOR_URL = "https://editor.csdn.net/md/"
EDITOR_PAGE = re.compile(r"^https://editor\.csdn\.net/md(?:[/#?]|$)")
LOGIN_URL = "https://passport.csdn.net/account/login?" + urlencode({"from": EDITOR_URL})
EDITOR_BODY = ".editor__inner[contenteditable]"
SAVE_URL = re.compile(r"^https://bizapi\.csdn\.net/blog-console-api/v\d+/mdeditor/saveArticle(?:\?.*)?$")
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}
IMAGE_LIMIT = 5 * 1024 * 1024
EDITOR_TEXT_LIMIT = 250_000
_EDITOR_LINE_BREAK = re.compile(r"\r[\n\u0085]?|[\u2424\u2028\u0085]")
_IMAGE_PENDING = re.compile(r"\[外链图片转存中\.\.\.\(img-[a-zA-Z0-9]+-[0-9]+\)\]")
_IMAGE_TRANSFER_FAILED = "![外链图片转存失败,源站可能有防盗链机制,建议将图片保存下来直接上传]"

# 只在 Markdown 源文本中替换图片地址，代码示例和文章的其他排版保持原样。
_CODE = re.compile(
    r"^ {0,3}(?P<fence>~{3,}|`{3,})[^\n]*\n"
    r"[\s\S]*?(?:^ {0,3}(?P=fence)[~`]*[ \t]*(?:\n|$)|\Z)"
    r"|<!--[\s\S]*?(?:-->|\Z)|<(?P<tag>pre|code)\b[^>]*>[\s\S]*?</(?P=tag)\s*>"
    r"|(?<![\\`])(?P<ticks>`+)(?!`)[\s\S]*?(?<!`)(?P=ticks)(?!`)",
    re.MULTILINE | re.IGNORECASE,
)
_DESTINATION = r"<(?P<angle>[^<>\n]+)>|(?P<plain>(?:\\[()]|\([^()\n]*\)|[^\s()<>])+)"
_IMAGE_MARKUP = (
    re.compile(r"(?<!\\)!\[(?:\\.|\[[^\]\n]*\]|[^\]\\\n])*\][ \t]*\([ \t\n]*(?:"
               + _DESTINATION + r")"),
    re.compile(r"^ {0,3}\[(?:\\.|[^\]\\\n])+\]:[ \t]*(?:\n[ \t]*)?(?:" + _DESTINATION + r")",
               re.MULTILINE),
    re.compile(r'''<img\b(?:[^>"']|"[^"]*"|'[^']*')*?\s+src\s*=\s*(?:"(?P<double>[^"]*)"'''
               r"""|'(?P<single>[^']*)'|(?P<bare>[^\s>]+))""", re.IGNORECASE),
)


class CsdnError(RuntimeError):
    """可在桌面窗口直接展示的 CSDN 操作错误。"""


@dataclass(frozen=True)
class CsdnArticle:
    source: Path
    title: str
    body: str


@dataclass(frozen=True)
class CsdnDraft:
    url: str


def _image_key(value: str) -> str:
    return unquote(html.unescape(re.sub(r"""\\([()[\]<>!'" ])""", r"\1", value.strip())))


def _image_sources(body: str) -> set[str]:
    rendered = markdown.markdown(body, extensions=["extra", "sane_lists"], output_format="html5")
    soup = BeautifulSoup(rendered, "html.parser")
    return {_image_key(str(image["src"])) for image in soup.select("img[src]")}


def _local_images(body: str) -> set[str]:
    return {source for source in _image_sources(body) if source and not source.lower().startswith(
        ("https://", "http://", "//", "data:")
    )}


def _image_spans(body: str, sources: set[str]) -> list[tuple[int, int, str]]:
    # 掩掉代码且保留字符位置，再从原始 Markdown 读取图片地址和引用定义。
    visible = _CODE.sub(lambda match: re.sub(r"[^\n]", "\0", match[0]), body)
    spans = set()
    for pattern in _IMAGE_MARKUP:
        for match in pattern.finditer(visible):
            start, end = match.span(match.lastgroup)
            if (source := _image_key(body[start:end])) in sources:
                spans.add((start, end, source))
    return sorted(spans)


def _replace_image_spans(body: str, spans: list[tuple[int, int, str]], urls: dict[str, str]) -> str:
    for start, end, source in reversed(spans):
        body = body[:start] + urls[source] + body[end:]
    return body


def _image_path(base: Path, source: str, *, label: str = "CSDN 正文图片") -> Path:
    if source.lower().startswith("file:"):
        parts = urlsplit(source)
        network = f"//{parts.netloc}" if parts.netloc.lower() not in {"", "localhost"} else ""
        # 地址在提取时已经解码，重新引用后交给 url2pathname 处理 Windows 盘符。
        source = url2pathname(network + quote(parts.path, safe="/:"))
    try:
        path = (base / Path(source).expanduser()).resolve()
        if path.suffix.lower() not in IMAGE_SUFFIXES:
            raise CsdnError(f"{label}格式不受支持：{path}")
        if not path.is_file():
            raise CsdnError(f"找不到{label}：{path}")
        if path.stat().st_size >= IMAGE_LIMIT:
            raise CsdnError(f"{label}需小于 5 MB：{path}")
    except (OSError, ValueError) as error:
        raise CsdnError(f"无法读取{label}：{source}") from error
    return path


def _prepare_images(
    article: CsdnArticle, *, platform: str = "CSDN",
) -> tuple[list[tuple[int, int, str]], dict[str, Path]]:
    sources = _local_images(article.body)
    if not sources:
        return [], {}
    spans = _image_spans(article.body, sources)
    placeholders = {source: f"https://example.invalid/image-{index}.png"
                    for index, source in enumerate(sorted(sources))}
    # 遇到识别了图片、却无法安全定位源文本的写法时，在上传前提示用户。
    remaining = _local_images(_replace_image_spans(article.body, spans, placeholders))
    if remaining:
        raise CsdnError(f"无法替换{platform}正文图片地址：{', '.join(sorted(remaining))}。请改用行内图片语法。")
    paths = {source: _image_path(article.source.parent, source, label=f"{platform}正文图片")
             for _, _, source in spans}
    return spans, paths


def _open_browser(chromium: BrowserType):
    from playwright.sync_api import Error

    profile = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "WeChatOfficialPublisher" / "csdn-browser"
    # 每种浏览器有自己的应用内配置，避免占用或改动用户的日常浏览器配置。
    for channel in ("chrome","msedge"):
        try:
            return chromium.launch_persistent_context(
                profile / channel, channel=channel, headless=False, timeout=15_000,
                viewport={"width": 1280, "height": 820}, service_workers="block",
            )
        except Error as error:
            if "Executable doesn't exist" not in str(error):
                raise CsdnError("无法打开 CSDN 专用浏览器，请关闭先前打开的专用窗口后重试。") from error
    raise CsdnError("找不到 Microsoft Edge 或 Google Chrome，请安装其中一个后重试。")


def _wait_for_editor(page: Page, status: Callable[[str], None]) -> None:
    from playwright.sync_api import TimeoutError

    page.goto(EDITOR_URL, wait_until="domcontentloaded", timeout=20_000)
    has_login = any(cookie["name"] == "UserName" and cookie["value"]
                    for cookie in page.context.cookies(EDITOR_URL))
    on_login_page = urlsplit(page.url).hostname == "passport.csdn.net"
    if on_login_page or not has_login:
        status("请在打开的浏览器中登录 CSDN，登录后会自动继续。")
        if not on_login_page:
            page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=20_000)
        try:
            page.wait_for_url(EDITOR_PAGE, timeout=180_000)
        except TimeoutError as error:
            raise CsdnError("等待 CSDN 登录超时，请重新点击保存。") from error

    try:
        page.locator(EDITOR_BODY).wait_for(timeout=25_000)
    except TimeoutError:
        # 旧登录状态可能在编辑器加载后才触发重新登录。
        if urlsplit(page.url).hostname != "passport.csdn.net":
            raise
        status("CSDN 登录已失效，请在浏览器中重新登录。")
        try:
            page.wait_for_url(EDITOR_PAGE, timeout=180_000)
        except TimeoutError as error:
            raise CsdnError("等待 CSDN 重新登录超时。") from error
        page.locator(EDITOR_BODY).wait_for(timeout=25_000)

    location = urlsplit(page.url)
    if location.hostname != "editor.csdn.net" or parse_qs(location.query).get("articleId"):
        raise CsdnError("CSDN 未打开新稿页面，请关闭浏览器后重试。")


def _upload_image(page: Page, path: Path) -> str:
    from playwright.sync_api import Error

    try:
        page.wait_for_function("() => typeof window.csdn?.upload?.uploadImg === 'function'")
        # 将文件交给编辑器自带的上传组件，无需提取浏览器登录凭据或生成临时图片。
        page.evaluate("""() => {
            const field = document.createElement('input');
            field.type = 'file';
            field.hidden = true;
            field.id = 'publisher-image-file';
            document.body.append(field);
        }""")
        field = page.locator("#publisher-image-file")
        try:
            field.set_input_files(path, timeout=10_000)
            url = field.evaluate("""async field => {
                const result = await Promise.race([
                    window.csdn.upload.uploadImg({appName: 'direct_blog', file: field.files[0]}),
                    new Promise(resolve => setTimeout(resolve, 30000)),
                ]);
                const payload = result?.[0]?.data;
                return payload?.code === 200 ? payload.data?.imageUrl : null;
            }""")
        finally:
            field.evaluate("field => field.remove()", timeout=2_000)
    except Error as error:
        raise CsdnError(f"CSDN 正文图片上传失败：{path}") from error

    host = urlsplit(url).hostname if isinstance(url, str) and url.startswith("https://") else None
    if not host or not host.endswith((".csdnimg.cn", ".csdn.net")):
        raise CsdnError(f"CSDN 未返回有效的正文图片地址：{path}")
    return url


def _normalize_body(body: str) -> str:
    # 编辑器会统一换行并补上终止换行。保留段落内换行、缩进及行末空格。
    return _EDITOR_LINE_BREAK.sub("\n", body).rstrip("\n")


def _editor_body_matches(expected: str, current: str) -> bool:
    expected = _normalize_body(expected)
    current = _normalize_body(current)
    if expected == current:
        return True

    # 允许 CSDN 转存外链图片。图片之外的源文本及已有本地上传图片必须一致。
    def web_images(text: str) -> list[tuple[int, int, str]]:
        sources = {src for src in _image_sources(text) if src.lower().startswith(("http://", "https://", "//"))}
        return _image_spans(text, sources)

    original_images = web_images(expected)
    editor_images = web_images(current)
    if len(original_images) != len(editor_images):
        return False
    replacements = {}
    for (old_start, old_end, original), (start, end, uploaded) in zip(original_images, editor_images):
        old_address = expected[old_start:old_end]
        if old_address == current[start:end]:
            continue
        try:
            source_host = urlsplit(original).hostname or ""
            target_url = urlsplit(uploaded)
            target_host = target_url.hostname or ""
        except ValueError:
            return False
        if (source_host.endswith((".csdnimg.cn", ".csdn.net")) or target_url.scheme != "https"
                or not target_host.endswith((".csdnimg.cn", ".csdn.net"))):
            return False
        replacements[start, end] = old_address

    # 只遮盖允许变化的地址，并比较其余字符，避免误放行文字或代码变动。
    for (start, end), original in reversed(replacements.items()):
        current = current[:start] + original + current[end:]
    return expected == current


def _read_editor_body(page: Page, title: str, body: str) -> str:
    from playwright.sync_api import TimeoutError

    # 标题和 Markdown 会异步同步到编辑器自己的状态，保存按钮从这里读取内容。
    read_editor = """selector => {
        for (let node = document.querySelector(selector); node; node = node.parentElement) {
            const getters = node.__vue__?.$store?.getters;
            if (getters) {
                return {
                    title: getters['file/current']?.name,
                    body: getters['content/current']?.text,
                };
            }
        }
        return null;
    }"""
    try:
        state = page.wait_for_function(
            f"""([selector, title, pending]) => {{
                const entry = ({read_editor})(selector);
                if (entry?.title !== title || !entry?.body?.trim()) return false;
                return new RegExp(pending).test(entry.body) ? false : entry;
            }}""",
            arg=[EDITOR_BODY, title, _IMAGE_PENDING.pattern],
            timeout=30_000,
        ).json_value()
    except TimeoutError as error:
        state = page.evaluate(read_editor, EDITOR_BODY)
        if state is None:
            raise CsdnError("无法读取 CSDN 编辑器状态，保存已中止。") from error
        if _IMAGE_PENDING.search(state.get("body") or ""):
            raise CsdnError("CSDN 外链图片仍在转存，请检查外链图片后重试。") from error
        if state.get("title") != title:
            raise CsdnError("CSDN 编辑器未应用本次草稿标题，保存已中止。") from error
        raise CsdnError("CSDN 编辑器未载入本次草稿正文，保存已中止。") from error

    actual = state["body"]
    if _IMAGE_TRANSFER_FAILED in actual and _IMAGE_TRANSFER_FAILED not in body:
        raise CsdnError("CSDN 外链图片转存失败，请将相应图片保存为本地文件后重试。")
    if not _editor_body_matches(body, actual):
        raise CsdnError("CSDN 编辑器中的正文与源文章不一致，保存已中止。")
    return actual


def _draft_request_issue(method: str, payload: object, title: str, body: str) -> str:
    if method != "POST" or not isinstance(payload, dict):
        return "保存请求格式无法识别"
    if payload.get("id") not in (None, "", 0, "0"):
        return "编辑器指向已有文章"
    if (payload.get("status") not in (2, "2") or payload.get("pubStatus") != "draft"
            or payload.get("not_auto_saved") not in (1, "1")):
        return "请求状态不是手动新建草稿"
    if payload.get("title") != title:
        return "请求标题与当前草稿不一致"
    submitted_body = payload.get("markdowncontent")
    if not isinstance(submitted_body, str):
        return "请求缺少 Markdown 正文"
    if _IMAGE_PENDING.search(submitted_body):
        return "外链图片仍在转存"
    if _normalize_body(submitted_body) != _normalize_body(body):
        return "请求正文与已核对的编辑器正文不一致"
    return ""


def _draft_id(response: Response) -> str:
    if not response.ok:
        raise CsdnError(f"CSDN 草稿请求失败（HTTP {response.status}）。请到草稿箱核对后再重试。")
    try:
        payload = response.json()
    except (ValueError, TypeError) as error:
        raise CsdnError("无法读取 CSDN 的保存确认，请先到草稿箱核对。") from error
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or payload.get("code") != 200:
        code = payload.get("code") if isinstance(payload, dict) else None
        details = f"（错误码 {code}）" if isinstance(code, int) else ""
        raise CsdnError(f"CSDN 未确认保存草稿{details}，请先到草稿箱核对。")
    identifier = str(data.get("id", ""))
    if not re.fullmatch(r"[1-9][0-9]*", identifier):
        raise CsdnError("CSDN 未返回草稿编号，请先到草稿箱核对。")
    return identifier


def _save(
        page: Page, article: CsdnArticle, spans: list[tuple[int, int, str]],
        paths: dict[str, Path], status: Callable[[str], None],
) -> CsdnDraft:
    from playwright.sync_api import Error, TimeoutError

    sent = None
    rejected = None
    blocked = ""
    approved_body = None

    def allow_draft(route: Route):
        nonlocal sent, rejected, blocked
        if route.request.method == "OPTIONS":
            route.continue_()
            return
        # 填写过程中拒绝自动保存。显式保存只允许当前文章的单次新建草稿请求。
        if approved_body is None or sent is not None or rejected is not None:
            route.abort()
            return
        try:
            payload = route.request.post_data_json
        except (ValueError, TypeError):
            payload = None
        if isinstance(payload, dict) and payload.get("not_auto_saved") in (0, "0"):
            route.abort()
            return
        blocked = _draft_request_issue(route.request.method, payload, article.title, approved_body)
        if blocked:
            # 本地拒绝也给出可观察的响应，让窗口立即报告原因。
            rejected = route.request
            route.fulfill(
                status=400, json={"code": 400, "message": blocked},
                headers={"access-control-allow-origin": "https://editor.csdn.net",
                         "access-control-allow-credentials": "true"},
            )
            return
        sent = route.request
        route.continue_()

    page.route(SAVE_URL, allow_draft)
    _wait_for_editor(page, status)
    uploaded: dict[Path, str] = {}
    urls: dict[str, str] = {}
    total = len(set(paths.values()))
    for source, path in paths.items():
        if path not in uploaded:
            status(f"正在上传 CSDN 正文图片 {len(uploaded) + 1}/{total}…")
            uploaded[path] = _upload_image(page, path)
        urls[source] = uploaded[path]
    body = _replace_image_spans(article.body, spans, urls)
    if len(_normalize_body(body).encode("utf-16-le")) // 2 > EDITOR_TEXT_LIMIT:
        raise CsdnError("正文超过 CSDN 编辑器的长度上限，请缩短或拆分文章。")

    status("正在填写 CSDN 草稿…")
    editor = page.locator(EDITOR_BODY)
    editor.press("Control+a")
    # 先清空新稿自带的示例内容，让编辑器更新粘贴处理器使用的选区。
    editor.press("Backspace")
    page.wait_for_function("selector => !document.querySelector(selector)?.textContent.trim()", arg=EDITOR_BODY)
    # 让编辑器自己的纯文本粘贴处理器接收正文，保留原始换行且不改系统剪贴板。
    editor.evaluate("""(element, text) => {
        const data = new DataTransfer();
        data.setData('text/plain', text);
        element.dispatchEvent(new ClipboardEvent('paste', {
            clipboardData: data, bubbles: true, cancelable: true,
        }));
    }""", body)
    title_input = page.locator("input.article-bar__title--input")
    if not title_input.is_visible():
        page.locator(".article-bar__title-display").click()
    title_input.fill(article.title)
    title_input.press("Tab")
    status("正在核对 CSDN 编辑器中的标题和正文…")
    editor_body = _read_editor_body(page, article.title, body)
    save_button = page.locator("button.btn-save").filter(has_text=re.compile(r"^\s*保存草稿\s*$"))
    if not save_button.is_visible():
        save_button = page.locator('button[data-title="保存草稿"]')

    status("正在等待 CSDN 确认草稿保存…")
    approved_body = editor_body
    try:
        with page.expect_response(lambda response: response.request in (sent, rejected),
                                  timeout=25_000) as confirmed:
            save_button.click()
    except Error as error:
        if blocked and sent is None:
            raise CsdnError(f"CSDN 草稿保存已中止：{blocked}。") from error
        if sent is None:
            raise CsdnError("CSDN 编辑器未发出新建草稿请求，请检查浏览器中的提示。") from error
        raise CsdnError("未收到 CSDN 的保存确认，请先到草稿箱核对再重试。") from error
    if blocked:
        raise CsdnError(f"CSDN 草稿保存已中止：{blocked}。")
    identifier = _draft_id(confirmed.value)
    # 服务端确认后，给编辑器一点时间更新自己的草稿地址和本地状态。
    try:
        page.wait_for_url(lambda url: parse_qs(urlsplit(url).query).get("articleId") == [identifier],
                          timeout=5_000)
    except TimeoutError:
        pass
    return CsdnDraft(f"{EDITOR_URL.rstrip('/')}?{urlencode({'articleId': identifier})}")


def save_csdn_draft(article: CsdnArticle, status: Callable[[str], None]) -> CsdnDraft:
    if not article.title or len(article.title.encode("utf-16-le")) // 2 > 100:
        raise CsdnError("CSDN 草稿标题需在 100 个字符以内。")
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as error:
        if isinstance(error, ModuleNotFoundError) and error.name == "playwright":
            raise CsdnError("当前 Python 环境缺少 Playwright，请按 README 安装项目依赖。") from error
        # Playwright 已装但传递依赖无法导入时，保留原始错误，便于区分 DLL 与缺包问题。
        version = sys.version.split()[0]
        raise CsdnError(
            f"Playwright 依赖加载失败（Python {version}）：{error}\n"
            "请按 README 使用稳定版 Python 重建项目虚拟环境。"
        ) from error

    spans, paths = _prepare_images(article)
    try:
        with sync_playwright() as playwright:
            browser = _open_browser(playwright.chromium)
            try:
                page = browser.new_page()
                page.set_default_timeout(10_000)
                return _save(page, article, spans, paths, status)
            finally:
                browser.close()
    except Error as error:
        raise CsdnError("无法完成 CSDN 编辑器操作，请检查网络、登录状态和编辑器页面后重试。") from error
