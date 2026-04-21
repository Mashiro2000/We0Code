from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(slots=True, frozen=True)
class PastedTextReference:
    id: int
    start: int
    end: int
    line_count: int


class PastedTextReferenceCodec:
    _PATTERN = re.compile(r"\[Pasted text #(\d+)(?: \+(\d+) lines)?\]")

    @staticmethod
    def line_count(text: str) -> int:
        return len(re.findall(r"\r\n|\r|\n", text))

    @staticmethod
    def format(text_id: int, line_count: int) -> str:
        if line_count <= 0:
            return f"[Pasted text #{text_id}]"
        return f"[Pasted text #{text_id} +{line_count} lines]"

    @staticmethod
    def parse(text: str) -> list[PastedTextReference]:
        refs: list[PastedTextReference] = []
        for match in PastedTextReferenceCodec._PATTERN.finditer(text):
            text_id = int(match.group(1))
            if text_id <= 0:
                continue
            line_count = int(match.group(2) or 0)
            refs.append(
                PastedTextReference(
                    id=text_id,
                    start=match.start(),
                    end=match.end(),
                    line_count=line_count,
                )
            )
        return refs

    @staticmethod
    def referenced_ids(text: str) -> list[int]:
        return [ref.id for ref in PastedTextReferenceCodec.parse(text)]

    @staticmethod
    def expand(text: str, contents_by_id: dict[int, str]) -> str:
        expanded = text
        for ref in reversed(PastedTextReferenceCodec.parse(text)):
            content = contents_by_id.get(ref.id)
            if content is None:
                continue
            expanded = (
                expanded[:ref.start]
                + content
                + expanded[ref.end:]
            )
        return expanded
