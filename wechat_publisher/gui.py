from __future__ import annotations

import io
import subprocess
import sys
import tkinter as tk
import webbrowser
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from queue import Empty, SimpleQueue
from tkinter import filedialog, messagebox, ttk

import requests
from PIL import Image, ImageOps, ImageTk

from .aliyun import PLATFORM as ALIYUN_PLATFORM, save_aliyun_draft
from .csdn import CsdnDraft, save_csdn_draft
from .juejin import save_juejin_draft
from .settings import form_defaults, save_settings
from .tencent_cloud import save_tencent_cloud_draft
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
        self.pool = ThreadPoolExecutor(max_workers=1)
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
        self.platform_actions: dict[str, ttk.Button] = {}
        self.platform_review: dict[str, ttk.Button] = {}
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
        outer = ttk.Frame(root, padding=12)
        outer.pack(fill="both", expand=True)
        tabs = ttk.Notebook(outer)
        tabs.pack(fill="both", expand=True)
        article = ttk.Frame(tabs, padding=8)
        account = ttk.Frame(tabs, padding=8)
        tabs.add(article, text="文章")
        tabs.add(account, text="公众号设置")
        for page in (article, account):
            page.columnconfigure(1, weight=1)

        source = self.add_field(article, 0, "source", "Markdown 文件", browse=True)
        source.bind("<FocusOut>", lambda _: self.select_source())
        source.bind("<Return>", lambda _: self.select_source())
        self.add_field(article, 1, "output", "HTML 输出目录", browse=True)
        self.add_field(article, 2, "title", "标题")
        self.add_field(article, 3, "author", "作者")
        self.add_text(article, 4, "digest", "摘要")
        cover = self.add_field(article, 5, "cover", "封面路径或网址", browse=True)
        cover.bind("<Return>", lambda _: self.refresh_preview())
        cover.bind("<FocusOut>", lambda _: self.refresh_preview())
        self.preview = ttk.Label(article, text="暂无封面", wraplength=400)
        self.preview.grid(row=6, column=1, sticky="w")
        self.preview.bind("<Button-1>", self.show_cover)
        ttk.Checkbutton(article, text="添加文末文案", variable=self.footer_enabled).grid(
            row=7, column=1, sticky="w", pady=3)
        self.add_text(article, 8, "footer", "文末文案")
        self.add_field(account, 0, "appid", "AppID")
        self.add_field(account, 1, "appsecret", "AppSecret", secret=True)
        self.add_field(account, 2, "thumb_media_id", "备用封面素材 ID")
        self.refresh_defaults("")

        actions = ttk.Frame(outer)
        actions.pack(fill="x", pady=(8, 4))
        self.render = ttk.Button(actions, text="生成HTML", command=self.start_render)
        self.publish = ttk.Button(actions, text="保存到所选草稿箱", command=self.start_drafts)
        self.render.pack(side="left")
        self.publish.pack(side="left", padx=8)
        platforms = ttk.LabelFrame(outer, text="草稿平台", padding=6)
        platforms.pack(fill="x", pady=(0, 6))
        for column in range(3):
            platforms.columnconfigure(column, weight=1, uniform="draft_platform")
        for index, platform in enumerate(DRAFT_PLATFORMS):
            row, column = divmod(index, 3)
            item = ttk.Frame(platforms, padding=(6, 0))
            item.grid(row=row, column=column, sticky="nw", pady=3)
            selected = tk.BooleanVar(value=False)
            status = tk.StringVar(value="待选择")
            self.platform_choices[platform] = selected
            self.platform_status[platform] = status
            ttk.Checkbutton(item, text=platform, variable=selected).grid(row=0, column=0, sticky="w")
            ttk.Label(item, textvariable=status).grid(row=1, column=0, sticky="w", pady=2)
            action = ttk.Button(item, text="打开草稿箱")
            self.platform_actions[platform] = action
            action.grid(row=2, column=0, sticky="w")
            action.grid_remove()
            review = ttk.Button(item)
            self.platform_review[platform] = review
            review.grid(row=3, column=0, sticky="w")
            review.grid_remove()
        ttk.Label(outer, textvariable=self.status, wraplength=580, justify="left").pack(anchor="w")
        root.protocol("WM_DELETE_WINDOW", self.close)

    def add_field(self, page, row, key, label, *, browse=False, secret=False):
        ttk.Label(page, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10))
        self.fields[key] = tk.StringVar()
        entry = ttk.Entry(page, textvariable=self.fields[key], width=52, show="*" if secret else "")
        entry.grid(row=row, column=1, sticky="ew", pady=3)
        if browse:
            ttk.Button(page, text="浏览…", command=lambda: self.browse(key)).grid(row=row, column=2, padx=(8, 0))
        return entry

    def add_text(self, page, row, key, label):
        ttk.Label(page, text=label).grid(row=row, column=0, sticky="nw", pady=4)
        frame = ttk.Frame(page)
        frame.grid(row=row, column=1, sticky="ew", pady=3)
        frame.columnconfigure(0, weight=1)
        box = tk.Text(frame, height=3, width=52, wrap="word", undo=True)
        box.grid(row=0, column=0, sticky="ew")
        scroll = ttk.Scrollbar(frame, command=box.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        box.configure(yscrollcommand=scroll.set)
        self.text_fields[key] = box
        if key == "digest":
            counter = ttk.Label(frame, text="0字")
            counter.grid(row=1, column=0, columnspan=2, sticky="e")

            def update_count(_event):
                if box.edit_modified():
                    counter.configure(text=f"{len(box.get('1.0', 'end-1c'))}字")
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
        if cover:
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
            small.thumbnail((240, 104))
            self.preview_image = ImageTk.PhotoImage(small, master=self.root)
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
            self.begin_job(self.pool.submit(self.draft_tasks[platform]), f"正在保存{platform}草稿…")
            return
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
        if platform == ALIYUN_PLATFORM:
            # 草稿箱是编辑器内的弹窗，子进程负责打开并维持专用浏览器。
            try:
                subprocess.Popen(
                    [sys.executable, "-m", "wechat_publisher.aliyun"],
                    cwd=Path(__file__).resolve().parent.parent,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError as error:
                messagebox.showerror("打开阿里云草稿箱失败", str(error), parent=self.root)
        else:
            webbrowser.open(url)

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
            button.state(["disabled"])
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
            if self.pending_drafts:
                self.start_next_draft()
            if self.job is None:
                for button in (self.render, self.publish):
                    button.state(["!disabled"])

    def close(self):
        if self.job is not None:
            messagebox.showinfo("文章处理中", "请等当前操作完成后再关闭窗口。", parent=self.root)
            return
        if self.preview_timer is not None:
            self.root.after_cancel(self.preview_timer)
        self.preview_pool.shutdown(wait=False, cancel_futures=True)
        self.pool.shutdown(wait=False)
        self.root.destroy()


def open_window():
    root = tk.Tk()
    root.withdraw()
    ArticleWindow(root)
    center_window(root)
    root.deiconify()
    root.mainloop()
