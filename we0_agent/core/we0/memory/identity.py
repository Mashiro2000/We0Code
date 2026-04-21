"""Cross-platform identity resolution for memory scoping."""
from __future__ import annotations

from we0_agent.core.we0.storage.people_storage import PeopleStorage
from we0_agent.core.we0.storage.user_profile_storage import UserProfileDocument, UserProfileStorage


class MemoryIdentityResolver:
    """Resolve linked platform IDs for the same person.

    We0 links identities through YAML frontmatter in ``USER.md`` and
    ``people/*.md``. If a Telegram ID and Discord ID belong to the same
    profile, memory retrieval should search both namespaces.
    """

    @classmethod
    async def resolve(cls, user_id: str | None) -> list[str]:
        if not user_id:
            return []

        owner = await UserProfileStorage.read()
        linked = owner.linked_ids()
        if owner.matches_user_id(user_id):
            return linked

        for profile in await PeopleStorage.list_profiles():
            document = UserProfileDocument.from_raw(profile.path, profile.content)
            linked = document.linked_ids()
            if document.matches_user_id(user_id):
                return linked

        return [user_id]
