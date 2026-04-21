from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(slots=True, frozen=True)
class InlineImageReference:
    id: int
    start: int
    end: int


class InlineImageReferenceCodec:
    _PATTERN = re.compile(r"\[Image #(\d+)\]")
    _FILENAME_PATTERN = re.compile(r"pasted-image-(\d+)(?:\.[^.]+)?")

    @staticmethod
    def format(image_id: int) -> str:
        return f"[Image #{image_id}]"

    @staticmethod
    def display_id(*, image_id: int | None = None, filename: str = "") -> int | None:
        if isinstance(image_id, int) and image_id > 0:
            return image_id
        match = InlineImageReferenceCodec._FILENAME_PATTERN.fullmatch(filename.strip())
        if match is None:
            return None
        resolved_id = int(match.group(1))
        return resolved_id if resolved_id > 0 else None

    @staticmethod
    def display_label(
        *,
        image_id: int | None = None,
        filename: str = "",
        fallback_index: int,
    ) -> str:
        resolved_id = InlineImageReferenceCodec.display_id(
            image_id=image_id,
            filename=filename,
        )
        if resolved_id is not None:
            return InlineImageReferenceCodec.format(resolved_id)
        return InlineImageReferenceCodec.format(fallback_index)

    @staticmethod
    def parse(text: str) -> list[InlineImageReference]:
        references: list[InlineImageReference] = []
        for match in InlineImageReferenceCodec._PATTERN.finditer(text):
            image_id = int(match.group(1))
            if image_id <= 0:
                continue
            references.append(
                InlineImageReference(
                    id=image_id,
                    start=match.start(),
                    end=match.end(),
                )
            )
        return references

    @staticmethod
    def referenced_ids(text: str) -> list[int]:
        return [reference.id for reference in InlineImageReferenceCodec.parse(text)]

    @staticmethod
    def selected_reference(text: str, cursor_position: int) -> InlineImageReference | None:
        for reference in InlineImageReferenceCodec.parse(text):
            if reference.start == cursor_position:
                return reference
        return None

    @staticmethod
    def previous_reference(text: str, cursor_position: int) -> InlineImageReference | None:
        for reference in reversed(InlineImageReferenceCodec.parse(text)):
            if reference.end == cursor_position:
                return reference
        return None

    @staticmethod
    def containing_reference(text: str, cursor_position: int) -> InlineImageReference | None:
        for reference in InlineImageReferenceCodec.parse(text):
            if reference.start < cursor_position < reference.end:
                return reference
        return None

    @staticmethod
    def strip(text: str) -> str:
        return InlineImageReferenceCodec.remove_all(text).strip()

    @staticmethod
    def remove_all(text: str) -> str:
        current = text
        for reference in reversed(InlineImageReferenceCodec.parse(text)):
            current = InlineImageReferenceCodec._remove_range(
                current,
                start=reference.start,
                end=reference.end,
            )[0]
        return current

    @staticmethod
    def remove_reference(
        text: str,
        reference: InlineImageReference,
    ) -> tuple[str, int]:
        return InlineImageReferenceCodec._remove_range(
            text,
            start=reference.start,
            end=reference.end,
        )

    @staticmethod
    def _remove_range(text: str, *, start: int, end: int) -> tuple[str, int]:
        left = text[:start]
        right = text[end:]
        removed_right_space = False
        if right.startswith(" "):
            right = right[1:]
            removed_right_space = True
        if not right and left.endswith(" "):
            left = left[:-1]
        elif not removed_right_space and left.endswith(" "):
            left = left[:-1]
        updated = left + right
        return updated, len(left)
