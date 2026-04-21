from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class RuntimeLane(StrEnum):
    MAIN = "main"
    SIDE_LLM = "side_llm"
    SIDE_AGENT = "side_agent"


class RuntimeLabel(StrEnum):
    MAIN_LOOP = "main_loop"
    SUBAGENT = "subagent"
    TEAMMATE = "teammate"
    EXTRACT_MEMORY = "extract_memory"
    DREAM = "dream"
    COMPACTION = "compaction"
    PROMPT_SUGGESTION = "prompt_suggestion"
    BTW = "btw"
    TITLE = "title"
    IM_TOOL_SELECTION = "im_tool_selection"
    IM_SKILL_SELECTION = "im_skill_selection"
    MEMORY_EXTRACTION = "memory_extraction"
    MEMORY_CLEANUP = "memory_cleanup"
    URL_ANALYZER = "url_analyzer"


class RuntimeExecutionContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    lane: RuntimeLane = RuntimeLane.MAIN
    label: RuntimeLabel = RuntimeLabel.MAIN_LOOP
