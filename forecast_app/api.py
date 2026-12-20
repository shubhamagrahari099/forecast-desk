"""FastAPI application: one HTML page plus the JSON API. Run with `uvicorn app:app`."""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse

from . import auth, config, review, runs, storage, threads
from . import telemetry as obs


@asynccontextmanager
async def lifespan(_app):
    storage.setup()
    obs.start()
    logging.getLogger("uvicorn.error").info("Forecast desk: %s", config.summary())
    yield


app = FastAPI(title="Forecast desk", lifespan=lifespan)
app.middleware("http")(obs.middleware)
for module in (auth, runs, threads, review):
    app.include_router(module.router)


@app.get("/")
def home():
    return FileResponse(config.INDEX_HTML)


@app.get("/config")
def settings():
    return {"aws": config.aws(), "chat": config.chat_enabled()}
