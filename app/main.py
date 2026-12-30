"""FastAPI entry point:  uvicorn app.main:app --reload"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI

from app import __version__
from app.api.routes import router
from app.config import Settings, get_settings
from app.db.database import init_db


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_db(settings.db_path)                       # creates data/ and the tables on first start
        yield

    app = FastAPI(title="SiteSync AI", version=__version__, lifespan=lifespan,
                  description="WhatsApp site chats -> construction events -> milestone progress -> daily site report.")
    app.state.settings = settings
    app.include_router(router)
    return app


app = create_app()
