from pathlib import Path

import customtkinter as ctk
from PIL import Image, ImageDraw
from tkinterdnd2 import COPY, DND_FILES, REFUSE_DROP

from . import theme as t


def label(parent, text, font=t.FONT, color=t.TEXT, **options):
    return ctk.CTkLabel(parent, text=text, font=font, text_color=color, height=22, **options)


def button(parent, text, command, *, primary=False, link=False, width=80):
    return ctk.CTkButton(
        parent, text=text, command=command, font=t.FONT, width=width, height=30 if link else 40,
        corner_radius=8, fg_color=t.BLUE if primary else ("transparent" if link else t.BACKGROUND),
        hover_color=t.HOVER if primary else t.TINT, text_color=t.CARD if primary else (t.HOVER if link else t.TEXT),
    )


def card(parent):
    frame = ctk.CTkFrame(parent, fg_color=t.CARD, corner_radius=12)
    frame.columnconfigure(1, weight=1)
    frame.pack(fill="x", pady=(6, 0))
    return frame


def field(parent, row, title, variable, *, secret=False):
    label(parent, title).grid(row=row, column=0, sticky="w", padx=16, pady=7)
    entry = ctk.CTkEntry(parent, textvariable=variable, show="•" if secret else "", font=t.FONT,
                         height=34, fg_color=t.CARD, border_width=1, border_color=t.CARD, text_color=t.TEXT)
    entry.grid(row=row, column=1, sticky="ew", padx=(0, 12), pady=5)
    entry.bind("<FocusIn>", lambda _: entry.configure(border_color=t.BLUE))
    entry.bind("<FocusOut>", lambda _: entry.configure(border_color=t.CARD))
    return entry


def divider(parent, row):
    ctk.CTkFrame(parent, height=1, fg_color=t.LINE).grid(row=row, column=0, columnspan=4, sticky="ew", padx=16)


class SourceCard(ctk.CTkFrame):
    """文件选择、拖放和手动路径共用同一个变量及读取流程。"""

    def __init__(self, parent, source, browse, load, status, can_drop):
        super().__init__(parent, fg_color=t.CARD, corner_radius=12)
        self.source = source
        self.load = load
        self.status = status
        self.columnconfigure(0, weight=1)
        self.pick = button(self, "", browse, link=True)
        # 在高分辨率画布上绘制文件图标，缩放时不依赖系统符号字体。
        icon = Image.new("RGBA", (64, 64))
        pen = ImageDraw.Draw(icon)
        pen.line([(12, 5), (37, 5), (52, 20), (52, 59), (12, 59), (12, 5)], fill=t.BLUE, width=4)
        pen.line([(36, 5), (36, 21), (52, 21)], fill=t.BLUE, width=4)
        for y in (32, 43):
            pen.line([(21, y), (43, y)], fill=t.BLUE, width=4)
        self.pick.configure(image=ctk.CTkImage(light_image=icon, size=(22, 22)))
        self.pick.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 0))
        label(self, "文件路径", t.SMALL, t.MUTED).grid(row=1, column=0, sticky="w", padx=16, pady=(0, 12))
        self.path = ctk.CTkEntry(self, textvariable=source, font=t.SMALL, justify="center", border_width=0,
                                 fg_color=t.BACKGROUND, text_color=t.TEXT)
        self.path.grid(row=1, column=0, sticky="ew", padx=(84, 16), pady=(0, 12))
        self.path.bind("<Return>", lambda _: load())
        self.path.bind("<FocusOut>", lambda _: load())
        self.prompt = "拖入 Markdown 文件或点击选择" if can_drop else "点击选择 Markdown 文件"
        source.trace_add("write", self.refresh)
        self.refresh()
        if can_drop:
            self.drop_target_register(DND_FILES)
            self.dnd_bind("<<Drop>>", self.drop)

    def refresh(self, *_):
        path = self.source.get().strip()
        name = Path(path).name
        if len(name) > 35:
            name = name[:20] + "…" + name[-12:]
        self.pick.configure(text=f"{name}    ·    更换" if path else self.prompt, height=32 if path else 56)

    def drop(self, event):
        # Tcl 文件列表会为包含空格的路径加上花括号。
        paths = self.tk.splitlist(event.data)
        if len(paths) != 1 or Path(paths[0]).suffix.lower() not in {".md", ".markdown"}:
            self.status.set("请每次拖入一个 .md 或 .markdown 文件。")
            return REFUSE_DROP
        self.source.set(paths[0])
        self.load(force=True)
        return COPY


class PlatformButton(ctk.CTkButton):
    def __init__(self, parent, name, choice, changed):
        self.name = name
        self.choice = choice

        def toggle():
            choice.set(not choice.get())
            changed()

        super().__init__(parent, command=toggle, font=t.FONT, height=36, width=100, corner_radius=18,
                         hover_color="#DCEBFF")
        choice.trace_add("write", self.refresh)
        self.refresh()

    def refresh(self, *_):
        selected = self.choice.get()
        self.configure(text=("✓  " if selected else "") + self.name, fg_color=t.TINT if selected else t.CARD,
                       text_color=t.HOVER if selected else t.TEXT)
