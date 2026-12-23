from app.modules.tasker.dto import TaskClaimOutcome


class TaskRefusedError(Exception):
    """What the customer is told instead of getting the reward."""

    def __init__(self, outcome: TaskClaimOutcome) -> None:
        super().__init__(outcome.value)
        self.outcome = outcome
