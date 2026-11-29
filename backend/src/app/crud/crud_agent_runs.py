from fastcrud import FastCRUD

from ..models.agent_run import AgentRun
from ..schemas.agent_run import AgentRunCreateInternal, AgentRunDelete, AgentRunRead, AgentRunUpdate

# No soft delete (AgentRun has no is_deleted); a run is resolved to status='done', not removed.
CRUDAgentRun = FastCRUD[AgentRun, AgentRunCreateInternal, AgentRunUpdate, AgentRunUpdate, AgentRunDelete, AgentRunRead]
crud_agent_runs = CRUDAgentRun(AgentRun)
