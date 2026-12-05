from __future__ import annotations

import io
import tkinter as tk
import webbrowser
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from queue import Empty, SimpleQueue
from tkinter import filedialog, messagebox, ttk

import requests
from PIL import Image, ImageOps, ImageTk

from .csdn import CsdnDraft, save_csdn_draft
from .settings import form_defaults, save_settings
from .workflow import ArticleOptions, DraftOptions, prepare_article, prepare_csdn_article, read_article, upload_article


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
    if source.lower().startswith(("https://", "http://")):
        # 限制预览下载量，避免仅选择文章就把大文件全部读入内存。
        with requests.get(source, stream=True, timeout=(4, 8)) as response:
            response.raise_for_status()
            data = io.BytesIO()
            for chunk in response.iter_content(64 * 1024):
                if data.tell() + len(chunk) > 12 * 1024 * 1024:
                    raise ValueError("图片过大")
                data.write(chunk)
            data.seek(0)
        location = data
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
        self.job: Future[str] | Future[CsdnDraft] | None = None
        self.job_status: SimpleQueue[str] = SimpleQueue()
        self.csdn_url = ""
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
        self.preview = ttk.Label(article, text="暂无封面")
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
        self.render = ttk.Button(actions, text="生成HTML", command=lambda: self.start(False))
        self.upload = ttk.Button(actions, text="上传到微信草稿箱", command=lambda: self.start(True))
        self.csdn = ttk.Button(actions, text="保存到 CSDN 草稿箱", command=self.start_csdn)
        self.open_csdn = ttk.Button(actions, text="打开 CSDN 草稿", command=self.open_csdn_draft)
        self.render.pack(side="left")
        self.upload.pack(side="left", padx=8)
        self.csdn.pack(side="left")
        ttk.Label(outer, textvariable=self.status, wraplength=580, justify="left").pack(anchor="w")
        root.protocol("WM_DELETE_WINDOW", self.close)

    def add_field(self, page, row, key, label, *, browse=False, secret=False):
        ttk.Label(page, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10))
        self.fields[key] = tk.StringVar()
        entry = ttk.Entry(page, textvariable=self.fields[key], width=52, show="*" if secret else "")
        entry.grid(row=row, column=1, sticky="ew", pady=3)
        if browse:
            ttk.Button(page, text="浏览…", command=lambda: self.browse(key)).grid(
                row=row, column=2, padx=(8, 0))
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
        self.cover_window.title("封面大图")
        self.cover_window.transient(self.root)
        self.large_photo = ImageTk.PhotoImage(self.large_cover, master=self.cover_window)
        ttk.Label(self.cover_window, image=self.large_photo).pack()
        self.cover_window.protocol("WM_DELETE_WINDOW", self.close_cover)
        self.cover_window.bind("<Escape>", self.close_cover)
        self.cover_window.focus_set()

    def close_cover(self, _event=None):
        if self.cover_window is not None:
            self.cover_window.destroy()
            self.cover_window = None
            self.large_photo = None

    def start(self, upload: bool):
        if self.job is not None:
            return
        if not self.get("source").strip():
            self.status.set("请选择 Markdown 文件。")
            return
        if not self.select_source():
            return
        settings = {key: self.get(key) for key in self.defaults}
        # 文章署名只属于当前文章。用户主动改写作者时才更新默认署名。
        if self.get("author") == self.auto_author:
            settings["author"] = self.defaults["author"]
        try:
            save_settings(settings, previous=self.defaults)
        except (OSError, ValueError) as error:
            self.status.set(f"配置保存失败：{error}")
            return
        self.defaults = settings
        self.auto_author = self.get("author")
        article = self.article_options()
        draft = None
        if upload:
            draft = DraftOptions(
                appid=self.get("appid"), appsecret=self.get("appsecret"), author=self.get("author"),
                digest=self.get("digest"), cover=self.get("cover"), thumb_media_id=self.get("thumb_media_id"),
            )
        self.begin_job(
            self.pool.submit(process_article, article, draft),
            "正在整理并上传文章…" if upload else "正在整理文章…",
        )

    def article_options(self):
        return ArticleOptions(self.get("source"), self.get("output"), self.get("title"),
                              self.get("footer") if self.footer_enabled.get() else None)

    def start_csdn(self):
        if self.job is not None:
            return
        if not self.get("source").strip():
            self.status.set("请选择 Markdown 文件。")
            return
        if not self.select_source():
            return
        options = self.article_options()

        def save():
            return save_csdn_draft(prepare_csdn_article(options), self.job_status.put)

        self.begin_job(self.pool.submit(save), "正在准备 CSDN 草稿…")

    def begin_job(self, job, status):
        self.csdn_url = ""
        self.open_csdn.pack_forget()
        for button in (self.render, self.upload, self.csdn):
            button.state(["disabled"])
        self.status.set(status)
        self.job = job
        self.root.after(100, self.check_result)

    def open_csdn_draft(self):
        if self.csdn_url:
            webbrowser.open(self.csdn_url)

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
        try:
            result = self.job.result()
            if isinstance(result, CsdnDraft):
                self.csdn_url = result.url
                self.open_csdn.pack(side="left", padx=(8, 0))
                self.status.set(f"CSDN 草稿已保存：{result.url}")
            else:
                self.status.set(result)
        except Exception as error:
            self.status.set(str(error))
        finally:
            self.job = None
            for button in (self.render, self.upload, self.csdn):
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
    ArticleWindow(root)
    root.mainloop()
