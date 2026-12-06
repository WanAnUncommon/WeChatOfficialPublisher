from __future__ import annotations

import html
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from urllib.parse import urlsplit

import markdown
from bs4 import BeautifulSoup

from .csdn import CsdnArticle
from .renderer import RenderedArticle, _article_header, _clean_fragment, render_markdown
from .wechat import WeChatClient
from .web_drafts import WebDraftArticle
from .zhihu import ZhihuArticle


@dataclass(frozen=True)
class ArticleOptions:
    source: str
    output_dir: str = ""
    title: str = ""
    footer: str | None = None
    cover: str = ""


@dataclass(frozen=True)
class DraftOptions:
    appid: str
    appsecret: str = field(repr=False)
    author: str = ""
    digest: str = ""
    cover: str = ""
    thumb_media_id: str = ""


@dataclass(frozen=True)
class PreparedArticle:
    source: Path
    output: Path
    article: RenderedArticle


def _read_source(options: ArticleOptions) -> tuple[Path, str]:
    if not options.source.strip():
        raise ValueError("请选择 Markdown 文件。")
    source = Path(options.source.strip()).expanduser().resolve()
    if not source.is_file():
        raise ValueError(f"找不到 Markdown 文件：{source}")
    if source.suffix.lower() not in {".md", ".markdown"}:
        raise ValueError("请选择 .md 或 .markdown 文件。")
    return source, source.read_text(encoding="utf-8-sig")


def read_article(options: ArticleOptions) -> tuple[Path, RenderedArticle]:
    source, markdown_text = _read_source(options)
    article = render_markdown(
        markdown_text, source_path=source,
        title_override=options.title.strip() or None, footer_text=options.footer,
    )
    return source, article


def _prepare_markdown_draft(options: ArticleOptions, platform: str) -> tuple[Path, str, str]:
    source, text = _read_source(options)
    _, body = _article_header(text)
    title = " ".join(options.title.split())
    if not title:
        # 未填标题时沿用原有的元数据、一级标题和文件名回退规则。
        title = " ".join(render_markdown(text, source_path=source).title.split())
    if not body.strip():
        raise ValueError(f"{platform}草稿正文不能为空。")
    footer = (options.footer or "").strip()
    if footer:
        lines = "<br>".join(html.escape(line) for line in footer.splitlines())
        body = body.rstrip("\n") + f"\n\n<strong>{lines}</strong>\n"
    return source, title, body


def prepare_csdn_article(options: ArticleOptions) -> CsdnArticle:
    return CsdnArticle(*_prepare_markdown_draft(options, "CSDN "))


def prepare_web_draft_article(options: ArticleOptions, platform: str, digest: str = "") -> WebDraftArticle:
    source, title, body = _prepare_markdown_draft(options, platform)
    return WebDraftArticle(source, title, body, cover=options.cover.strip(), digest=digest.strip())


def prepare_zhihu_article(options: ArticleOptions) -> ZhihuArticle:
    source, text = _read_source(options)
    header, body = _article_header(text)
    # 知乎使用富文本结构，直接从 Markdown 生成正文，保留代码块和表格。
    converted = markdown.markdown(body, extensions=["extra", "sane_lists"], output_format="html5")
    fragment, detected_title = _clean_fragment(converted)
    title = (options.title.strip() or header.get("title") or detected_title or source.stem).strip()
    if not title:
        raise ValueError("知乎草稿标题不能为空。")
    content = BeautifulSoup(fragment, "html.parser")
    if not content.get_text(strip=True) and not content.find("img", src=True):
        raise ValueError("知乎草稿正文不能为空。")
    footer = (options.footer or "").strip()
    if footer:
        lines = "<br>".join(html.escape(line) for line in footer.splitlines())
        fragment += f"<p><strong>{lines}</strong></p>"
    return ZhihuArticle(source, title, fragment, cover=options.cover.strip())


def prepare_article(options: ArticleOptions) -> PreparedArticle:
    source, article = read_article(options)
    directory = Path(options.output_dir.strip()).expanduser().resolve() if options.output_dir.strip() else source.parent
    directory.mkdir(parents=True, exist_ok=True)
    full_html = article.full_html
    if directory != source.parent:
        # 导出到其他目录时仍能预览原文的相对图片，上传用的正文保持原路径。
        soup = BeautifulSoup(full_html, "html.parser")
        for image in soup.select("img[src]"):
            src = str(image["src"])
            if src and not urlsplit(src).scheme and not src.startswith("//"):
                image["src"] = (source.parent / src).resolve().as_uri()
        full_html = str(soup)
    for index in count():
        suffix = f" ({index})" if index else ""
        output = directory / f"{source.stem}{suffix}.html"
        try:
            stream = output.open("x", encoding="utf-8")
        except FileExistsError:
            continue
        # 独占创建避免多个窗口覆盖同名文件，写入失败时清理未完成的输出。
        try:
            with stream:
                stream.write(full_html)
        except OSError:
            output.unlink(missing_ok=True)
            raise
        return PreparedArticle(source, output, article)


def upload_article(prepared: PreparedArticle, options: DraftOptions) -> str:
    client = WeChatClient(options.appid.strip(), options.appsecret.strip())
    return client.publish_draft(
        title=prepared.article.title, content=prepared.article.body_html,
        base_dir=prepared.source.parent, author=options.author.strip(),
        digest=options.digest.strip() or prepared.article.digest,
        cover_source=None if options.cover.strip() == prepared.article.first_image else options.cover.strip() or None,
        thumb_media_id=options.thumb_media_id.strip(),
    )
