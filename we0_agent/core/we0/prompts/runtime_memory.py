from __future__ import annotations


class We0MemoryRuntimePrompts:
    @staticmethod
    def delete_prompt(*, description: str, numbered_candidates: str) -> str:
        return (
            f'The user wants to delete memories about: "{description}"\n\n'
            f"Here are the candidate memories from the database:\n{numbered_candidates}\n\n"
            "Which memories should be deleted? Respond with ONLY a JSON array of the numbers "
            "(1-indexed) of memories that should be deleted.\n"
            "If none should be deleted, respond with [].\nExample response: [1, 3, 5] or []\n\n"
            "Be precise - only select memories that truly match what the user wants to delete."
        )

    @staticmethod
    def duplicate_prompt(*, content: str, numbered_candidates: str) -> str:
        return (
            f'New memory to add: "{content}"\n\n'
            f"Existing memories in the database:\n{numbered_candidates}\n\n"
            "Is the new memory essentially a duplicate of any existing memory? "
            "Consider it a duplicate if:\n"
            "- It contains the same core information (even if worded differently)\n"
            "- It would be redundant to store both\n\n"
            'Respond with ONLY a JSON object:\n'
            '- If duplicate: {"isDuplicate": true, "reason": "brief explanation", "duplicateOf": <number>}\n'
            '- If not duplicate: {"isDuplicate": false}\n\n'
            "Be strict - only mark as duplicate if the information is truly redundant."
        )
