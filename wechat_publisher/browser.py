from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from threading import local
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from playwright.sync_api import BrowserContext, BrowserType, Page

# 配置随项目移动，平台和浏览器通道仍各自独立。
DATA_DIR = Path(__file__).resolve().parent.parent / ".local-data"
_worker = local()


def enable_browser_reuse() -> None:
    # 同步 Playwright 对象只能在创建它的工作线程使用。
    _worker.contexts = {}


def close_browsers() -> None:
    driver = getattr(_worker, "driver", None)
    if driver is None:
        return
    from playwright.sync_api import Error

    try:
        for context in list(_worker.contexts.values()):
            with suppress(Error):
                context.close()
    finally:
        _worker.contexts.clear()
        _worker.driver = None
        driver.stop()


@contextmanager
def browser_tab(profile: str, launch: Callable[[BrowserType], BrowserContext], *,
                keep_open: bool = False) -> Iterator[Page]:
    from playwright.sync_api import Error, sync_playwright

    contexts = getattr(_worker, "contexts", None)
    # 命令行调用没有桌面窗口管理生命周期，退出时照常释放专用浏览器。
    if contexts is None:
        with sync_playwright() as driver:
            context = launch(driver.chromium)
            try:
                yield context.new_page()
            finally:
                context.close()
        return

    if getattr(_worker, "driver", None) is None:
        _worker.driver = sync_playwright().start()
    context = contexts.get(profile)
    page = None
    if context is not None:
        try:
            page = context.new_page()
        except Error:
            # 用户可能在两次操作之间手动关闭了窗口。仅在打开工作页前重建。
            contexts.pop(profile, None)
            with suppress(Error):
                context.close()
    # 只记录首次启动时的空白页，不能把用户后来新建的空白标签页当作工作页。
    blank_urls = {"about:blank", "chrome://newtab/", "edge://newtab/"}
    startup_tabs = []
    if page is None:
        context = launch(_worker.driver.chromium)
        contexts[profile] = context
        startup_tabs = [tab for tab in context.pages if tab.url in blank_urls]
    try:
        if page is None:
            page = context.new_page()
        page.bring_to_front()
        yield page
    except BaseException:
        keep_open = False
        raise
    finally:
        # 先关闭工作页，再检查启动页是否已被用户或恢复的会话导航到其他地址。
        if not keep_open and page is not None and not page.is_closed():
            with suppress(Error):
                page.close()
        for tab in startup_tabs:
            if not tab.is_closed() and tab.url in blank_urls:
                with suppress(Error):
                    tab.close()

        # 草稿箱和用户打开的页面继续复用。最后一个标签页关闭后释放专用窗口。
        if not context.pages:
            with suppress(Error):
                context.close()
            contexts.pop(profile, None)
