"""The `craft` tier: Plan → Execute (DR-003, DR-083).

The tier for anything that needs a plan — a feature, a bug fix, a change
across many files. It is a stage list handed to the shared staged runner.

There is no separate Validate stage (DR-083): Execute checks its own work
before it finishes, by running it.
"""

from __future__ import annotations

from ..tiers import CRAFT
from .base import register_workflow
from .staged import StagedWorkflow, WorkflowBounds
from .stages import EXECUTE, PLAN

__all__ = ["CraftWorkflow", "CRAFT_STAGES"]

CRAFT_STAGES: tuple[str, ...] = (PLAN, EXECUTE)


class CraftWorkflow(StagedWorkflow):
    def __init__(self, bounds: WorkflowBounds | None = None, **kwargs) -> None:
        super().__init__(CRAFT, CRAFT_STAGES, bounds=bounds, **kwargs)


register_workflow(CRAFT, CraftWorkflow)
