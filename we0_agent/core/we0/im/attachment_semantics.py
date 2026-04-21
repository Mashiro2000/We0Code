from __future__ import annotations

import base64
from pathlib import Path
from typing import Sequence

from we0_agent.core.we0.im.models import IMAttachment


class TelegramAttachmentSemantics:
    @staticmethod
    def attachment_hint(attachments: Sequence[IMAttachment]) -> str:
        if not attachments:
            return ""
        first = attachments[0]
        if bool(first.metadata.get("telegram_image_document")):
            filename = str(first.filename or "").strip()
            return f"[file attached: {filename}]" if filename else "[file attached]"
        if first.kind == "image":
            return "[photo attached]"
        if first.kind == "video":
            return "[video attached]"
        if first.kind in {"audio", "voice"}:
            return "[voice message]"
        filename = str(first.filename or "").strip()
        return f"[file attached: {filename}]" if filename else "[file attached]"

    @staticmethod
    def image_content_blocks(attachments: Sequence[IMAttachment]) -> list[dict[str, object]]:
        blocks: list[dict[str, object]] = []
        for attachment in attachments:
            if attachment.kind != "image":
                continue
            mime = str(attachment.mime or "").strip().lower()
            if mime not in {"image/png", "image/jpeg", "image/jpg", "image/gif", "image/webp"}:
                continue
            path = Path(attachment.path).expanduser().resolve()
            if not path.is_file():
                continue
            try:
                payload = base64.b64encode(path.read_bytes()).decode("ascii")
            except OSError:
                continue
            blocks.append({
                "type": "image_url",
                "image_url": {
                    "url": f"data:{mime};base64,{payload}",
                },
            })
            if len(blocks) >= 2:
                break
        return blocks
