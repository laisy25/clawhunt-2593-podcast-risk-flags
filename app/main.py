"""FastAPI 入口：异常映射、健康检查、路由挂载。"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import __version__
from app.api.podcast_risk_flags import router as podcast_router
from app.db import get_session_factory, ping
from app.errors import DomainError
from app.schemas import HealthOut

app = FastAPI(
    title="会员空间平台 · 播客内容风险标红复核队列",
    version=__version__,
    description="S6-POD-009：AI 标红入队与员工处理接口。AI 输出只进复核队列，不自动对外发送、不自动删改节目。",
)


@app.exception_handler(DomainError)
async def _domain_error_handler(_request: Request, exc: DomainError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.payload()})


@app.get("/health", response_model=HealthOut, tags=["ops"])
def health() -> HealthOut:
    session = get_session_factory()()
    try:
        db_ok = ping(session)
    finally:
        session.close()
    return HealthOut(status="ok", database="ok" if db_ok else "down", app_version=__version__)


app.include_router(podcast_router)
