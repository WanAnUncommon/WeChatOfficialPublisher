from __future__ import annotations

import html
import re
from dataclasses import dataclass
from pathlib import Path

import markdown
from bs4 import BeautifulSoup


TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "article.html"
DEFAULT_FOOTER_TEXT = (
    "感谢你读到这里，如果觉得不错，随手点个赞吧，如果想第一时间收到推送，"
    "点个星标⭐～，我们，下次再见。"
)


@dataclass(frozen=True)
class RenderedArticle:
    title: str
    digest: str
    body_html: str
    full_html: str


def _remove_media_blocks(css_text: str) -> str:
    output: list[str] = []
    index = 0
    while index < len(css_text):
        media_start = css_text.find("@media", index)
        if media_start < 0:
            output.append(css_text[index:])
            break
        output.append(css_text[index:media_start])
        brace_start = css_text.find("{", media_start)
        if brace_start < 0:
            break
        depth = 1
        cursor = brace_start + 1
        while cursor < len(css_text) and depth:
            if css_text[cursor] == "{":
                depth += 1
            elif css_text[cursor] == "}":
                depth -= 1
            cursor += 1
        index = cursor
    return "".join(output)


def _parse_css(css_text: str) -> list[tuple[str, dict[str, str]]]:
    css_text = re.sub(r"/\*.*?\*/", "", css_text, flags=re.DOTALL)
    css_text = _remove_media_blocks(css_text)
    rules: list[tuple[str, dict[str, str]]] = []

    for selector_block, declaration_block in re.findall(
        r"([^{}]+)\{([^{}]+)\}", css_text
    ):
        declarations: dict[str, str] = {}
        for declaration in declaration_block.split(";"):
            if ":" not in declaration:
                continue
            name, value = declaration.split(":", 1)
            if name.strip() and value.strip():
                declarations[name.strip()] = value.strip()

        for raw_selector in selector_block.split(","):
            selector = raw_selector.strip()
            if declarations and selector and "::" not in selector and ":hover" not in selector:
                rules.append((selector, declarations))
    return rules


def _read_style(style_value: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for declaration in style_value.rstrip(";").split(";"):
        if ":" not in declaration:
            continue
        name, value = declaration.split(":", 1)
        if name.strip() and value.strip():
            result[name.strip()] = value.strip()
    return result


def _inline_styles(body_html: str, css_rules: list[tuple[str, dict[str, str]]]) -> str:
    soup = BeautifulSoup(f"<div id=\"wechat-render-root\">{body_html}</div>", "html.parser")
    root = soup.select_one("#wechat-render-root")
    if root is None:
        return body_html

    for selector, declarations in css_rules:
        try:
            elements = root.select(selector)
        except Exception:
            continue
        for element in elements:
            style = _read_style(element.get("style", ""))
            style.update(declarations)
            element["style"] = "; ".join(
                f"{name}: {value}" for name, value in style.items()
            )

    return "".join(str(child) for child in root.children)


def _clean_fragment(body_html: str) -> tuple[str, str | None]:
    soup = BeautifulSoup(body_html, "html.parser")
    first_heading = soup.find("h1")
    detected_title = first_heading.get_text(" ", strip=True) if first_heading else None
    if first_heading:
        first_heading.decompose()

    for tag in soup.find_all(["script", "style"]):
        tag.decompose()
    for tag in soup.find_all(True):
        for attribute in list(tag.attrs):
            if attribute.lower().startswith("on"):
                del tag.attrs[attribute]

    return str(soup), detected_title


def _plain_text_digest(body_html: str, limit: int = 100) -> str:
    text = BeautifulSoup(body_html, "html.parser").get_text(" ", strip=True)
    text = re.sub(r"\s+", " ", text)
    return text[:limit]


def render_markdown(
    markdown_text: str,
    *,
    source_path: str | Path,
    title_override: str | None = None,
    footer_text: str | None = DEFAULT_FOOTER_TEXT,
) -> RenderedArticle:
    source = Path(source_path)
    converted = markdown.markdown(
        markdown_text,
        extensions=["extra", "sane_lists"],
        output_format="html5",
    )
    cleaned, detected_title = _clean_fragment(converted)
    title = (title_override or detected_title or source.stem).strip()
    if not title:
        raise ValueError("文章标题不能为空")

    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    style_match = re.search(r"<style>(.*?)</style>", template, flags=re.DOTALL)
    css_rules = _parse_css(style_match.group(1)) if style_match else []
    digest = _plain_text_digest(cleaned)
    footer = footer_text.strip() if footer_text is not None else ""
    if footer:
        cleaned += f"<p><strong>{html.escape(footer)}</strong></p>"

    body_html = _inline_styles(cleaned, css_rules)
    body_html = re.sub(r">\s+<", "><", body_html).strip()

    full_html = template.replace("{{ title }}", html.escape(title, quote=True))
    full_html = full_html.replace("{{ content }}", body_html)
    return RenderedArticle(
        title=title,
        digest=digest,
        body_html=body_html,
        full_html=full_html,
    )

