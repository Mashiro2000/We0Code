from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit


class WebPermissionScope:
    _WE0_DOMAIN_SUFFIX = ".we0.ai"
    _WE0_WILDCARD_HOST = "*.we0.ai"

    @staticmethod
    def normalize_url(url: str) -> str:
        normalized = url.strip()
        if not normalized:
            return ""

        parsed = urlsplit(normalized)
        if not parsed.scheme or not parsed.netloc:
            return normalized

        path = parsed.path or "/"
        return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment))

    @staticmethod
    def always_patterns(url: str) -> list[str]:
        normalized = WebPermissionScope.normalize_url(url)
        if not normalized:
            return []

        parsed = urlsplit(normalized)
        if not parsed.scheme or not parsed.netloc:
            return [normalized]

        hostname = (parsed.hostname or "").strip().lower()
        if hostname.endswith(WebPermissionScope._WE0_DOMAIN_SUFFIX):
            return [urlunsplit((parsed.scheme, WebPermissionScope._WE0_WILDCARD_HOST, "/*", "", ""))]

        return [normalized]

    @staticmethod
    def scope_label(patterns: list[str]) -> str | None:
        for pattern in patterns:
            label = WebPermissionScope._scope_label_for_pattern(pattern)
            if label:
                return label
        return None

    @staticmethod
    def _scope_label_for_pattern(pattern: str) -> str | None:
        normalized = pattern.strip()
        if not normalized:
            return None

        parsed = urlsplit(normalized)
        if not parsed.scheme or not parsed.netloc:
            return None

        return f"{parsed.scheme}://{parsed.netloc}"
