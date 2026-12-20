"""Isolated timeout/recovery evidence. Does not touch the live database or real AWS."""
import os
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

def main():
    os.environ.update(FORECAST_MODE="local",ENABLE_CHAT="1",CW_EXPORT="0",
                      CHAT_MODEL="amazon.nova-micro-v1:0",EMBED_MODEL="amazon.titan-embed-text-v2:0",
                      AWS_DEFAULT_REGION="ap-southeast-2")
    import forecast as f
    from fastapi.testclient import TestClient
    from unittest.mock import Mock
    import io
    with TemporaryDirectory() as folder:
        f.DB=Path(folder)/"demo.sqlite"
        import app
        c=TestClient(app.app)
        c.post("/login/A")
        sample=(f.DATA/"demand.csv").read_bytes().splitlines()[:15]
        path=c.post("/runs",content=b"\n".join(sample)).json()["status_url"]
        question={"question":"How did it finish?"}
        with patch.object(app,"status",side_effect=TimeoutError):
            first=c.post(path+"/chat",json=question)
        f.drain(0)
        model=Mock()
        model.invoke_model.side_effect=lambda **kwargs:{"body":io.BytesIO(b'{"embedding":[1],"inputTextTokenCount":2}')}
        model.converse.return_value={"output":{"message":{"content":[{"text":json.dumps(
            {"answer":"One success","citations":[]})}]}},"usage":{"inputTokens":100,"outputTokens":20}}
        with patch.object(app.assistant_api,"client",return_value=model):
            second=c.post(path+"/chat",json=question)
        traces=c.get(path+"/observability").json()["traces"]
        assert first.status_code==503 and second.status_code==200
        assert traces[0]["stages"][0]["success"]==1
        print(json.dumps({"simulation":"Injected tool timeout, synthetic provider responses and usage",
                         "timeout":traces[1],"recovery":traces[0]},indent=2))

if __name__=="__main__":
    main()
