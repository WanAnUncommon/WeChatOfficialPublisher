from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from uuid import uuid4

from .web_drafts import (
    WebDraft, WebDraftArticle, WebDraftError, compatible_image, draft_browser, fill_title, inserted_image,
    local_body, remote_body,
)

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page, Response

PLATFORM = "腾讯云开发者社区"
ORIGIN = "https://cloud.tencent.com"
EDITOR_URL = f"{ORIGIN}/developer/article/write-new"
DRAFTS_URL = f"{ORIGIN}/developer/creator/article?type=draft"
EDITOR = "#article-md-editor .cm-content, .cdc-md-editor .cm-content, .cherry .cm-content"
TITLE = "textarea.cdc-article-editor__title-input:visible"
IMAGE_TOOL = ".cdc-article-editor__tool-list .tool-list-item:visible"
DRAFT_BUTTON = re.compile(r"^(存草稿|保存草稿)$")
SAVE_PATH = re.compile(r"/(?:developer/)?api/article/(?:add|edit)ArticleDraft$")
IMAGE_HOSTS = (".qcloudimg.com", ".myqcloud.com", ".qcloudimg.tencent-cloud.cn")


def _matching_save(response: Response, title: str, body: str, has_cover: bool) -> bool:
    url = urlsplit(response.url)
    if (url.scheme != "https" or url.hostname != "cloud.tencent.com"
            or not SAVE_PATH.fullmatch(url.path) or response.request.method != "POST"):
        return False
    try:
        data = response.request.post_data_json
    except (ValueError, TypeError):
        return False
    return (isinstance(data, dict) and data.get("title") == title
            and data.get("content") == f"<!--markdown-->\n{body}\n<!--/markdown-->"
            and (not has_cover or bool(data.get("pic"))))


def _markdown_editor(page: Page) -> Locator:
    switch_to_markdown = page.get_by_text(re.compile(r"^切换\s*(?:到\s*)?(?:MD|Markdown)\s*编辑器$"))
    if switch_to_markdown.is_visible():
        switch_to_markdown.click()
    editor = page.locator(EDITOR).first
    editor.wait_for(timeout=30_000)
    return editor


def _hosted_image(url: str, alt: str, names: tuple[str, str]) -> bool:
    address = urlsplit(url)
    host = address.hostname or ""
    return (alt in names and address.scheme == "https"
            and (host.endswith(IMAGE_HOSTS) or host == "qcloudimg.tencent-cloud.cn"))


def _unreadable_images(page: Page, urls: list[str], *, saved_draft: bool = False) -> list[str]:
    # 保存后从草稿预览里取图。这样也能核对延迟加载地址和平台签名后的地址。
    return page.evaluate("""async ({urls, savedDraft}) => {
        const imageKey = value => {
            if (!value) return null;
            try {
                const url = new URL(value, document.baseURI);
                return url.origin + url.pathname;
            } catch {
                return null;
            }
        };
        const rendered = new Map();
        if (savedDraft) {
            for (const image of document.querySelectorAll('.cherry-previewer img')) {
                const source = image.dataset.src || image.currentSrc || image.src;
                rendered.set(imageKey(source), source);
            }
        }
        const results = await Promise.all(urls.map(url => {
            const source = savedDraft ? rendered.get(imageKey(url)) : url;
            if (!source) return url;
            return new Promise(resolve => {
                const image = new Image();
                const timer = setTimeout(() => resolve(url), 8000);
                image.src = source;
                image.decode().then(
                    () => resolve(image.naturalWidth > 0 ? null : url),
                    () => resolve(url)
                ).finally(() => clearTimeout(timer));
            });
        }));
        return results.filter(Boolean);
    }""", {"urls": urls, "savedDraft": saved_draft})


def save_tencent_cloud_draft(article: WebDraftArticle, status: Callable[[str], None]) -> WebDraft:
    with draft_browser(PLATFORM, "tencent-cloud-browser", EDITOR_URL, status) as page:
        from playwright.sync_api import Error

        page.wait_for_url(re.compile(r"^https://cloud\.tencent\.com/developer/article/write-new(?:[?#]|$)"),
                          timeout=180_000)
        title = page.locator(TITLE).first
        title.wait_for(timeout=180_000)
        editor = _markdown_editor(page)

        def read_body() -> str:
            # 上传正文图片时编辑区只包含一段图片链接，可以直接读取可见文本。
            return editor.inner_text()

        def write_body(body: str) -> None:
            editor.focus()
            editor.press("ControlOrMeta+a")
            if body:
                page.keyboard.insert_text(body)
            else:
                editor.press("Backspace")

        uploaded: set[str] = set()
        reset_editor = False

        def upload(file: Path | dict) -> str:
            nonlocal reset_editor
            image = compatible_image(file, PLATFORM)
            # 每次上传使用独立文件名，前一张图的延迟回执无法被当作本次结果。
            stem = f"image-{uuid4().hex}"
            name = stem + Path(image["name"]).suffix
            image["name"] = name
            write_body("")
            toolbar = page.locator(IMAGE_TOOL).get_by_text("图片", exact=True)
            try:
                with page.expect_file_chooser(timeout=10_000) as chooser:
                    toolbar.click()
                chooser.value.set_files(image)
                url = inserted_image(page, read_body, file, PLATFORM,
                                     matches=lambda url, alt: _hosted_image(url, alt, (name, stem)))
                if _unreadable_images(page, [url]):
                    raise WebDraftError("腾讯云返回的图片地址无法加载。")
            except Error as error:
                reset_editor = True
                raise WebDraftError("腾讯云图片上传操作未完成。") from error
            except WebDraftError:
                reset_editor = True
                raise
            uploaded.add(url)
            return url

        warnings: list[str] = []
        body = local_body(article, upload, status, PLATFORM, warnings=warnings)
        body, cover = remote_body(article, body, upload, status, warnings,
                                  platform=PLATFORM, keep_original_on_failure=True)
        if reset_editor:
            # 上传超时后重新初始化，避免残留回调在正式正文里插入图片。
            page.reload(wait_until="domcontentloaded", timeout=30_000)
            title.wait_for(timeout=30_000)
            editor = _markdown_editor(page)
        write_body(body)
        fill_title(title, article.title, PLATFORM)
        save = page.locator(".cdc-article-editor__header-btns").get_by_role("button", name=DRAFT_BUTTON)
        if cover is not None or article.digest:
            # 「去发布」只展开设置面板。这里使用面板自己的存草稿按钮提交。
            page.get_by_role("button", name="去发布", exact=True).click()
            drawer = page.locator(".editor-publish-drawer:visible")
            if cover is not None:
                status("正在上传腾讯云封面…")
                drawer.locator("input.img-cover-input").set_input_files(compatible_image(cover, PLATFORM))
                drawer.locator(".img-cover-img .cropper-container:visible").wait_for(timeout=30_000)
            if article.digest:
                # 摘要输入框的上限由腾讯云编辑器指定。
                drawer.locator("textarea.editor-publish-drawer__textarea-main").fill(article.digest[:200])
            save = drawer.get_by_role("button", name=DRAFT_BUTTON)

        status("正在保存腾讯云草稿…")
        try:
            with page.expect_response(lambda r: _matching_save(r, article.title, body, cover is not None),
                                      timeout=30_000) as saved:
                save.click()
            if not saved.value.ok:
                raise WebDraftError(f"腾讯云返回草稿保存失败（HTTP {saved.value.status}）。草稿箱：{DRAFTS_URL}")
            # 草稿编号由编辑器在确认后写入地址，成功提示确认本次显式保存完成。
            page.get_by_text("草稿保存成功", exact=True).first.wait_for(timeout=12_000)
            page.wait_for_url(re.compile(
                r"^https://cloud\.tencent\.com/developer/article/write-new\?(?:[^#]*&)?draftId=[1-9][0-9]*(?:&|#|$)"
            ))
        except Error as error:
            raise WebDraftError(f"未能确认腾讯云草稿已保存，请先检查草稿箱再重试：{DRAFTS_URL}") from error

        draft_url = page.url
        if uploaded:
            status("正在重新打开腾讯云草稿核对正文图片…")
            try:
                page.reload(wait_until="domcontentloaded", timeout=30_000)
                page.wait_for_function("title => document.querySelector('textarea.cdc-article-editor__title-input')"
                                       "?.value === title", arg=article.title, timeout=15_000)
                page.locator(".cherry-previewer img").first.wait_for(state="attached", timeout=15_000)
                for url in _unreadable_images(page, sorted(uploaded), saved_draft=True):
                    warnings.append(f"重开草稿后未能确认正文图片可加载：{urlsplit(url).path}")
            except Error:
                warnings.append("未能重新打开腾讯云草稿核对正文图片，请在草稿中检查。")
        return WebDraft(draft_url, tuple(warnings))
