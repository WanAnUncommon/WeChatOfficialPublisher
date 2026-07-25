from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

from .renderer import DEFAULT_FOOTER_TEXT, render_markdown
from .wechat import WeChatClient, WeChatError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wechat-publish",
        description="将 Markdown 排版为 HTML，并发布到微信公众号草稿箱。",
    )
    parser.add_argument("markdown_file", type=Path, help="Markdown 文件地址")
    parser.add_argument("--output", type=Path, help="HTML 输出地址，默认与 Markdown 同名")
    parser.add_argument("--title", help="覆盖 Markdown 一级标题")
    parser.add_argument("--author", help="作者，默认读取 WECHAT_AUTHOR")
    parser.add_argument("--digest", help="摘要，默认从正文纯文本截取")
    parser.add_argument(
        "--cover",
        help="封面图片地址；未提供时使用正文首图或 WECHAT_THUMB_MEDIA_ID",
    )
    parser.add_argument(
        "--render-only",
        action="store_true",
        help="仅生成 HTML，不调用微信接口",
    )
    return parser


def _load_environment(source_path: Path) -> None:
    project_root = Path(__file__).resolve().parents[1]
    candidates = [project_root / ".env", Path.cwd() / ".env", source_path.parent / ".env"]
    loaded: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved not in loaded and resolved.is_file():
            load_dotenv(resolved, override=False)
            loaded.add(resolved)


def _environment_flag(name: str, *, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default

    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} 必须是 true/false、yes/no、on/off 或 1/0")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    source_path = args.markdown_file.expanduser().resolve()

    try:
        if not source_path.is_file():
            raise ValueError(f"找不到 Markdown 文件：{source_path}")
        if source_path.suffix.lower() not in {".md", ".markdown"}:
            raise ValueError(f"输入文件不是 Markdown 文件：{source_path}")

        _load_environment(source_path)
        footer_enabled = _environment_flag("WECHAT_FOOTER_ENABLED", default=True)
        footer_text = os.getenv("WECHAT_FOOTER_TEXT", DEFAULT_FOOTER_TEXT)
        markdown_text = source_path.read_text(encoding="utf-8-sig")
        rendered = render_markdown(
            markdown_text,
            source_path=source_path,
            title_override=args.title,
            footer_text=footer_text if footer_enabled else None,
        )

        output_path = (
            args.output.expanduser().resolve()
            if args.output
            else source_path.with_suffix(".html")
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(rendered.full_html, encoding="utf-8")
        print(f"HTML 已生成：{output_path}")

        if args.render_only:
            print("已按 --render-only 跳过微信发布。")
            return 0

        appid = os.getenv("WECHAT_APPID", "").strip()
        appsecret = os.getenv("WECHAT_APPSECRET", "").strip()
        author = args.author if args.author is not None else os.getenv("WECHAT_AUTHOR", "")
        digest = args.digest if args.digest is not None else rendered.digest
        thumb_media_id = os.getenv("WECHAT_THUMB_MEDIA_ID", "")

        client = WeChatClient(appid, appsecret)
        media_id = client.publish_draft(
            title=rendered.title,
            content=rendered.body_html,
            base_dir=source_path.parent,
            author=author,
            digest=digest,
            cover_source=args.cover,
            thumb_media_id=thumb_media_id,
        )
        print(f"微信草稿创建成功，media_id：{media_id}")
        return 0
    except (OSError, UnicodeError, ValueError, WeChatError, requests.RequestException) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


def run() -> None:
    raise SystemExit(main())
