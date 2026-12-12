import tkinter as tk

import customtkinter as ctk

from . import theme as t
from .widgets import button, card, divider, field, label

ACCOUNT_FIELDS = {"appid": "AppID", "appsecret": "AppSecret", "thumb_media_id": "备用封面素材 ID"}


def show_settings(root, fields):
    dialog = ctk.CTkToplevel(root, fg_color=t.BACKGROUND)
    dialog.title("公众号设置")
    dialog.transient(root)
    dialog.resizable(False, False)
    body = ctk.CTkFrame(dialog, fg_color="transparent")
    body.pack(padx=24, pady=20)
    label(body, "公众号设置", t.SECTION).pack(anchor="w")
    panel = card(body)
    # 使用独立副本，取消或关闭窗口时丢弃未应用的编辑。
    values = {}
    for index, (key, title) in enumerate(ACCOUNT_FIELDS.items()):
        values[key] = tk.StringVar(dialog, fields[key].get())
        if index:
            divider(panel, index * 2 - 1)
        field(panel, index * 2, title, values[key], secret=key == "appsecret").configure(width=320)

    def apply_settings():
        for key, value in values.items():
            fields[key].set(value.get())
        dialog.destroy()

    label(body, "应用后，在生成 HTML 或保存微信草稿时写入配置文件。", t.SMALL, t.MUTED).pack(anchor="w", pady=14)
    button(body, "应用", apply_settings, primary=True).pack(side="right")
    button(body, "取消", dialog.destroy).pack(side="right", padx=10)
    dialog.bind("<Escape>", lambda _: dialog.destroy())
    dialog.update_idletasks()
    x = root.winfo_rootx() + (root.winfo_width() - dialog.winfo_reqwidth()) // 2
    y = root.winfo_rooty() + (root.winfo_height() - dialog.winfo_reqheight()) // 2
    dialog.geometry(f"+{max(0, x)}+{max(0, y)}")
    if not dialog.winfo_viewable():
        dialog.wait_visibility()
    dialog.grab_set()
