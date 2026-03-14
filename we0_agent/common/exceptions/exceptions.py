from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from we0_agent.common.domain.entities.permission import Ruleset


class NotFoundError(Exception):
    """Error raised when a resource is not found"""

    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


class QuestionRejectedError(Exception):
    """用户关闭问题弹窗"""

    def __init__(self):
        super().__init__("The user dismissed this question")


# ---------------------------------------------------------------------------
# Permission errors
# ---------------------------------------------------------------------------

class PermissionRejectedError(Exception):
    """用户拒绝，无反馈"""

    def __init__(self):
        super().__init__(
            "The user rejected permission to use this specific tool call."
        )


class PermissionCorrectedError(Exception):
    """用户拒绝，带反馈"""

    def __init__(self, message: str):
        self.feedback = message
        super().__init__(
            f"The user rejected permission to use this specific tool call "
            f"with the following feedback: {message}"
        )


class PermissionDeniedError(Exception):
    """配置规则拒绝"""

    def __init__(self, ruleset: "Ruleset"):
        self.ruleset = ruleset
        import json
        rules_json = json.dumps([r.model_dump() for r in ruleset])
        super().__init__(
            f"The user has specified a rule which prevents you from using "
            f"this specific tool call. Here are some of the relevant rules {rules_json}"
        )


# ---------------------------------------------------------------------------
# User abort errors
# ---------------------------------------------------------------------------

class InferenceAbortedError(Exception):
    """用户取消模型推理时抛出，与其他 CancelledError 区分。"""

    def __init__(self):
        super().__init__("[Request interrupted by user]")
