from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.agent.graph import run_agent
from app.ai.llm import get_llm
from app.auth import Principal, require

router = APIRouter(prefix="/v1")


def llm_dep():
    return get_llm()


class CopilotIn(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    allow_writes: bool = False   # even when true, the agent can only *request* approval, never grant it


@router.post("/copilot")
async def copilot(b: CopilotIn, p: Principal = Depends(require("viewer")), llm=Depends(llm_dep)):
    if llm is None:
        raise HTTPException(503, "No LLM configured (set OPENAI_API_KEY). Deterministic features remain available.")
    r = await run_agent(llm, p, b.question, b.allow_writes)
    return dict(answer=r.answer, status=r.status, steps=r.steps, run_id=r.run_id, tool_log=r.tool_log)
