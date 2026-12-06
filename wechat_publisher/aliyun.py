from __future__ import annotations

import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from .csdn import CsdnError
from .web_drafts import (
    WebDraft, WebDraftArticle, WebDraftError, compatible_image, cover_file, draft_browser, fill_title,
    inserted_image, local_body,
)

PLATFORM = "阿里云开发者社区"
PROFILE = "aliyun-browser"
EDITOR_URL = "https://developer.aliyun.com/article/new"
COMMUNITY_URL = "https://developer.aliyun.com/creatorcenter/home"
TITLE = 'input[placeholder*="标题"]:visible, textarea[placeholder*="标题"]:visible'
DRAFT_BUTTON = re.compile(r"^(存为草稿|保存草稿|保存为草稿)$")
_DRAFT_API = r"https://developer\.aliyun\.com/developer/api/articleDraft/"
SAVE_URL = re.compile(r"^" + _DRAFT_API + r"putDraft(?:\?.*)?$")
DETAIL_URL = re.compile(r"^" + _DRAFT_API + r"draftDetail\?")
COVER_IMAGE = ".next-form-item .upload-item img"

if TYPE_CHECKING:
    from playwright.sync_api import Page, Response, Route


def _wait_for_editor(page: Page, status: Callable[[str], None]) -> Page:
    from playwright.sync_api import Error

    deadline = time.monotonic() + 180
    context = page.context
    status("请在阿里云专用浏览器登录，登录后自动进入写文章页面。")
    # 登录可能在新标签页或社区首页完成，每次检查浏览器中所有候选页面。
    attempted: set[str] = set()
    while time.monotonic() < deadline:
        for candidate in reversed(context.pages):
            if candidate.is_closed():
                continue
            current = urlsplit(candidate.url)
            if current.hostname == "developer.aliyun.com" and current.path.rstrip("/") == "/article/new":
                if candidate.locator(TITLE).first.is_visible():
                    candidate.bring_to_front()
                    return candidate
            elif (current.hostname == "developer.aliyun.com"
                  or current.hostname in {"www.aliyun.com", "home.console.aliyun.com"}):
                if candidate.url in attempted:
                    continue
                attempted.add(candidate.url)
                status("阿里云登录已返回，正在进入文章编辑器…")
                try:
                    candidate.goto(EDITOR_URL, wait_until="domcontentloaded", timeout=15_000)
                except Error:
                    continue
        # 等待手动登录及重定向，避免在登录或实名认证期间反复刷新页面。
        available = [candidate for candidate in context.pages if not candidate.is_closed()]
        if not available:
            break
        available[-1].wait_for_timeout(700)
    raise WebDraftError(f"等待阿里云文章编辑器超时，请检查登录或实名认证状态：{COMMUNITY_URL}")


def _upload_cover(page: Page, cover: Path | dict) -> str:
    image = compatible_image(cover, PLATFORM, force_jpeg=True)
    row = page.locator(".next-form-item").filter(has_text="文章图片").first
    previous = row.locator(".upload-item img").evaluate_all("images => images.map(img => img.src)")
    with page.expect_file_chooser() as chooser:
        row.get_by_role("button", name=re.compile(r"^(上传图片|重新上传)$")).click()
    chooser.value.set_files(image)

    # .upload-item 是网页收到上传地址后渲染的封面项。等待其中的图片真正加载。
    return page.wait_for_function("""({selector, previous}) => {
        for (const image of document.querySelectorAll(selector)) {
            if (image.src.startsWith("https://") && !previous.includes(image.src) &&
                image.complete && image.naturalWidth > 0) return image.src;
        }
        return false;
    }""", arg={"selector": COVER_IMAGE, "previous": previous}, timeout=30_000).json_value()


def _draft_data(response: Response) -> dict | None:
    if not response.ok:
        return None
    try:
        result = response.json()
    except ValueError:
        return None
    if isinstance(result, dict) and result.get("success") is True and isinstance(result.get("data"), dict):
        return result["data"]
    return None


def _cover_key(url: object) -> tuple[str, str] | None:
    if isinstance(url, str):
        try:
            address = urlsplit(url)
            if address.scheme in ("http", "https", "") and address.hostname and address.path:
                return address.hostname, address.path
        except ValueError:
            pass
    return None


def _verify_cover(page: Page, draft_url: str, draft_id: str, cover_url: str) -> None:
    # 重开指定草稿，读取编辑器加载的详情，避免误把保存前的缩略图当作已保存。
    def matches(response: Response) -> bool:
        return bool(DETAIL_URL.match(response.url) and response.request.method == "GET"
                    and parse_qs(urlsplit(response.url).query).get("aid") == [draft_id])

    with page.expect_response(matches, timeout=20_000) as loaded:
        page.goto(draft_url, wait_until="domcontentloaded", timeout=20_000)
    data = _draft_data(loaded.value)
    if data is None or str(data.get("aid")) != draft_id:
        raise WebDraftError("未能读取阿里云草稿详情，请在草稿箱中核对封面。")
    key = _cover_key(cover_url)
    if key is None or _cover_key(data.get("firstImg")) != key:
        raise WebDraftError("正文已保存，但阿里云返回的草稿详情未保留本次上传的封面。")
    page.wait_for_function("""({selector, host, path}) => [...document.querySelectorAll(selector)]
        .some(image => {
            if (!image.complete || image.naturalWidth === 0 || !image.src) return false;
            const address = new URL(image.src);
            return address.hostname === host && address.pathname === path;
        })
    """, arg={"selector": COVER_IMAGE, "host": key[0], "path": key[1]}, timeout=15_000)


def open_aliyun_draft_box() -> None:
    with draft_browser(PLATFORM, PROFILE, EDITOR_URL, lambda _: None) as page:
        from playwright.sync_api import Error

        page = _wait_for_editor(page, lambda _: None)
        try:
            page.locator(".publish-fixed-box-btn .draft-box").click()
            page.locator(".draft-list-dialog:visible").wait_for(timeout=15_000)
        except Error as error:
            raise WebDraftError("阿里云编辑器未能打开草稿箱，请检查登录状态后重试。") from error
        # 保持草稿箱窗口可操作，关闭标签页后释放专用浏览器配置。
        if not page.is_closed():
            try:
                page.wait_for_event("close", timeout=0)
            except Error:
                if not page.is_closed():
                    raise


def save_aliyun_draft(article: WebDraftArticle, status: Callable[[str], None]) -> WebDraft:
    with draft_browser(PLATFORM, PROFILE, EDITOR_URL, status) as page:
        from playwright.sync_api import Error

        page = _wait_for_editor(page, status)
        title = page.locator(TITLE).first
        title.wait_for(timeout=180_000)
        editor = page.locator("textarea.textarea:visible").first
        if not editor.is_visible():
            # 新建页可从语雀编辑器切换到 Markdown，切换后再录入正文。
            switch = page.get_by_role("switch").filter(visible=True)
            if switch.count() == 1:
                switch.click()
            else:
                page.get_by_text(re.compile(r"切换\s*(语雀|Markdown)\s*编辑器"), exact=True).first.click()
        editor.wait_for()

        body = ""
        cover_url = None
        saving = False
        sent = None

        def save_request(route: Route) -> None:
            nonlocal sent
            # 编辑器定时自动保存。仅放行本次提交对应的草稿内容，防止再次写入时丢失封面。
            if not saving or sent is not None or route.request.method != "POST":
                route.abort()
                return
            try:
                payload = route.request.post_data_json
            except ValueError:
                payload = None
            if (not isinstance(payload, dict) or payload.get("title") != article.title
                    or payload.get("content") != body.strip()
                    or payload.get("aid") not in (None, "")):
                route.abort()
                return
            sent = route.request
            if cover_url:
                # 网页的存草稿按钮省略了 firstImg，编辑器从草稿详情的同名字段恢复封面。
                route.continue_(post_data={**payload, "firstImg": cover_url})
            else:
                route.continue_()

        page.route(SAVE_URL, save_request)

        def upload(path: Path) -> str:
            editor.fill("")
            editor.focus()
            toolbar = page.locator('i.item.fa.fa-image:visible, .mditor [title*="图片"]:visible').first
            with page.expect_file_chooser() as chooser:
                toolbar.click()
            chooser.value.set_files(path)
            return inserted_image(page, editor.input_value, path, PLATFORM)

        body = local_body(article, upload, status, PLATFORM)
        fill_title(title, article.title, PLATFORM)
        editor.fill(body)
        if editor.input_value() != body:
            raise WebDraftError("阿里云编辑器未完整接收正文。")
        summary = page.locator('textarea[placeholder*="摘要"]:visible, input[placeholder*="摘要"]:visible').first
        if article.digest and summary.is_visible():
            limit = summary.get_attribute("maxlength")
            summary.fill(article.digest[:int(limit) if limit and limit.isdecimal() else 300])
        warnings: list[str] = []
        try:
            cover = cover_file(article, PLATFORM, warnings)
            if cover is not None:
                status("正在上传阿里云封面…")
                cover_url = _upload_cover(page, cover)
        except (CsdnError, WebDraftError) as error:
            warnings.append(f"阿里云封面未上传。{error}")
        except Error:
            warnings.append("未能确认阿里云封面上传结果，请在草稿中检查封面。")

        status("正在保存阿里云草稿…")
        try:
            save = page.get_by_role("button", name=DRAFT_BUTTON)
            if not save.count():
                save = page.get_by_text(DRAFT_BUTTON).filter(visible=True)
            with page.expect_response(lambda response: sent is not None and response.request == sent,
                                      timeout=25_000) as saved:
                saving = True
                save.click()
            data = _draft_data(saved.value)
        except Error as error:
            raise WebDraftError("未能确认阿里云草稿已保存，请先打开草稿箱核对再重试。") from error
        draft_id = str(data.get("aid", "")) if data is not None else ""
        if not re.fullmatch(r"[1-9][0-9]*", draft_id):
            raise WebDraftError("阿里云未返回有效的草稿编号，请先打开草稿箱核对再重试。")

        draft_url = f"{EDITOR_URL}?edit={draft_id}"
        if cover_url:
            status("正在重新打开阿里云草稿核对封面…")
            try:
                _verify_cover(page, draft_url, draft_id, cover_url)
            except WebDraftError as error:
                warnings.append(str(error))
            except Error:
                warnings.append("草稿已保存，但未能确认重开后封面可以加载，请在草稿箱中核对。")
        return WebDraft(draft_url, tuple(warnings))


if __name__ == "__main__":
    # 单独运行草稿箱窗口，以便浏览器保持打开时桌面助手还能继续响应。
    from tkinter import Tk, messagebox

    try:
        open_aliyun_draft_box()
    except WebDraftError as error:
        window = Tk()
        window.withdraw()
        try:
            messagebox.showerror("打开阿里云草稿箱失败", str(error), parent=window)
        finally:
            window.destroy()
