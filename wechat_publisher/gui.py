from __future__ import annotations

import io
import tkinter as tk
import webbrowser
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from queue import Empty, SimpleQueue
from tkinter import filedialog, messagebox, ttk

import customtkinter as ctk
import requests
from PIL import Image, ImageDraw, ImageOps, ImageTk
from tkinterdnd2 import TkinterDnD

from .aliyun import PLATFORM as ALIYUN_PLATFORM, open_aliyun_draft_box, save_aliyun_draft
from .browser import close_browsers, enable_browser_reuse
from .csdn import CsdnDraft, save_csdn_draft
from .juejin import save_juejin_draft
from .settings import form_defaults, save_settings
from .tencent_cloud import save_tencent_cloud_draft
from .ui import theme as t
from .ui.settings_dialog import ACCOUNT_FIELDS, show_settings
from .ui.widgets import PlatformButton, SourceCard, button, card, divider, field, label
from .web_drafts import RemoteImageError, WebDraft, download_image
from .workflow import (
    ArticleOptions, DraftOptions, prepare_article, prepare_csdn_article,
    prepare_web_draft_article, prepare_zhihu_article, read_article, upload_article,
)
from .zhihu import ZhihuDraft, save_zhihu_draft


COMMUNITY_DRAFTS = {
    "掘金": save_juejin_draft,
    ALIYUN_PLATFORM: save_aliyun_draft,
    "腾讯云开发者社区": save_tencent_cloud_draft,
}
DRAFT_PLATFORMS = ("微信公众号", "CSDN", "知乎", *COMMUNITY_DRAFTS)
WECHAT_DRAFTS_URL = "https://mp.weixin.qq.com/"
DraftResult = str | CsdnDraft | ZhihuDraft | WebDraft


def center_window(window: tk.Tk | tk.Toplevel):
    # 等布局算出所需尺寸后再定位，避免按初始的 1×1 尺寸计算。
    window.update_idletasks()
    x = max(0, (window.winfo_screenwidth() - window.winfo_reqwidth()) // 2)
    y = max(0, (window.winfo_screenheight() - window.winfo_reqheight()) // 2)
    window.geometry(f"+{x}+{y}")


def process_article(article: ArticleOptions, draft: DraftOptions | None) -> str:
    prepared = prepare_article(article)
    result = f"HTML 已生成：{prepared.output}"
    if draft is None:
        return result
    try:
        media_id = upload_article(prepared, draft)
    except requests.RequestException as error:
        # 微信请求 URL 可能含凭据，只显示错误类型或 HTTP 状态。
        status = f"HTTP {error.response.status_code}" if error.response is not None else type(error).__name__
        raise ValueError(f"{result}\n上传请求失败（{status}）。请检查网络和草稿箱。") from error
    except Exception as error:
        raise ValueError(f"{result}\n上传失败：{error}") from error
    return f"{result}\n草稿已创建，media_id：{media_id}"


def load_cover_preview(source: str, directory: Path, bounds: tuple[int, int]) -> Image.Image:
    if source.lower().startswith(("https://", "http://", "//")):
        location = io.BytesIO(download_image(source, limit_mb=12))
    else:
        location = directory / Path(source).expanduser()
    with Image.open(location) as image:
        # 先限制解码尺寸，再按拍摄方向旋转并适配屏幕。
        image.thumbnail((max(bounds), max(bounds)))
        oriented = ImageOps.exif_transpose(image)
        oriented.thumbnail(bounds)
        return oriented.convert("RGBA")


class ArticleWindow:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.pool = ThreadPoolExecutor(max_workers=1, initializer=enable_browser_reuse)
        self.draft_box_job: Future | None = None
        self.preview_pool = ThreadPoolExecutor(max_workers=2)
        self.job: Future[DraftResult] | None = None
        self.job_status: SimpleQueue[str] = SimpleQueue()
        self.pending_drafts: deque[str] = deque()
        self.active_platform: str | None = None
        self.draft_tasks: dict[str, Callable[[], DraftResult]] = {}
        self.draft_errors: dict[str, str] = {}
        self.draft_warnings: dict[str, tuple[str, ...]] = {}
        self.platform_choices: dict[str, tk.BooleanVar] = {}
        self.platform_status: dict[str, tk.StringVar] = {}
        self.platform_actions: dict[str, ctk.CTkButton] = {}
        self.platform_review: dict[str, ctk.CTkButton] = {}
        self.preview_job: Future | None = None
        self.preview_timer = None
        self.preview_image = None
        self.large_cover = None
        self.cover_window = None
        self.large_photo = None
        self.preview_key = None
        self.loaded_source: Path | None = None
        self.auto_author = ""
        self.fields: dict[str, tk.StringVar] = {}
        self.text_fields: dict[str, tk.Text] = {}
        self.defaults: dict[str, str] = {}
        self.footer_enabled = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value="请选择 Markdown 文件。")
        root.title("微信文章助手")
        root.protocol("WM_DELETE_WINDOW", self.close)
        for key in ("source", "output", "title", "author", "cover", *ACCOUNT_FIELDS):
            self.fields[key] = tk.StringVar(root)
        try:
            TkinterDnD.require(root)
            can_drop = True
        except (RuntimeError, tk.TclError):
            # 部分系统没有兼容的 tkdnd 二进制库，保留文件对话框和路径输入。
            can_drop = False

        self.build_toolbar()
        page = ctk.CTkScrollableFrame(root, fg_color=t.BACKGROUND, corner_radius=0,
                                      scrollbar_button_color="#D1D1D6", scrollbar_button_hover_color=t.MUTED)
        page.pack(fill="both", expand=True, padx=(24, 8), pady=(12, 0))
        header = ctk.CTkFrame(page, fg_color="transparent")
        header.pack(fill="x", pady=(4, 0))
        label(header, "文章发布", t.TITLE).pack(side="left")
        button(header, "公众号设置", lambda: show_settings(root, self.fields), link=True, width=96).pack(side="right")
        label(page, "将 Markdown 文章同步到多个内容平台", t.SMALL, t.MUTED).pack(anchor="w", pady=(2, 12))
        SourceCard(page, self.fields["source"], lambda: self.browse("source"), self.select_source,
                   self.status, can_drop).pack(fill="x")
        self.build_article(page)
        self.build_platforms(page)
        self.build_options(page)
        self.refresh_defaults("")

    def build_toolbar(self):
        # 操作栏独立于滚动内容，短屏幕上也可以随时提交。
        bar = ctk.CTkFrame(self.root, corner_radius=0, fg_color=t.CARD)
        bar.pack(side="bottom", fill="x")
        self.publish = button(bar, "保存草稿", self.start_drafts, primary=True, width=124)
        self.publish.pack(side="right", padx=(10, 24), pady=14)
        self.render = button(bar, "生成 HTML", self.start_render, width=112)
        self.render.pack(side="right")
        info = label(bar, "", t.SMALL, t.MUTED, textvariable=self.status, justify="left", anchor="w", wraplength=300)
        info.pack(side="left", fill="x", expand=True, padx=(24, 12))
        bar.bind("<Configure>", lambda _: info.configure(wraplength=max(160, self.root.winfo_width() - 320)))

    def build_article(self, page):
        label(page, "文章信息", t.SECTION).pack(anchor="w", pady=(16, 0))
        article = card(page)
        field(article, 0, "标题", self.fields["title"])
        divider(article, 1)
        field(article, 2, "作者", self.fields["author"])
        divider(article, 3)
        self.add_text(article, 4, "digest", "摘要")
        divider(article, 5)
        cover = field(article, 6, "封面", self.fields["cover"])
        cover.bind("<Return>", lambda _: self.refresh_preview())
        cover.bind("<FocusOut>", lambda _: self.refresh_preview())
        button(article, "选择图片", lambda: self.browse("cover"), link=True).grid(row=6, column=2)
        button(article, "移除", self.clear_cover, link=True, width=54).grid(row=6, column=3, padx=(0, 8))
        self.preview = tk.Label(article, bg=t.CARD, fg=t.MUTED, font=(t.FONT[0], 10), wraplength=380)
        self.preview.grid(row=7, column=1, sticky="w", pady=(0, 10))
        self.preview.grid_remove()
        self.preview.bind("<Button-1>", self.show_cover)

    def clear_cover(self):
        self.set("cover", "")
        self.refresh_preview()

    def build_options(self, page):
        self.more = button(page, "更多设置  ﹀", self.toggle_options, link=True)
        self.more.configure(fg_color=t.CARD, text_color=t.TEXT, height=42, corner_radius=12)
        self.more.pack(fill="x", pady=(16, 12))
        self.options = card(page)
        field(self.options, 0, "HTML 输出目录", self.fields["output"])
        button(self.options, "选择", lambda: self.browse("output"), link=True).grid(row=0, column=2, padx=8)
        divider(self.options, 1)
        label(self.options, "添加文末文案").grid(row=2, column=0, padx=16, pady=10, sticky="w")
        ctk.CTkSwitch(self.options, text="", width=46, variable=self.footer_enabled, onvalue=True, offvalue=False,
                      progress_color=t.BLUE).grid(row=2, column=2)
        self.add_text(self.options, 3, "footer", "文末文案")
        self.options.pack_forget()

    def toggle_options(self):
        if self.options.winfo_manager():
            self.options.pack_forget()
            self.more.configure(text="更多设置  ﹀")
        else:
            self.options.pack(fill="x", pady=(0, 16))
            self.more.configure(text="收起设置  ︿")

    def build_platforms(self, page):
        header = ctk.CTkFrame(page, fg_color="transparent")
        header.pack(fill="x", pady=(14, 4))
        label(header, "发布平台", t.SECTION).pack(side="left")
        self.select_all = button(header, "全选", self.toggle_platforms, link=True)
        self.select_all.pack(side="right")
        self.count = label(header, "", t.SMALL, t.MUTED)
        self.count.pack(side="right")
        choices = ctk.CTkFrame(page, fg_color="transparent")
        choices.pack(fill="x")
        for column in range(3):
            choices.columnconfigure(column, weight=1, uniform="platform")

        self.results = card(page)
        self.progress = ctk.CTkProgressBar(self.results, height=5, progress_color=t.BLUE, fg_color=t.LINE)
        self.progress.grid(row=0, column=0, columnspan=3, sticky="ew", padx=16, pady=14)
        self.completed = label(self.results, "", t.SMALL, t.MUTED)
        self.completed.grid(row=0, column=3, padx=12)
        self.rows = {}
        self.result_labels = {}
        for index, platform in enumerate(DRAFT_PLATFORMS):
            choice = tk.BooleanVar(value=False)
            self.platform_choices[platform] = choice
            row, column = divmod(index, 3)
            PlatformButton(choices, platform, choice, self.update_selection).grid(
                row=row, column=column, sticky="ew", padx=4, pady=4)
            self.platform_status[platform] = tk.StringVar(value="待选择")
            item = ctk.CTkFrame(self.results, fg_color="transparent")
            item.grid(row=index + 1, column=0, columnspan=4, sticky="ew", padx=14, pady=3)
            item.columnconfigure(1, weight=1)
            self.rows[platform] = item
            label(item, platform, t.SMALL, width=130, anchor="w").grid(row=0, column=0)
            state = label(item, "", t.SMALL, t.MUTED, textvariable=self.platform_status[platform])
            state.grid(row=0, column=1, sticky="w")
            self.result_labels[platform] = state
            for col, actions in enumerate((self.platform_actions, self.platform_review), start=2):
                action = button(item, "", None, link=True, width=94)
                action.grid(row=0, column=col)
                action.grid_remove()
                actions[platform] = action
        self.results.pack_forget()
        self.update_selection()

    def update_progress(self):
        # 以提交时的任务快照为准，期间重新勾选平台不会改变分母。
        colors = {"保存成功": t.SUCCESS, "保存失败": t.ERROR, "保存中": t.HOVER, "已保存，有图片待核对": t.WARNING}
        total = len(self.draft_tasks)
        done = 0
        for platform in self.draft_tasks:
            status = self.platform_status[platform].get()
            self.result_labels[platform].configure(text_color=colors.get(status, t.MUTED))
            if status not in {"等待保存", "保存中"}:
                done += 1
        self.completed.configure(text=f"已处理 {done} / {total}")
        self.progress.set(done / total if total else 0)

    def update_selection(self):
        count = sum(choice.get() for choice in self.platform_choices.values())
        total = len(self.platform_choices)
        self.count.configure(text=f"已选 {count} / {total}")
        self.select_all.configure(text="取消全选" if count == total else "全选")

    def toggle_platforms(self):
        # 只修改勾选状态，正在执行的任务和已保存的结果保持不变。
        select = not all(choice.get() for choice in self.platform_choices.values())
        for choice in self.platform_choices.values():
            choice.set(select)
        self.update_selection()

    def add_text(self, page, row, key, title):
        label(page, title).grid(row=row, column=0, sticky="nw", padx=16, pady=6)
        frame = tk.Frame(page, bg=t.CARD)
        frame.grid(row=row, column=1, columnspan=3, sticky="ew", padx=(6, 16), pady=8)
        frame.columnconfigure(0, weight=1)
        box = tk.Text(frame, height=3, width=1, wrap="word", undo=True, relief="flat", font=(t.FONT[0], 10),
                      bg=t.CARD, fg=t.TEXT, highlightthickness=1, highlightbackground=t.CARD, highlightcolor=t.BLUE)
        box.grid(row=0, column=0, sticky="ew")
        scroll = ttk.Scrollbar(frame, command=box.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        box.configure(yscrollcommand=scroll.set)
        self.text_fields[key] = box
        if key == "digest":
            counter = tk.Label(frame, text="0 字", bg=t.CARD, fg=t.MUTED)
            counter.grid(row=1, column=0, columnspan=2, sticky="e")

            def update_count(_event):
                if box.edit_modified():
                    counter.configure(text=f"{len(box.get('1.0', 'end-1c'))} 字")
                    box.edit_modified(False)

            # 同时捕获键盘编辑、粘贴、撤销和程序回填。
            box.bind("<<Modified>>", update_count)

    def get(self, key):
        if key == "footer_enabled":
            return "true" if self.footer_enabled.get() else "false"
        if key in self.text_fields:
            return self.text_fields[key].get("1.0", "end-1c")
        return self.fields[key].get()

    def set(self, key, value):
        if key == "footer_enabled":
            self.footer_enabled.set(value == "true")
        elif key in self.text_fields:
            box = self.text_fields[key]
            box.delete("1.0", "end")
            box.insert("1.0", value)
            box.edit_reset()
        else:
            self.fields[key].set(value)

    def browse(self, key):
        if key == "output":
            path = filedialog.askdirectory(parent=self.root, title="选择 HTML 输出目录")
        else:
            types = [("Markdown", "*.md *.markdown")] if key == "source" else [
                ("图片", "*.jpg *.jpeg *.png *.gif *.bmp *.webp"), ("所有文件", "*.*")]
            path = filedialog.askopenfilename(parent=self.root, filetypes=types)
        if path:
            self.set(key, path)
            if key == "source":
                self.select_source(force=True)
            elif key == "cover":
                self.refresh_preview()

    def refresh_defaults(self, source):
        try:
            values = form_defaults(source)
        except (OSError, ValueError, RuntimeError) as error:
            self.status.set(str(error))
            return False
        for key, value in values.items():
            if not self.defaults or self.get(key) == self.defaults[key]:
                self.set(key, value)
        self.defaults = values
        return True

    def select_source(self, force=False):
        source = self.get("source").strip()
        if not source:
            return False
        try:
            path = Path(source).expanduser().resolve()
            if not force and path == self.loaded_source:
                return True
            path, article = read_article(ArticleOptions(source, footer=None))
            if not self.refresh_defaults(source):
                return False
        except (OSError, ValueError, RuntimeError) as error:
            self.status.set(str(error))
            return False
        self.loaded_source = path
        self.auto_author = article.author or self.defaults["author"]
        self.set("title", article.title)
        self.set("author", self.auto_author)
        self.set("digest", article.digest)
        self.set("cover", article.first_image)
        self.refresh_preview(force=True)
        self.status.set(f"已读取：{path.name}")
        return True

    def refresh_preview(self, force=False):
        directory = self.loaded_source.parent if self.loaded_source else Path.cwd()
        cover = self.get("cover").strip()
        if not force and self.preview_key == (directory, cover):
            return
        self.preview_key = (directory, cover)
        # 切换文件时取消旧轮询，先前下载完成也不会覆盖新封面。
        if self.preview_timer is not None:
            self.root.after_cancel(self.preview_timer)
            self.preview_timer = None
        if self.preview_job:
            self.preview_job.cancel()
            self.preview_job = None
        self.close_cover()
        self.large_cover = None
        self.preview_image = None
        self.preview.configure(image="", cursor="", text="正在加载封面…" if cover else "暂无封面")
        if not cover:
            self.preview.grid_remove()
            return
        self.preview.grid()
        bounds = (int(self.root.winfo_screenwidth() * 0.9), int(self.root.winfo_screenheight() * 0.85))
        self.preview_job = self.preview_pool.submit(load_cover_preview, cover, directory, bounds)
        self.check_preview()

    def check_preview(self):
        if not self.preview_job.done():
            self.preview_timer = self.root.after(100, self.check_preview)
            return
        self.preview_timer = None
        try:
            self.large_cover = self.preview_job.result()
            small = self.large_cover.copy()
            small.thumbnail((240, 104), Image.Resampling.LANCZOS)
            # 只裁剪预览副本，保留原图用于查看和上传。
            mask = Image.new("L", small.size)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, small.width - 1, small.height - 1), radius=8, fill=255)
            rounded = Image.new("RGBA", small.size, t.CARD)
            rounded.paste(small.convert("RGBA"), mask=mask)
            self.preview_image = ImageTk.PhotoImage(rounded, master=self.root)
            self.preview.configure(image=self.preview_image, text="", cursor="hand2")
        except RemoteImageError as error:
            self.preview.configure(text=str(error))
        except Exception:
            self.preview.configure(text="无法预览封面，请检查图片路径或网址。")

    def show_cover(self, _event):
        if self.large_cover is None:
            return
        if self.cover_window is not None:
            self.cover_window.deiconify()
            self.cover_window.lift()
            return
        self.cover_window = tk.Toplevel(self.root)
        self.cover_window.withdraw()
        self.cover_window.title("封面大图")
        self.cover_window.transient(self.root)
        self.large_photo = ImageTk.PhotoImage(self.large_cover, master=self.cover_window)
        ttk.Label(self.cover_window, image=self.large_photo).pack()
        self.cover_window.protocol("WM_DELETE_WINDOW", self.close_cover)
        self.cover_window.bind("<Escape>", self.close_cover)
        center_window(self.cover_window)
        self.cover_window.deiconify()
        self.cover_window.focus_set()

    def close_cover(self, _event=None):
        if self.cover_window is not None:
            self.cover_window.destroy()
            self.cover_window = None
            self.large_photo = None

    def save_form_settings(self):
        settings = {key: self.get(key) for key in self.defaults}
        # 文章署名只属于当前文章。用户主动改写作者时才更新默认署名。
        if self.get("author") == self.auto_author:
            settings["author"] = self.defaults["author"]
        try:
            save_settings(settings, previous=self.defaults)
        except (OSError, ValueError) as error:
            raise ValueError(f"配置保存失败：{error}") from error
        self.defaults = settings
        self.auto_author = self.get("author")

    def ready_to_start(self) -> bool:
        if self.job is not None:
            return False
        if not self.get("source").strip():
            self.status.set("请选择 Markdown 文件。")
            return False
        return self.select_source()

    def start_render(self):
        if not self.ready_to_start():
            return
        try:
            self.save_form_settings()
        except ValueError as error:
            self.status.set(str(error))
            return
        self.begin_job(self.pool.submit(process_article, self.article_options(), None), "正在整理文章…")

    def article_options(self):
        return ArticleOptions(self.get("source"), self.get("output"), self.get("title"),
                              self.get("footer") if self.footer_enabled.get() else None,
                              cover=self.get("cover"))

    def start_drafts(self):
        if self.job is not None:
            return
        selected = [platform for platform, choice in self.platform_choices.items() if choice.get()]
        if not selected:
            self.status.set("请至少选择一个草稿平台。")
            return
        if not self.ready_to_start():
            return
        options = self.article_options()
        # 保存本次提交的表单参数，供队列及单独重试使用。
        draft = DraftOptions(
            appid=self.get("appid"), appsecret=self.get("appsecret"), author=self.get("author"),
            digest=self.get("digest"), cover=options.cover, thumb_media_id=self.get("thumb_media_id"),
        )
        tasks: dict[str, Callable[[], DraftResult]] = {
            "CSDN": lambda: save_csdn_draft(prepare_csdn_article(options), self.job_status.put),
            "知乎": lambda: save_zhihu_draft(prepare_zhihu_article(options), self.job_status.put),
        }
        for platform, save_draft in COMMUNITY_DRAFTS.items():
            tasks[platform] = lambda platform=platform, save_draft=save_draft: save_draft(
                prepare_web_draft_article(options, platform, draft.digest), self.job_status.put,
            )
        self.draft_errors.clear()
        self.draft_warnings.clear()
        if "微信公众号" in selected:
            try:
                self.save_form_settings()
            except ValueError as error:
                self.draft_errors["微信公众号"] = str(error)
            tasks["微信公众号"] = lambda: process_article(options, draft)
        self.draft_tasks = {platform: tasks[platform] for platform in selected}
        self.pending_drafts.extend(selected)
        if not self.results.winfo_manager():
            self.results.pack(fill="x", before=self.more, pady=(8, 0))
        for platform, row in self.rows.items():
            if platform in selected:
                row.grid()
            else:
                row.grid_remove()
        for platform in DRAFT_PLATFORMS:
            self.platform_status[platform].set("等待保存" if platform in selected else "待选择")
            self.platform_actions[platform].grid_remove()
            self.platform_review[platform].grid_remove()
        self.start_next_draft()

    def start_next_draft(self):
        # 逐个启动浏览器流程，避免不同平台的登录窗口同时抢占焦点。
        while self.pending_drafts:
            platform = self.pending_drafts.popleft()
            if platform in self.draft_errors:
                self.show_draft_error(platform, self.draft_errors[platform])
                continue
            self.active_platform = platform
            self.platform_status[platform].set("保存中")
            self.update_progress()
            self.begin_job(self.pool.submit(self.draft_tasks[platform]), f"正在保存{platform}草稿…")
            return
        self.update_progress()
        if self.draft_errors:
            self.status.set("草稿保存已结束。点击失败项的「重试」可查看详情并单独重试。")
        elif self.draft_warnings:
            self.status.set("所选平台的草稿已保存。点击「图片详情」可查看需要核对的图片。")
        else:
            self.status.set("所选平台的草稿已保存。")

    def show_draft_error(self, platform: str, error: str, *, draft_url: str = ""):
        self.draft_errors[platform] = error
        self.platform_status[platform].set("保存失败")
        action = self.platform_actions[platform]
        action.configure(text="重试", command=lambda: self.retry_draft(platform))
        action.grid()
        if draft_url or platform == ALIYUN_PLATFORM:
            review = self.platform_review[platform]
            review.configure(text="打开草稿箱", command=lambda: self.open_draft_box(platform, draft_url))
            review.grid()

    def open_draft_box(self, platform: str, url: str):
        if platform != ALIYUN_PLATFORM:
            if not webbrowser.open_new_tab(url):
                messagebox.showerror("打开草稿箱失败", f"请在浏览器中打开 {url}", parent=self.root)
            return
        # 阿里云草稿箱是网页弹窗，在上传线程复用同一浏览器，避免重复占用配置目录。
        if self.draft_box_job is None:
            self.draft_box_job = self.pool.submit(open_aliyun_draft_box, wait_for_close=False)
            self.root.after(100, self.check_draft_box)

    def check_draft_box(self):
        if not self.draft_box_job.done():
            self.root.after(100, self.check_draft_box)
            return
        error = self.draft_box_job.exception()
        self.draft_box_job = None
        if error:
            messagebox.showerror("打开阿里云草稿箱失败", str(error), parent=self.root)

    def show_image_warnings(self, platform: str):
        messagebox.showinfo(f"{platform}草稿图片",
                            "\n\n".join(self.draft_warnings[platform]), parent=self.root)

    def retry_draft(self, platform: str):
        if self.job is not None:
            return
        if not messagebox.askretrycancel(f"{platform}草稿保存失败", self.draft_errors[platform], parent=self.root):
            return
        del self.draft_errors[platform]
        self.platform_actions[platform].grid_remove()
        self.platform_review[platform].grid_remove()
        self.pending_drafts.append(platform)
        self.start_next_draft()

    def begin_job(self, job, status):
        for button in (self.render, self.publish):
            button.configure(state="disabled")
        self.status.set(status)
        self.job = job
        self.root.after(100, self.check_result)

    def check_result(self):
        # 后台线程通过队列通知窗口，包括首次登录和图片上传进度。
        try:
            while True:
                self.status.set(self.job_status.get_nowait())
        except Empty:
            pass
        if not self.job.done():
            self.root.after(100, self.check_result)
            return
        platform = self.active_platform
        try:
            result = self.job.result()
            if platform is not None:
                url = WECHAT_DRAFTS_URL if isinstance(result, str) else result.url
                action = self.platform_actions[platform]
                action.configure(text="打开草稿箱", command=lambda: self.open_draft_box(platform, url))
                action.grid()
                if isinstance(result, WebDraft) and result.image_warnings:
                    self.draft_warnings[platform] = result.image_warnings
                    self.platform_status[platform].set("已保存，有图片待核对")
                    review = self.platform_review[platform]
                    review.configure(text="图片详情", command=lambda: self.show_image_warnings(platform))
                    review.grid()
                    self.status.set(f"{platform}草稿已保存。点击「图片详情」查看受影响的图片。")
                else:
                    self.platform_status[platform].set("保存成功")
                    self.status.set(result if isinstance(result, str) else f"{platform}草稿已保存：{url}")
            else:
                self.status.set(result)
        except Exception as error:
            self.status.set(str(error))
            if platform is not None:
                self.show_draft_error(platform, str(error), draft_url=getattr(error, "draft_url", ""))
        finally:
            self.job = None
            self.active_platform = None
            if platform is not None:
                self.update_progress()
            if self.pending_drafts:
                self.start_next_draft()
            if self.job is None:
                for button in (self.render, self.publish):
                    button.configure(state="normal")

    def close(self):
        if self.job is not None or self.draft_box_job is not None:
            messagebox.showinfo("文章处理中", "请等当前操作完成后再关闭窗口。", parent=self.root)
            return
        if self.preview_timer is not None:
            self.root.after_cancel(self.preview_timer)
        self.preview_pool.shutdown(wait=False, cancel_futures=True)
        self.pool.submit(close_browsers)
        self.pool.shutdown(wait=False)
        self.root.destroy()


def open_window():
    ctk.set_appearance_mode("light")
    root = ctk.CTk(fg_color=t.BACKGROUND)
    # 由 CustomTkinter 在首次进入事件循环时显示窗口，避免 Windows 下窗口保持隐藏。
    ArticleWindow(root)
    # 根据系统缩放换算可用的逻辑尺寸，避免高 DPI 下底部按钮超出屏幕。
    scale = max(1.0, root.winfo_fpixels("1i") / 96)
    width = min(780, int(root.winfo_screenwidth() / scale) - 48)
    height = min(850, int(root.winfo_screenheight() / scale) - 100)
    root.minsize(min(590, width), min(420, height))
    x = max(0, int((root.winfo_screenwidth() - width * scale) / 2))
    y = max(0, int((root.winfo_screenheight() - height * scale) / 2) - 24)
    root.geometry(f"{width}x{height}+{x}+{y}")
    root.mainloop()
