"""Shared fixtures. Every test gets its own SQLite file and a clean model/secret environment."""
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from forecast_app import aws as cloud
from forecast_app import config, storage
from forecast_app.chat import providers, retrieval

CLEARED = ("LLM_API_KEY", "LLM_API_MODEL", "LLM_API_BASE", "LLM_API_REASONING_EFFORT", "FORECAST_PROFILE",
           "USE_BEDROCK", "LOCAL_FALLBACK", "LOCAL_CHAT", "BEDROCK_RETRY_SECONDS", "CHAT_PROMPT", "QUEUE_URL", "CW_EXPORT", "MODEL_ROOT")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Never read the developer's .env (it may hold a real API key) or their local database."""
    for key in CLEARED:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("FORECAST_SECRETS", str(tmp_path / "no-secrets.env"))
    monkeypatch.setenv("FORECAST_DB", str(tmp_path / "test.sqlite"))
    monkeypatch.setenv("FORECAST_MODE", "local")
    retrieval.titan_index.cache_clear()
    providers._unavailable.clear()
    yield
    cloud.client.cache_clear()
    retrieval.titan_index.cache_clear()


@pytest.fixture
def local_client():
    from forecast_app.api import app
    storage.setup()
    return TestClient(app)


@pytest.fixture
def aws(monkeypatch):
    for key, val in dict(FORECAST_MODE="aws", USE_BEDROCK="1", AWS_DEFAULT_REGION="us-east-1",
                         UPLOAD_BUCKET="forecast-fixture", PASSWORD_A="alpha", PASSWORD_B="beta",
                         ENABLE_CHAT="1", CHAT_MODEL="test", EMBED_MODEL="test").items():
        monkeypatch.setenv(key, val)
    from forecast_app.api import app
    storage.setup()
    with mock_aws():
        cloud.client.cache_clear()
        cloud.client("s3").create_bucket(Bucket="forecast-fixture")
        url = cloud.client("sqs").create_queue(QueueName="work")["QueueUrl"]
        monkeypatch.setenv("QUEUE_URL", url)
        c = TestClient(app)
        assert c.post("/login/A").status_code == 401
        assert c.post("/login/A", headers={"password": "alpha"}).is_success
        yield c
        cloud.client.cache_clear()


def upload(c):
    t = c.post("/uploads").json()
    assert t["fields"]["key"] == "uploads/A/" + t["token"] + ".csv"
    cloud.client("s3").put_object(Bucket="forecast-fixture", Key=t["fields"]["key"],
                                  Body=(config.DATA / "demand.csv").read_bytes())
    return t["token"]
