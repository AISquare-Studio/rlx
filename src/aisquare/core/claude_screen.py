"""Claude Code's screen reader under the name #295's writers import it by
(``services.delivery``, ``services.fleet``): :mod:`aisquare.core.agent_adapters.claude_screen`,
the one reader, so no second parser of the same pane can disagree with the captain's.

A reader of Claude Code's screen only: a writer into any agent asks the pane's own adapter
(``AgentAdapter.screen``), as ``services.captain.screen`` does.
"""

from aisquare.core.agent_adapters.claude_screen import ACCOUNT_PROMPT_SAID as ACCOUNT_PROMPT_SAID
from aisquare.core.agent_adapters.claude_screen import AGENT_VIEW_REFUSED as AGENT_VIEW_REFUSED
from aisquare.core.agent_adapters.claude_screen import (
    AGENTS_SCREEN_REFUSED as AGENTS_SCREEN_REFUSED,
)
from aisquare.core.agent_adapters.claude_screen import BACKGROUND_WORK as BACKGROUND_WORK
from aisquare.core.agent_adapters.claude_screen import BOX_BODY_LINES as BOX_BODY_LINES
from aisquare.core.agent_adapters.claude_screen import FOOTER_LINES as FOOTER_LINES
from aisquare.core.agent_adapters.claude_screen import INPUT_LINE as INPUT_LINE
from aisquare.core.agent_adapters.claude_screen import LIVE_SPINNER as LIVE_SPINNER
from aisquare.core.agent_adapters.claude_screen import MODAL_FOOTER as MODAL_FOOTER
from aisquare.core.agent_adapters.claude_screen import NO_BOX_REFUSED as NO_BOX_REFUSED
from aisquare.core.agent_adapters.claude_screen import OPTION as OPTION
from aisquare.core.agent_adapters.claude_screen import PANE_ESCAPES as PANE_ESCAPES
from aisquare.core.agent_adapters.claude_screen import PROMPT_MARK as PROMPT_MARK
from aisquare.core.agent_adapters.claude_screen import QUESTION_REFUSED as QUESTION_REFUSED
from aisquare.core.agent_adapters.claude_screen import RATING as RATING
from aisquare.core.agent_adapters.claude_screen import RATING_DISMISS_KEY as RATING_DISMISS_KEY
from aisquare.core.agent_adapters.claude_screen import RATING_SAID as RATING_SAID
from aisquare.core.agent_adapters.claude_screen import RULE as RULE
from aisquare.core.agent_adapters.claude_screen import SHELL_MARK as SHELL_MARK
from aisquare.core.agent_adapters.claude_screen import SPINNER_LINES as SPINNER_LINES
from aisquare.core.agent_adapters.claude_screen import TAIL_LINES as TAIL_LINES
from aisquare.core.agent_adapters.claude_screen import TEACH_AUTO_MODE_SAID as TEACH_AUTO_MODE_SAID
from aisquare.core.agent_adapters.claude_screen import (
    TEACH_AUTO_MODE_WORDS as TEACH_AUTO_MODE_WORDS,
)
from aisquare.core.agent_adapters.claude_screen import TRUST as TRUST
from aisquare.core.agent_adapters.claude_screen import WORKING as WORKING
from aisquare.core.agent_adapters.claude_screen import YES_NO as YES_NO
from aisquare.core.agent_adapters.claude_screen import background_tasks as background_tasks
from aisquare.core.agent_adapters.claude_screen import box_drawn as box_drawn
from aisquare.core.agent_adapters.claude_screen import box_idle as box_idle
from aisquare.core.agent_adapters.claude_screen import box_mark as box_mark
from aisquare.core.agent_adapters.claude_screen import box_unsafe as box_unsafe
from aisquare.core.agent_adapters.claude_screen import composer_text as composer_text
from aisquare.core.agent_adapters.claude_screen import cut_box as cut_box
from aisquare.core.agent_adapters.claude_screen import dialog_region as dialog_region
from aisquare.core.agent_adapters.claude_screen import input_box_at as input_box_at
from aisquare.core.agent_adapters.claude_screen import input_text as input_text
from aisquare.core.agent_adapters.claude_screen import modal_showing as modal_showing
from aisquare.core.agent_adapters.claude_screen import prompt_showing as prompt_showing
from aisquare.core.agent_adapters.claude_screen import run_anyway as run_anyway
from aisquare.core.agent_adapters.claude_screen import strip_escapes as strip_escapes
from aisquare.core.agent_adapters.claude_screen import tail as tail
from aisquare.core.agent_adapters.claude_screen import (
    teach_auto_mode_stands as teach_auto_mode_stands,
)
from aisquare.core.agent_adapters.claude_screen import text_unsafe as text_unsafe
from aisquare.core.agent_adapters.types import ScreenPrompt as Prompt

__all__ = [
    "ACCOUNT_PROMPT_SAID",
    "BACKGROUND_WORK",
    "BOX_BODY_LINES",
    "FOOTER_LINES",
    "INPUT_LINE",
    "LIVE_SPINNER",
    "MODAL_FOOTER",
    "NO_BOX_REFUSED",
    "OPTION",
    "PANE_ESCAPES",
    "PROMPT_MARK",
    "QUESTION_REFUSED",
    "RATING",
    "RATING_DISMISS_KEY",
    "RATING_SAID",
    "RULE",
    "SHELL_MARK",
    "SPINNER_LINES",
    "TAIL_LINES",
    "TEACH_AUTO_MODE_SAID",
    "TEACH_AUTO_MODE_WORDS",
    "TRUST",
    "WORKING",
    "YES_NO",
    "Prompt",
    "background_tasks",
    "box_drawn",
    "box_idle",
    "box_mark",
    "box_unsafe",
    "composer_text",
    "cut_box",
    "dialog_region",
    "input_box_at",
    "input_text",
    "modal_showing",
    "prompt_showing",
    "run_anyway",
    "strip_escapes",
    "tail",
    "teach_auto_mode_stands",
    "text_unsafe",
]
