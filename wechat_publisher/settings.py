import io
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from dotenv import dotenv_values
from dotenv.parser import parse_stream


PROJECT_ENV = Path(__file__).resolve().parents[1] / ".env"
SETTING_KEYS = {
    "appid": "WECHAT_APPID", "appsecret": "WECHAT_APPSECRET",
    "author": "WECHAT_AUTHOR", "thumb_media_id": "WECHAT_THUMB_MEDIA_ID",
    "footer": "WECHAT_FOOTER_TEXT", "footer_enabled": "WECHAT_FOOTER_ENABLED",
}


def form_defaults(source: str = "", *, project_env: Path = PROJECT_ENV) -> dict[str, str]:
    # 项目配置优先，确保用户保存的设置在下次打开时仍然生效。
    values = dict(os.environ)
    # 文末文案只从配置文件预填，缺失时留空供用户编辑。
    values.pop(SETTING_KEYS["footer"], None)
    other_files = [Path.cwd() / ".env"]
    if source:
        other_files.append(Path(source).expanduser().resolve().parent / ".env")
    for path in other_files:
        if path != project_env:
            for key, value in dotenv_values(path, encoding="utf-8-sig").items():
                if value is not None:
                    values.setdefault(key, value)
    project = dotenv_values(project_env, encoding="utf-8-sig", interpolate=False)
    values.update({key: value for key, value in project.items() if value is not None})
    defaults = {name: values.get(key, "") for name, key in SETTING_KEYS.items()}
    flag = values.get(SETTING_KEYS["footer_enabled"], "true").strip().lower()
    if flag not in {"1", "true", "yes", "on", "0", "false", "no", "off"}:
        raise ValueError("WECHAT_FOOTER_ENABLED 需要填写 true 或 false。")
    defaults["footer_enabled"] = "true" if flag in {"1", "true", "yes", "on"} else "false"
    return defaults


def _assignment(key: str, value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"{key}='{escaped}'"


def _assignment_suffix(raw: str) -> str:
    rhs = raw.partition("=")[2]
    quoted = re.match(r"""[ \t]*(?:'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")""", rhs, re.S)
    if quoted:
        return rhs[quoted.end():]
    comment = re.search(r"[ \t]+#[^\n]*\n?\Z", raw)
    if comment:
        return comment[0]
    return "\n" if raw.endswith("\n") else ""


def save_settings(values: dict[str, str], *, previous: dict[str, str] | None = None,
                  project_env: Path = PROJECT_ENV) -> None:
    """一次替换整份配置，保留其他键、空行及注释。"""
    original = project_env.read_text(encoding="utf-8-sig") if project_env.exists() else ""
    updates = {SETTING_KEYS[name]: value for name, value in values.items()}
    changed = {SETTING_KEYS[name] for name, value in values.items()
               if previous is None or previous.get(name) != value}
    lines = []
    seen = set()
    for binding in parse_stream(io.StringIO(original)):
        raw = binding.original.string
        key = binding.key
        if key in updates:
            seen.add(key)
            if key in changed and updates[key] != binding.value:
                # 引号内的 # 是值的一部分；只保留赋值结束后的行尾注释。
                raw = re.match(r"\s*", raw)[0] + _assignment(key, updates[key]) + _assignment_suffix(raw)
        lines.append(raw)
    content = "".join(lines)
    missing = [_assignment(key, value) for key, value in updates.items() if key not in seen]
    if missing:
        if content and not content.endswith("\n"):
            content += "\n"
        content += "\n".join(missing) + "\n"
    if content == original and project_env.exists():
        return
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=project_env.parent,
                                prefix=".env-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
        temporary.replace(project_env)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)
