"""Skill-related exceptions."""


class SkillException(Exception):
    """Base exception for all skill-related errors."""

    pass


class ParseException(SkillException):
    """Raised when SKILL.md parsing fails."""

    pass


class ValidationException(SkillException):
    """Raised when skill properties are invalid.

    Attributes:
        errors: List of validation error messages (may contain just one)
    """

    def __init__(self, message: str, errors: list[str] | None = None):
        super().__init__(message)
        self.errors = errors if errors is not None else [message]
