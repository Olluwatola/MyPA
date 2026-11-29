from fastcrud import FastCRUD

from ..models.tool_grant import ToolGrant
from ..schemas.tool_grant import ToolGrantCreateInternal, ToolGrantDelete, ToolGrantRead, ToolGrantUpdate

CRUDToolGrant = FastCRUD[
    ToolGrant, ToolGrantCreateInternal, ToolGrantUpdate, ToolGrantUpdate, ToolGrantDelete, ToolGrantRead
]
crud_tool_grants = CRUDToolGrant(ToolGrant)
