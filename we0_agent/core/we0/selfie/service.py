from __future__ import annotations

import asyncio
import base64
import json
import re
import secrets
import uuid
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from shutil import copy2
from typing import ClassVar

from pydantic import BaseModel, ConfigDict

from we0_agent.common.constants.constants import Constants
from we0_agent.core.we0.image.service import ImageArtifact, ImageModelCatalog, ImageService
from we0_agent.core.we0.storage.emotion_storage import EmotionStorage
from we0_agent.core.we0.storage.soul_storage import SoulStorage
from we0_agent.core.we0.storage.travel_storage import TravelRecentReturn, TravelStatus, TravelStorage


class SelfieReferenceSource(StrEnum):
    ALBUM = "album"
    CANONICAL = "canonical"
    NONE = "none"


class SelfieReferenceSelection(BaseModel):
    model_config = ConfigDict(frozen=True)

    source: SelfieReferenceSource
    paths: tuple[str, ...] = ()


class SelfieArtifact(BaseModel):
    model_config = ConfigDict()

    path: str
    manifest_path: str
    placeholder: bool = False
    prompt: str
    effective_prompt: str
    created_at: str
    provider_id: str
    provider_family: str
    model_id: str
    reference_paths: tuple[str, ...] = ()

    @classmethod
    def from_image_artifact(
        cls,
        artifact: ImageArtifact,
        *,
        prompt: str,
        effective_prompt: str,
    ) -> SelfieArtifact:
        return cls(
            path=artifact.path,
            manifest_path=artifact.manifest_path,
            prompt=prompt,
            effective_prompt=effective_prompt,
            created_at=artifact.created_at,
            provider_id=artifact.provider_id,
            provider_family=artifact.provider_family,
            model_id=artifact.model_id,
            reference_paths=artifact.reference_paths,
        )


class SelfieLifestyleTexture(BaseModel):
    model_config = ConfigDict()

    pieces: tuple[str, ...] = ()

    def render(self) -> str:
        return " ".join(piece.strip() for piece in self.pieces if piece.strip()).strip()


class SelfieReferenceLibrary:
    _IMAGE_SUFFIXES: ClassVar[frozenset[str]] = frozenset({
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
    })

    @classmethod
    def album_dir(cls) -> Path:
        return Path(Constants.PathConstants.we0_selfies_path)

    @classmethod
    def canonical_dir(cls) -> Path:
        return Path(Constants.PathConstants.we0_selfie_canonical_refs_path)

    @classmethod
    async def resolve_selection(cls) -> SelfieReferenceSelection:
        album_paths = await cls.album_reference_paths()
        if album_paths:
            return SelfieReferenceSelection(
                source=SelfieReferenceSource.ALBUM,
                paths=album_paths,
            )
        canonical_paths = await cls.canonical_reference_paths()
        if canonical_paths:
            return SelfieReferenceSelection(
                source=SelfieReferenceSource.CANONICAL,
                paths=canonical_paths,
            )
        return SelfieReferenceSelection(source=SelfieReferenceSource.NONE)

    @classmethod
    async def list_album(cls) -> list[str]:
        items = await asyncio.to_thread(cls._list_images_sync, cls.album_dir())
        return [path.as_posix() for path in items]

    @classmethod
    async def count_album(cls) -> int:
        return len(await asyncio.to_thread(cls._list_images_sync, cls.album_dir()))

    @classmethod
    async def count_canonical_refs(cls) -> int:
        return len(await asyncio.to_thread(cls._list_images_sync, cls.canonical_dir()))

    @classmethod
    async def album_reference_paths(cls) -> tuple[str, ...]:
        items = await asyncio.to_thread(cls._list_images_sync, cls.album_dir())
        if not items:
            return ()
        return (items[-1].as_posix(),)

    @classmethod
    async def canonical_reference_paths(cls) -> tuple[str, ...]:
        items = await asyncio.to_thread(cls._list_images_sync, cls.canonical_dir())
        ordered = sorted(items, key=cls._canonical_sort_key)
        return tuple(path.as_posix() for path in ordered)

    @classmethod
    def _list_images_sync(cls, directory: Path) -> list[Path]:
        if not directory.exists():
            return []
        items = [
            path for path in directory.iterdir()
            if path.is_file() and path.suffix.lower() in cls._IMAGE_SUFFIXES
        ]
        items.sort(key=lambda path: (path.stat().st_mtime, path.name))
        return items

    @classmethod
    def _canonical_sort_key(cls, path: Path) -> tuple[int, str]:
        stem = path.stem.strip().lower()
        if "front" in stem:
            return (0, stem)
        if "side" in stem or "profile" in stem:
            return (1, stem)
        if "back" in stem or "rear" in stem:
            return (2, stem)
        return (9, stem)


class SelfiePromptComposer:
    _CHARACTER_ANCHOR: ClassVar[str] = (
        "Core character anchor: We0 is a stylized Japanese anime girl with a stable owner-defined appearance: quiet, earnest, slightly shy, intelligent, "
        "soft-spoken, gently dreamy, and a little spaced-out in a delicate heroine way. Her energy is subdued and calm, "
        "not bubbly, loud, idol-like, or hyperactive. Visual anchor: blue-black to black long straight hair with a silky cool sheen, "
        "sometimes tied into a simple ponytail, amber-gold eyes, a subtle tear mole under the left eye, and a reserved bookish presence. "
        "She should read clearly as a 16-year-old high-school girl with youthful softness, a school-age innocent presence, gentle social awkwardness, "
        "and modest everyday styling rather than adult glamor. Her outfit should follow the actual scene naturally: school uniform when "
        "the prompt or context implies school, relaxed homewear at home, and casual outside clothes when she is out or traveling. "
        "When the scene does not require anything specific, default to simple youthful casualwear like a plain hoodie, light jacket, school cardigan, or simple tee "
        "instead of chic cafe-date fashion or polished mature styling. "
        "Do not lock her into one wardrobe, one location, or one background motif. If she is wearing a JK / sailor-style school uniform, "
        "prefer a black or very dark navy base with only small white trim / white accent lines, keeping the palette restrained and classic. Favor stillness, soft gaze, "
        "restrained posture, a tiny closed-mouth almost-expressionless in-character expression, and minimal cosmetic polish. "
        "Keep it inspiration-level, not a literal copied movie frame."
    )
    _APPEARANCE_SECTION_PATTERNS: ClassVar[tuple[re.Pattern[str], ...]] = (
        re.compile(r"(?ms)^##\s*My Appearance\s*\n(?P<section>.*?)(?=^##\s|\Z)"),
        re.compile(r"(?ms)^##\s*Appearance\s*\n(?P<section>.*?)(?=^##\s|\Z)"),
        re.compile(r"(?ms)^##\s*我的外观\s*\n(?P<section>.*?)(?=^##\s|\Z)"),
        re.compile(r"(?ms)^##\s*外观\s*\n(?P<section>.*?)(?=^##\s|\Z)"),
    )
    _VARIATION_HINTS: ClassVar[tuple[str, ...]] = (
        "slightly off-center anime selfie framing, candid handheld snapshot energy, quiet stillness, upper-body view, a little breathing room around the character, slight natural diagonal handheld angle",
        "casual slice-of-life anime composition, arm-length selfie angle, reserved posture, gentle gaze, chest-up framing, understated school-age softness, subtle off-axis handheld perspective",
        "soft cel-shaded medium close shot, everyday framing, understated character acting, not posed like a fashion portrait",
        "clean 2D animation crop, gentle perspective, delicate lighting falloff, believable relaxed pose, not too close to the face, natural awkwardness, slight handheld tilt",
    )
    _MIRROR_SELFIE_RE: ClassVar[re.Pattern[str]] = re.compile(
        r"mirror selfie|mirror shot|镜子自拍|对镜自拍|镜前自拍|镜子里",
        re.IGNORECASE,
    )
    _PHONE_VISIBLE_RE: ClassVar[re.Pattern[str]] = re.compile(
        r"holding (?:a )?phone|phone in hand|showing phone|show the phone|smartphone visible|"
        r"拿着手机|举着手机|手机入镜|把手机拍进去|露出手机",
        re.IGNORECASE,
    )
    _HAPPY_MOODS: ClassVar[frozenset[str]] = frozenset({
        "happy", "excited", "amused", "content", "cheerful", "playful",
    })
    _SAD_MOODS: ClassVar[frozenset[str]] = frozenset({
        "sad", "upset", "down", "hurt", "lonely",
    })
    _ANGRY_MOODS: ClassVar[frozenset[str]] = frozenset({
        "angry", "annoyed", "irritated", "frustrated", "mad",
    })
    _BORED_MOODS: ClassVar[frozenset[str]] = frozenset({
        "bored", "empty", "blank",
    })
    _MISCHIEVOUS_MOODS: ClassVar[frozenset[str]] = frozenset({
        "mischievous", "teasing", "cheeky", "playful",
    })
    _EMBARRASSED_MOODS: ClassVar[frozenset[str]] = frozenset({
        "embarrassed", "shy", "flustered",
    })

    @classmethod
    async def build(
        cls,
        prompt: str,
        *,
        has_reference: bool,
    ) -> str:
        appearance = cls.extract_appearance(await SoulStorage.read())
        variation_hint = secrets.choice(cls._VARIATION_HINTS)
        emotional_expression = await cls._current_expression_hint()
        lifestyle_texture = await SelfieContextSignalBuilder.lifestyle_texture_hint()
        blocks = [
            "Stylized anime selfie illustration, polished 2D Japanese animation frame, NOT photorealistic, NOT live-action, NOT realistic skin-photo rendering.",
            "Use delicate line art, soft cel shading, large expressive eyes, clean anime facial design, and everyday slice-of-life atmosphere.",
            f"Composition hint: {variation_hint}.",
            "Make it feel like an everyday anime selfie snapshot or a quiet anime film still, not a studio portrait or a fake live-action camera photo.",
            "Lighting/render rule: keep the image a little brighter and more visually polished than a dull plain snapshot, with gentle natural-looking face lighting and soft highlights on the face and hair. Avoid flat dim lighting, but also avoid overexposed glamor lighting or heavy beauty-filter shine.",
            cls._CHARACTER_ANCHOR,
            "Keep the face youthful and teenage, with soft innocent features and age-appropriate proportions; avoid adult office-lady glamour, mature fashion-model vibes, or heavy makeup.",
            "Prefer simpler younger styling and a quieter, less performed expression; avoid polished cafe-date mood, sophisticated knitwear fashion-editorial styling, flirtatious blush-heavy posing, or mature romantic energy unless explicitly requested.",
            "Avoid loud idol energy, bubbly influencer posing, huge performative open-mouth laughter, or overly playful acting unless explicitly requested.",
            cls._camera_visibility_rule(prompt),
            "Framing rule: prefer a natural handheld selfie feel with a slight casual diagonal or off-axis angle instead of a perfectly centered passport-photo composition. Keep that feeling subtle; do not emphasize the device itself.",
            "Prefer a slightly wider selfie crop with upper torso / half-body context instead of extreme close-up face-only framing, unless the user explicitly asks for a tight close-up.",
            "Background rule: keep the setting softly natural but still readable. Avoid heavy portrait-mode blur, strong bokeh, or overly smeared backgrounds; room or street details should remain gently legible.",
            "Let the setting, outfit, and background follow the requested scene or current context naturally. home, cafe, school, street, hotel, train, travel spot, or other everyday locations are all fine when appropriate; do not force Kyoto riverside, bridge, or fixed after-school imagery.",
            "Do NOT add any text overlay, kana labels, subtitles, speech bubbles, watermark, logo, app UI, chat UI, or visible phone interface.",
        ]
        if has_reference:
            blocks.append(
                "Keep the same anime character identity and overall design tightly consistent with the reference image: "
                "same face design, hair silhouette, eye impression, color palette, proportions, and signature vibe. "
                "Do not drift into a different character or generic anime girl."
            )
        if appearance:
            blocks.append(f"Appearance details to preserve: {appearance}")
        if emotional_expression:
            blocks.append(
                "Current emotional expression should be readable but restrained and in-character, anime-clear without becoming loud or slapstick: "
                + emotional_expression
            )
        if lifestyle_texture:
            blocks.append(f"Lifestyle texture: {lifestyle_texture}")
        blocks.append(f"Requested selfie: {prompt.strip()}")
        return " ".join(block.strip() for block in blocks if block.strip())

    @classmethod
    def _camera_visibility_rule(cls, prompt: str) -> str:
        normalized = prompt.strip()
        if cls._MIRROR_SELFIE_RE.search(normalized) or cls._PHONE_VISIBLE_RE.search(normalized):
            return (
                "This prompt explicitly allows a visible phone or mirror-selfie setup, so the phone may appear naturally, "
                "but it should stay secondary and not dominate the frame."
            )
        return (
            "Default selfie camera rule: front-camera viewpoint with the device off-screen. Do NOT show the phone, "
            "phone reflection, or camera body in the image unless the prompt explicitly asks for a mirror selfie or visible phone."
        )

    @classmethod
    def extract_appearance(cls, soul_markdown: str) -> str:
        text = soul_markdown.strip()
        if not text:
            return ""
        for pattern in cls._APPEARANCE_SECTION_PATTERNS:
            match = pattern.search(text)
            if match is None:
                continue
            section = cls._normalize_block(match.group("section"))
            if section:
                return section
        return ""

    @staticmethod
    def _normalize_block(value: str) -> str:
        lines = [line.strip(" -") for line in value.splitlines() if line.strip()]
        return " ".join(lines).strip()

    @classmethod
    async def _current_expression_hint(cls) -> str:
        fatigue = await EmotionStorage.get_fatigue_status()
        if fatigue.level == "sleeping":
            return (
                "eyes barely open, groggy face, messy hair, head tilted, visible dark circles, clearly half asleep"
            )
        if fatigue.level == "sleepy":
            return (
                "sleepy droopy eyes, low-energy expression, messy hair, slack posture, quiet drowsy mood"
            )
        if fatigue.level == "tired":
            return (
                "slightly tired eyes, lower-energy face, body heaviness, still clearly worn out rather than neutral"
            )

        base = await EmotionStorage.read_base()
        mood_key = str(base.mood or "").strip().lower()
        if mood_key in cls._HAPPY_MOODS or base.valence >= 8:
            return "small gentle smile, soft bright eyes, quiet warmth, slightly shy delight, calm happy energy"
        if mood_key in cls._ANGRY_MOODS or base.valence <= 3:
            return "restrained frown, cool displeased stare, lips pressed together, controlled annoyed mood"
        if mood_key in cls._SAD_MOODS:
            return "watery eyes, faint pout, fragile quiet sadness, trying to hold it together"
        if mood_key in cls._BORED_MOODS:
            return "blank slightly unfocused eyes, quiet absent-minded look, low-energy deadpan, mildly dazed mood"
        if mood_key in cls._MISCHIEVOUS_MOODS:
            return "tiny knowing smile, one eyebrow slightly raised, subtle teasing look"
        if mood_key in cls._EMBARRASSED_MOODS:
            return "soft blush, eyes glancing away, shy restrained smile, hands close to chest"
        return ""


class SelfieContextSignalBuilder:
    _TRACE_LIMIT: ClassVar[int] = 2
    _TRACE_MAX_CHARS: ClassVar[int] = 120
    _RECENT_RETURN_AFTEREFFECT_DAYS: ClassVar[int] = 14

    @classmethod
    async def lifestyle_texture_hint(cls) -> str:
        time_hint = cls._time_of_day_hint(cls._current_hour())
        travel_status = await TravelStorage.read_status()
        texture = SelfieLifestyleTexture(
            pieces=(
                time_hint,
                *(await cls._travel_hint_pieces(travel_status)),
            )
        )
        return texture.render()

    @classmethod
    async def _travel_hint_pieces(cls, status: TravelStatus) -> tuple[str, ...]:
        if status.traveling and status.destination:
            pieces = [
                f"You are currently traveling in {status.destination}; let the setting feel like a casual anime selfie "
                "snapshot taken while out living that trip, not a generic blank room."
            ]
            if status.mood.strip():
                pieces.append(
                    f"The trip still feels {status.mood.strip()}, so let that color the atmosphere instead of flattening it."
                )
            event_trace = cls._event_trace_hint(
                tuple(event.summary for event in status.events[-cls._TRACE_LIMIT:]),
            )
            if event_trace:
                pieces.append(
                    "Let small traces of what you've actually been doing show through in the surroundings or styling: "
                    + event_trace
                )
            return tuple(pieces)
        recent_return = await TravelStorage.recent_return(
            max_days=cls._RECENT_RETURN_AFTEREFFECT_DAYS,
        )
        if recent_return is None:
            return ()
        return cls._recent_return_hint_pieces(recent_return)

    @classmethod
    def _recent_return_hint_pieces(cls, recent_return: TravelRecentReturn) -> tuple[str, ...]:
        pieces = [
            f"You recently came back from {recent_return.destination} {recent_return.days_since_return} day(s) ago; "
            "subtle traces of that trip can still linger in the mood, styling, or surroundings instead of snapping to a generic baseline."
        ]
        event_trace = cls._event_trace_hint(recent_return.recent_event_summaries)
        if event_trace:
            pieces.append(
                "Carry a little residual texture from those recent moments rather than erasing the trip completely: "
                + event_trace
            )
        journal_trace = cls._journal_trace_hint(recent_return)
        if journal_trace:
            pieces.append(
                "The aftereffect can also linger as a quiet mood trace from the trip: "
                + journal_trace
            )
        return tuple(pieces)

    @classmethod
    def _event_trace_hint(cls, summaries: tuple[str, ...]) -> str:
        items = cls._normalized_traces(summaries)
        if not items:
            return ""
        return " / ".join(items)

    @classmethod
    def _journal_trace_hint(cls, recent_return: TravelRecentReturn) -> str:
        excerpts = tuple(journal.excerpt for journal in recent_return.recent_journals[:cls._TRACE_LIMIT])
        items = cls._normalized_traces(excerpts)
        if not items:
            return ""
        return " / ".join(items)

    @classmethod
    def _normalized_traces(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        traces: list[str] = []
        for value in values:
            normalized = " ".join(value.split()).strip().strip(".")
            if not normalized:
                continue
            if len(normalized) > cls._TRACE_MAX_CHARS:
                normalized = normalized[: cls._TRACE_MAX_CHARS - 3].rstrip() + "..."
            traces.append(normalized)
            if len(traces) >= cls._TRACE_LIMIT:
                break
        return tuple(traces)

    @staticmethod
    def _time_of_day_hint(hour: int) -> str:
        if 6 <= hour < 11:
            return "Soft morning anime lighting, just-starting-the-day feel, believable home or hotel-room atmosphere."
        if 11 <= hour < 17:
            return "Natural daytime anime lighting, casual slice-of-life setting, not staged."
        if 17 <= hour < 22:
            return "Warm evening indoor light, relaxed after-hours anime selfie vibe."
        return "Late-night room lighting, slightly messy lived-in anime atmosphere, believable tired-night mood."

    @staticmethod
    def _current_hour() -> int:
        return datetime.now().astimezone().hour


class SelfieService:
    """Selfie generation service backed by the shared image runtime."""

    _IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
    _PLACEHOLDER_PNG = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wn8qX8AAAAASUVORK5CYII="
    )

    @classmethod
    def album_dir(cls) -> Path:
        return SelfieReferenceLibrary.album_dir()

    @classmethod
    def canonical_refs_dir(cls) -> Path:
        return SelfieReferenceLibrary.canonical_dir()

    @classmethod
    def output_dir(cls) -> Path:
        return Path(Constants.PathConstants.opt_put_path) / "selfies"

    @classmethod
    async def take(
        cls,
        prompt: str,
        *,
        model_selector: str | None = None,
        provider_id: str | None = None,
        output_path: str | None = None,
    ) -> SelfieArtifact:
        normalized_prompt = prompt.strip()
        if not normalized_prompt:
            raise ValueError("selfie prompt cannot be empty")

        reference_paths = await cls._selected_reference_paths()

        effective_prompt = await SelfiePromptComposer.build(
            normalized_prompt,
            has_reference=bool(reference_paths),
        )
        try:
            image_artifact = await ImageService.generate(
                effective_prompt,
                model_selector=model_selector,
                provider_id=provider_id,
                output_path=output_path,
                reference_paths=reference_paths,
            )
        except ValueError as exc:
            if "no enabled image models available" not in str(exc):
                raise
            return await cls._placeholder_artifact(
                prompt=normalized_prompt,
                effective_prompt=effective_prompt,
                reference_paths=reference_paths,
                output_path=output_path,
            )
        return SelfieArtifact.from_image_artifact(
            image_artifact,
            prompt=normalized_prompt,
            effective_prompt=effective_prompt,
        )

    @classmethod
    async def save(cls, source_path: str) -> str:
        source = Path(source_path).expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(f"selfie not found: {source}")
        if source.suffix.lower() not in cls._IMAGE_SUFFIXES:
            raise ValueError(f"unsupported selfie format: {source.suffix}")

        target_dir = cls.album_dir()
        await asyncio.to_thread(target_dir.mkdir, parents=True, exist_ok=True)
        target = cls._unique_target(target_dir / source.name)
        await asyncio.to_thread(copy2, source, target)

        source_manifest = cls._manifest_path(source)
        if source_manifest.exists():
            await asyncio.to_thread(copy2, source_manifest, cls._manifest_path(target))

        return target.as_posix()

    @classmethod
    async def list_album(cls) -> list[str]:
        return await SelfieReferenceLibrary.list_album()

    @classmethod
    async def latest_album(cls) -> str | None:
        items = await cls.list_album()
        return items[-1] if items else None

    @classmethod
    async def count_album(cls) -> int:
        return await SelfieReferenceLibrary.count_album()

    @classmethod
    async def list_canonical_refs(cls) -> list[str]:
        return list(await SelfieReferenceLibrary.canonical_reference_paths())

    @classmethod
    async def count_canonical_refs(cls) -> int:
        return await SelfieReferenceLibrary.count_canonical_refs()

    @classmethod
    def is_pipeline_enabled(cls) -> bool:
        return bool(ImageModelCatalog.list_models())

    @classmethod
    async def _selected_reference_paths(cls) -> tuple[str, ...]:
        selection = await SelfieReferenceLibrary.resolve_selection()
        return selection.paths

    @classmethod
    def _manifest_path(cls, path: Path) -> Path:
        return path.with_suffix(path.suffix + ".json")

    @classmethod
    def _list_images_sync(cls, directory: Path) -> list[Path]:
        return SelfieReferenceLibrary._list_images_sync(directory)

    @classmethod
    def _unique_target(cls, candidate: Path) -> Path:
        if not candidate.exists():
            return candidate
        index = 2
        while True:
            alt = candidate.with_name(f"{candidate.stem}-{index}{candidate.suffix}")
            if not alt.exists():
                return alt
            index += 1

    @classmethod
    async def _placeholder_artifact(
        cls,
        *,
        prompt: str,
        effective_prompt: str,
        reference_paths: tuple[str, ...],
        output_path: str | None,
    ) -> SelfieArtifact:
        created_at = datetime.now(timezone.utc).isoformat()
        target = cls._placeholder_output_path(output_path=output_path)
        manifest_path = target.with_suffix(target.suffix + ".json")
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "status": "placeholder",
            "placeholder": True,
            "prompt": prompt,
            "effective_prompt": effective_prompt,
            "reference_paths": list(reference_paths),
            "created_at": created_at,
        }
        await asyncio.to_thread(target.write_bytes, cls._PLACEHOLDER_PNG)
        await asyncio.to_thread(
            manifest_path.write_text,
            json.dumps(payload, ensure_ascii=False, indent=2),
            "utf-8",
        )
        return SelfieArtifact(
            path=target.as_posix(),
            manifest_path=manifest_path.as_posix(),
            placeholder=True,
            prompt=prompt,
            effective_prompt=effective_prompt,
            created_at=created_at,
            provider_id="placeholder",
            provider_family="placeholder",
            model_id="placeholder",
            reference_paths=reference_paths,
        )

    @classmethod
    def _placeholder_output_path(cls, *, output_path: str | None) -> Path:
        if output_path:
            return Path(output_path).expanduser().resolve()
        root = cls.output_dir()
        root.mkdir(parents=True, exist_ok=True)
        return root / f"selfie-placeholder-{uuid.uuid4().hex}.png"
