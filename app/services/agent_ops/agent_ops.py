import agentops

from app.core.config import settings

def init_agentops() -> None:
    """Initialize AgentOps from the app entrypoint only."""
    if settings.AGENTOPS_API_KEY:
        agentops.init(settings.AGENTOPS_API_KEY, auto_start_session=False)
