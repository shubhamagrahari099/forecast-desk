"""API entry point: `uvicorn app:app`. All code lives in forecast_app/."""
from forecast_app import config

config.bootstrap()

from forecast_app.api import app  # noqa: E402  (settings must be loaded first)

__all__ = ["app"]
