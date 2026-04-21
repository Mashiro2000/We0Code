from __future__ import annotations

import re

from pydantic import BaseModel


class TaskNotificationSnapshot(BaseModel):
    task_id: str = ""
    task_type: str = ""
    agent_type: str = ""
    description: str = ""
    status: str = ""
    summary: str = ""
    duration: str = ""
    result: str = ""
    error: str = ""


class TaskNotificationCodec:
    _TASK_NOTIFICATION_PATTERN = re.compile(
        r"<task-notification>(?P<body>[\s\S]*?)</task-notification>",
        re.IGNORECASE,
    )
    _TAG_PATTERN = re.compile(
        r"<(?P<tag>[a-z_-]+)>(?P<value>.*?)</(?P=tag)>",
        re.DOTALL,
    )

    @staticmethod
    def build_summary(*, description: str, status: str) -> str:
        normalized_description = " ".join((description or "").split()).strip()
        normalized_status = " ".join((status or "").split()).strip()
        if normalized_description and normalized_status:
            return f'Task "{normalized_description}" {normalized_status}'
        if normalized_description:
            return normalized_description
        if normalized_status:
            return f"Task {normalized_status}"
        return "Task update"

    @classmethod
    def parse(cls, text: str) -> TaskNotificationSnapshot | None:
        notification_match = cls._TASK_NOTIFICATION_PATTERN.search(text)
        if notification_match is None:
            return None
        notification_body = notification_match.group("body") or ""
        values: dict[str, str] = {}
        for match in cls._TAG_PATTERN.finditer(notification_body):
            tag = str(match.group("tag") or "").strip()
            value = " ".join((match.group("value") or "").split()).strip()
            if tag:
                values[tag] = value
        status = values.get("status", "")
        description = values.get("description", "")
        summary = values.get("summary", "") or cls.build_summary(
            description=description,
            status=status,
        )
        return TaskNotificationSnapshot(
            task_id=values.get("task-id", ""),
            task_type=values.get("task-type", ""),
            agent_type=values.get("agent-type", ""),
            description=description,
            status=status,
            summary=summary,
            duration=values.get("duration", ""),
            result=values.get("result", ""),
            error=values.get("error", ""),
        )
