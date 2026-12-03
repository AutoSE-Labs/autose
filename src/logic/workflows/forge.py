"""The `forge` tier: Design → Plan → Execute (DR-003, DR-083).

For architecture-level work, changes spanning many files, or a task that
requires the system to make significant design decisions of its own. It is
`craft` with one stage added in front. That stage reads and reasons but writes
nothing: its note is handed to Plan and Execute as the approach already
decided. (The Pro edition's Design stage also writes a decision record; DR-054.)

There is no separate Validate stage (DR-083): Execute checks its own work
before it finishes. It keeps a separate `tuning:` section from `craft`, so a
repo that wants to bound one need not bound the other.
"""

from __future__ import annotations

from ..tiers import FORGE
from .base import register_workflow
from .staged import StagedWorkflow, WorkflowBounds
from .stages import DESIGN, EXECUTE, PLAN

__all__ = ["ForgeWorkflow", "FORGE_STAGES"]

FORGE_STAGES: tuple[str, ...] = (DESIGN, PLAN, EXECUTE)


class ForgeWorkflow(StagedWorkflow):
    def __init__(self, bounds: WorkflowBounds | None = None, **kwargs) -> None:
        super().__init__(FORGE, FORGE_STAGES, bounds=bounds, **kwargs)


register_workflow(FORGE, ForgeWorkflow)
