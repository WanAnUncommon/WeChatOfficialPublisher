from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from .web_drafts import (
    WebDraft, WebDraftArticle, WebDraftError, draft_browser, fill_title, inserted_image,
    local_body, paste_image, read_codemirror, remote_body, write_codemirror,
)

if TYPE_CHECKING:
    from playwright.sync_api import Page, Response

PLATFORM = "掘金"
ORIGIN = "https://juejin.cn"
EDITOR_URL = f"{ORIGIN}/editor/drafts/new?v=2"
DRAFTS_URL = f"{ORIGIN}/creator/content/article/drafts"
EDITOR = ".markdown-editor .bytemd-editor .CodeMirror"
TITLE = "input.title-input:visible, textarea.title-input:visible"
SAVE_PATH = re.compile(r"^/content_api/v1/article_draft/(create|update)$")
DRAFT_PAGE = re.compile(r"^https://juejin\.cn/editor/drafts/[1-9][0-9]*(?:[?#]|$)")


def _wait_for_markdown(page: Page) -> None:
    page.wait_for_url(re.compile(r"^https://juejin\.cn/editor/drafts/new(?:[?#]|$)"), timeout=180_000)
    page.locator(TITLE).first.wait_for(timeout=180_000)
    if page.locator(".rich-text-editor-content").is_visible():
        page.locator(".editor-switcher .toggle-btn:visible").first.click()
        dialog = page.locator(".confirm-dialog").filter(has_text=re.compile(r"切换为\s*Markdown\s*编辑器"))
        dialog.get_by_role("button", name="确定", exact=True).click()
    page.wait_for_function("selector => Boolean(document.querySelector(selector)?.CodeMirror)", arg=EDITOR,
                           timeout=30_000)


def _matching_save(response: Response, title: str, body: str, has_cover: bool) -> bool:
    url = urlsplit(response.url)
    if (url.scheme != "https" or url.hostname not in {"juejin.cn", "api.juejin.cn"}
            or not SAVE_PATH.fullmatch(url.path) or response.request.method != "POST"):
        return False
    try:
        data = response.request.post_data_json
    except (ValueError, TypeError):
        return False
    if not isinstance(data, dict) or data.get("title") != title:
        return False
    # 掘金会把已上传的图片在正文中换成对象路径，并在 pics 中记录原地址。
    expected = body
    for pic in data.get("pics") or ():
        if isinstance(pic, dict):
            original, stored = pic.get("pic_url"), pic.get("pic_uri")
            if isinstance(original, str) and original and isinstance(stored, str):
                expected = expected.replace(original, stored)
    return (str(data.get("mark_content", "")).rstrip() == expected.rstrip()
            and (not has_cover or bool(data.get("cover_image"))))


def save_juejin_draft(article: WebDraftArticle, status: Callable[[str], None]) -> WebDraft:
    with draft_browser(PLATFORM, "juejin-browser", EDITOR_URL, status) as page:
        from playwright.sync_api import Error

        _wait_for_markdown(page)
        editor = page.locator(EDITOR)

        def upload(path: Path | dict) -> str:
            write_codemirror(editor, "")
            paste_image(editor.locator("textarea").first, path)
            return inserted_image(page, lambda: read_codemirror(editor), path, PLATFORM)

        warnings: list[str] = []
        body = local_body(article, upload, status, PLATFORM)
        body, cover = remote_body(article, body, upload, status, warnings)
        status("正在等待掘金自动保存草稿…")
        try:
            with page.expect_response(lambda r: _matching_save(r, article.title, body, cover is not None),
                                      timeout=60_000) as saved:
                write_codemirror(editor, body)
                fill_title(page.locator(TITLE).first, article.title, PLATFORM)
                if cover is not None:
                    page.wait_for_url(DRAFT_PAGE, timeout=20_000)
                    status("正在上传掘金封面…")
                    # 展开文章设置上传封面，编辑器会随正文一起自动保存。
                    popup = page.locator(".publish-popup:visible")
                    popup.get_by_role("button", name="发布", exact=True).click()
                    selector = popup.locator(".coverselector_container:visible")
                    selector.locator('input[type="file"]').set_input_files(cover)
                    selector.locator(".preview-box img:visible").wait_for(timeout=30_000)
            response = saved.value
            result = response.json()
            if not response.ok or not isinstance(result, dict) or result.get("err_no") != 0:
                raise WebDraftError(f"掘金返回草稿保存失败。草稿箱：{DRAFTS_URL}")
            page.wait_for_url(DRAFT_PAGE, timeout=10_000)
        except (Error, ValueError) as error:
            raise WebDraftError(f"未能确认掘金草稿已保存，请先检查草稿箱再重试：{DRAFTS_URL}") from error
        return WebDraft(page.url, tuple(warnings))
