from notifications.templates.agent_adherence import AdherenceParams, AgentAdherenceTemplate
from notifications.templates.agent_state_duration import AgentStateDurationTemplate, StateDurationParams
from notifications.templates.base import NO_OPINION, Evaluation, Template
from notifications.templates.queue_backlog import QueueBacklogParams, QueueBacklogTemplate
from notifications.templates.queue_sla import QueueSlaParams, QueueSlaTemplate

REGISTRY: dict[str, Template] = {t.name: t for t in (
    QueueSlaTemplate(), QueueBacklogTemplate(), AgentAdherenceTemplate(), AgentStateDurationTemplate())}

__all__ = ["REGISTRY", "NO_OPINION", "Evaluation", "Template", "QueueSlaParams", "QueueBacklogParams",
           "AdherenceParams", "StateDurationParams"]
