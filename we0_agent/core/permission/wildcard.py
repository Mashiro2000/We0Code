"""Wildcard pattern matching."""
import re
import sys


def match(string: str, pattern: str) -> bool:
    """Match string against wildcard pattern."""
    if string:
        string = string.replace("\\", "/")
    if pattern:
        pattern = pattern.replace("\\", "/")

    escaped = re.sub(r"[.+^${}()|[\]\\]", lambda m: "\\" + m.group(), pattern)
    escaped = escaped.replace("*", ".*")
    escaped = escaped.replace("?", ".")

    if escaped.endswith(" .*"):
        escaped = escaped[:-3] + "( .*)?"

    flags = re.DOTALL
    if sys.platform == "win32":
        flags |= re.IGNORECASE

    return bool(re.fullmatch(escaped, string, flags))
