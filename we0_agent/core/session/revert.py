from __future__ import annotations

from typing import Literal, Optional

from we0_agent.common.domain.entities.bus_message import (
    SessionDiffPayload,
    SessionInfo,
    SessionRevert as SessionRevertInfo,
    SessionSummary,
)
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.session.message import (
    FileDiff,
    PatchPart,
    StepFinishPart,
    StepStartPart,
    ToolPart,
    UserMessage,
)
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.session.status import SessionStatus
from we0_agent.core.snapshot.snapshot import Patch, Snapshot

RevertMode = Literal["conversation", "both"]


def _assert_idle(session_id: str) -> None:
    status = SessionStatus.get(session_id)
    if status.type != "idle":
        raise RuntimeError("Session is busy. Cancel the current run before changing rewind state.")


def _collect_revert_target(
        messages: list[MessageWithParts],
        *,
        message_id: str,
        part_id: Optional[str] = None,
) -> tuple[Optional[SessionRevertInfo], list[Patch]]:
    last_user: Optional[UserMessage] = None
    revert: Optional[SessionRevertInfo] = None
    patches: list[Patch] = []

    for msg in messages:
        if isinstance(msg.info, UserMessage):
            last_user = msg.info

        remaining = []
        for part in msg.parts:
            if revert is not None:
                if isinstance(part, PatchPart):
                    patches.append(Patch(hash=part.hash, files=list(part.files)))
                continue

            if (msg.info.id == message_id and part_id is None) or part.id == part_id:
                keep_part_id = (
                    part_id
                    if any(isinstance(item, (ToolPart,)) or getattr(item, "type", None) == "text" for item in remaining)
                    else None
                )
                revert = SessionRevertInfo(
                    message_id=last_user.id if keep_part_id is None and last_user is not None else msg.info.id,
                    part_id=keep_part_id,
                )
            remaining.append(part)

    return revert, patches


def _messages_from_boundary(
        messages: list[MessageWithParts],
        *,
        message_id: str,
) -> list[MessageWithParts]:
    found = False
    selected: list[MessageWithParts] = []
    for msg in messages:
        if not found and msg.info.id == message_id:
            found = True
        if found:
            selected.append(msg)
    return selected


async def compute_diff(messages: list[MessageWithParts]) -> list[FileDiff]:
    from_hash: Optional[str] = None
    to_hash: Optional[str] = None

    for item in messages:
        if from_hash is None:
            for part in item.parts:
                if isinstance(part, StepStartPart) and part.snapshot:
                    from_hash = part.snapshot
                    break

        for part in item.parts:
            if isinstance(part, StepFinishPart) and part.snapshot:
                to_hash = part.snapshot

    if from_hash and to_hash:
        return await Snapshot.diff_full(from_hash, to_hash)
    return []


class SessionRevert:
    @staticmethod
    def previous_user_message(
            messages: list[MessageWithParts],
            *,
            before_message_id: Optional[str] = None,
    ) -> Optional[MessageWithParts]:
        target: Optional[MessageWithParts] = None
        for msg in messages:
            if before_message_id is not None and msg.info.id == before_message_id:
                break
            if isinstance(msg.info, UserMessage):
                target = msg
        return target

    @staticmethod
    def next_user_message(
            messages: list[MessageWithParts],
            *,
            after_message_id: str,
    ) -> Optional[MessageWithParts]:
        found = False
        for msg in messages:
            if not found:
                found = msg.info.id == after_message_id
                continue
            if isinstance(msg.info, UserMessage):
                return msg
        return None

    @staticmethod
    async def revert(
            *,
            session_id: str,
            message_id: str,
            part_id: Optional[str] = None,
            mode: RevertMode = "both",
    ) -> Optional[SessionInfo]:
        _assert_idle(session_id)
        row = await Session.get(session_id)
        if row is None:
            return None

        messages = await Session.stream_messages(session_id)
        revert, patches = _collect_revert_target(messages, message_id=message_id, part_id=part_id)
        if revert is None:
            return Session.from_row(row)

        current = Session.from_row(row)
        revert.mode = mode

        if mode == "both":
            revert.snapshot = (
                current.revert.snapshot
                if current.revert and current.revert.snapshot
                else await Snapshot.track()
            )
            await Snapshot.revert(patches)
            if revert.snapshot:
                revert.diff = await Snapshot.diff(revert.snapshot)
        else:
            revert.snapshot = None
            revert.diff = None

        range_messages = _messages_from_boundary(messages, message_id=revert.message_id)
        diffs = await compute_diff(range_messages)
        diff_payload = [item.model_dump(mode="json") for item in diffs]
        summary = SessionSummary(
            additions=sum(item.additions for item in diffs),
            deletions=sum(item.deletions for item in diffs),
            files=len(diffs),
            diffs=diff_payload,
        )
        await Bus.publish(BusEvents.SessionDiff, SessionDiffPayload(session_id=session_id, diff=diff_payload))
        return await Session.set_revert(session_id, revert, summary)

    @staticmethod
    async def unrevert(*, session_id: str) -> Optional[SessionInfo]:
        _assert_idle(session_id)
        row = await Session.get(session_id)
        if row is None:
            return None

        info = Session.from_row(row)
        if info.revert is None:
            return info
        if info.revert.mode == "both" and info.revert.snapshot:
            await Snapshot.restore(info.revert.snapshot)
        return await Session.clear_revert(session_id)

    @staticmethod
    async def cleanup(session: SessionInfo) -> None:
        if session.revert is None:
            return

        session_id = session.id
        messages = await Session.stream_messages(session_id)
        target: Optional[MessageWithParts] = None
        remove: list[MessageWithParts] = []
        boundary_found = False

        for msg in messages:
            if not boundary_found and msg.info.id != session.revert.message_id:
                continue
            boundary_found = True
            if msg.info.id != session.revert.message_id:
                remove.append(msg)
                continue
            if session.revert.part_id:
                target = msg
            else:
                remove.append(msg)

        for msg in remove:
            await Session.remove_message(session_id, msg.info.id)

        if session.revert.part_id and target is not None:
            remove_start = next((i for i, part in enumerate(target.parts) if part.id == session.revert.part_id), -1)
            if remove_start >= 0:
                for part in target.parts[remove_start:]:
                    await Session.remove_part(session_id, target.info.id, part.id)

        await Session.clear_revert(session_id)
