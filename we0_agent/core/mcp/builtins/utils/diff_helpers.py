import difflib
import re
from pathlib import Path


def _normalize_for_unified_diff(content: str) -> str:
    if not content:
        return content
    if content.endswith("\n"):
        return content
    return f"{content}\n"


def trim_diff(diff: str) -> str:
    """
    去除 diff 中的公共缩进

    Args:
        diff: 原始 diff 字符串

    Returns:
        去除公共缩进后的 diff 字符串
    """
    lines = diff.split("\n")
    content_lines = [
        line for line in lines
        if (line.startswith("+") or line.startswith("-") or line.startswith(" "))
           and not line.startswith("---")
           and not line.startswith("+++")
    ]

    if len(content_lines) == 0:
        return diff

    min_indent: int | None = None
    for line in content_lines:
        content = line[1:]  # 去掉第一个字符 (+/-/空格)
        if content.strip():  # 如果 trim 后不为空
            match = re.match(r'^(\s*)', content)
            if match:
                indent = len(match.group(1))
                min_indent = indent if min_indent is None else min(min_indent, indent)

    if min_indent is None or min_indent == 0:
        return diff

    trimmed_lines = []
    for line in lines:
        if ((line.startswith("+") or line.startswith("-") or line.startswith(" "))
                and not line.startswith("---")
                and not line.startswith("+++")):
            prefix = line[0]
            content = line[1:]
            trimmed_lines.append(prefix + content[min_indent:])
        else:
            trimmed_lines.append(line)

    return "\n".join(trimmed_lines)


def generate_diff(content_old: str, content_new: str, filepath: Path) -> str:
    """
    生成两个内容之间的 unified diff

    Args:
        content_old: 旧内容
        content_new: 新内容
        filepath: 文件路径（用于 diff 头部显示）

    Returns:
        diff 字符串（已去除公共缩进）
    """
    old_lines = _normalize_for_unified_diff(content_old).splitlines(keepends=True)
    new_lines = _normalize_for_unified_diff(content_new).splitlines(keepends=True)
    diff_lines = list(difflib.unified_diff(
        old_lines,
        new_lines,
        fromfile=filepath.as_posix(),
        tofile=filepath.as_posix(),
        lineterm='\n'
    ))
    diff = ''.join(diff_lines)
    return trim_diff(diff)
