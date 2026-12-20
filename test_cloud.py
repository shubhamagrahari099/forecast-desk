import io
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from moto import mock_aws
from fastapi.testclient import TestClient

import forecast as f
import cloud
import assistant_api as ai


@pytest.fixture
def aws(tmp_path,monkeypatch):
    monkeypatch.setattr(f,"DB",tmp_path/"aws.sqlite")
    monkeypatch.setattr(cloud,"enabled",True)
    for key,val in dict(AWS_DEFAULT_REGION="us-east-1",UPLOAD_BUCKET="forecast-fixture",
                        PASSWORD_A="alpha",PASSWORD_B="beta",ENABLE_CHAT="1",
                        CHAT_MODEL="test",EMBED_MODEL="test").items():
        monkeypatch.setenv(key,val)
    from app import app
    f.setup()
    import telemetry
    telemetry.setup()
    with mock_aws():
        cloud.client.cache_clear()
        cloud.client("s3").create_bucket(Bucket="forecast-fixture")
        url=cloud.client("sqs").create_queue(QueueName="work")["QueueUrl"]
        monkeypatch.setenv("QUEUE_URL",url)
        c=TestClient(app)
        assert c.post("/login/A").status_code==401
        assert c.post("/login/A",headers={"password":"alpha"}).is_success
        yield c
        cloud.client.cache_clear()
        ai.index.cache_clear()


def upload(c):
    t=c.post("/uploads").json()
    assert t["fields"]["key"]=="uploads/A/"+t["token"]+".csv"
    cloud.client("s3").put_object(Bucket="forecast-fixture",Key=t["fields"]["key"],
                                  Body=(f.DATA/"demand.csv").read_bytes())
    return t["token"]


@pytest.mark.parametrize("mode",["A1","A2"])
def test_sqs(aws,tmp_path,mode):
    token=upload(aws)
    path="/runs?mode="+mode+"&upload="+token
    run=aws.post(path).json()["status_url"]
    assert aws.post(path).json()["duplicate"]
    db=f.connect()
    with ThreadPoolExecutor(8) as pool:
        for _ in range(200):
            if not cloud.consume(db,pool,f.process,8,.001,1) and aws.get(run).json()["pending"]==0:
                break
    assert aws.get(run).json()["success"]==(1000 if mode=="A1" else 999)
    file=tmp_path/(mode+".csv")
    file.write_bytes(aws.get(run+"/results.csv").content)
    subprocess.run([sys.executable,f.DATA.parent/"check_results.py",mode,file],check=True)
    aws.post("/login/B",headers={"password":"beta"})
    assert aws.post(path).status_code==422
    assert aws.get(run).status_code==404
    assert aws.post(run+"/chat",json={"question":"status?"}).status_code==404


def test_chat(aws,monkeypatch):
    path=aws.post("/runs?upload="+upload(aws)).json()["status_url"]+"/chat"
    class Fake:
        citation="P01"
        def invoke_model(self,**kwargs):
            return {"body":io.BytesIO(b'{"embedding":[1,0]}')}
        def converse(self,**kwargs):
            data=json.loads(kwargs["messages"][0]["content"][0]["text"])
            assert data["status"]["total"]==1000 and "P09" not in data["rules"]
            answer=json.dumps(dict(answer="Seven days",citations=[self.citation]))
            return {"output":{"message":{"content":[{"text":answer}]}}}
    fake=Fake()
    monkeypatch.setattr(ai,"client",lambda _:fake)
    body={"question":"forecast method?"}
    assert "P01" in aws.post(path,json=body).json()["sources"]
    fake.citation="P09"
    assert aws.post(path,json=body).status_code==503


@pytest.mark.parametrize("chat_down,embed_down",[(True,True),(False,True),(True,False),(False,False)])
def test_independent_fallbacks(aws,monkeypatch,chat_down,embed_down):
    from botocore.exceptions import ClientError
    path=aws.post("/runs?upload="+upload(aws)).json()["status_url"]+"/chat"
    monkeypatch.setenv("LOCAL_FALLBACK","1")
    calls=[]
    def reject():
        raise ClientError({"Error":{"Code":"ValidationException","Message":"Operation not allowed"}},"InvokeModel")
    class Fake:
        def invoke_model(self,**kwargs):
            if embed_down:
                reject()
            return {"body":io.BytesIO(b'{"embedding":[1,0]}')}
        def converse(self,**kwargs):
            if chat_down:
                reject()
            answer=json.dumps(dict(answer="Seven days",citations=["P01"]))
            return {"output":{"message":{"content":[{"text":answer}]}}}
    def offline(**kw):
        calls.extend(kw)
        if "texts" in kw:
            return dict(value=[[0,1] for _ in kw["texts"]],model="Potion 2M")
        return dict(value="method",model="SmolLM2-135M-Instruct")
    monkeypatch.setattr(ai,"local_llm",lambda:False)
    monkeypatch.setattr(ai,"client",lambda _:Fake())
    monkeypatch.setattr(ai,"local",offline)
    result=aws.post(path,json={"question":"What forecast method was used?"}).json()
    assert (result["chat_model"]=="Bedrock")== (not chat_down)
    assert (result["embedding_model"]=="Bedrock")== (not embed_down)
    assert ("texts" in calls)==embed_down and ("question" in calls)==chat_down
    assert list(result["sources"])==["P01"]


def test_trace_timeout_recovery_and_cost(aws,monkeypatch):
    import app
    import telemetry as obs
    path=aws.post("/runs?upload="+upload(aws)).json()["status_url"]
    monkeypatch.setenv("AWS_DEFAULT_REGION","ap-southeast-2")
    monkeypatch.setenv("CHAT_MODEL",obs.models["input"])
    monkeypatch.setenv("EMBED_MODEL",obs.models["embedding"])
    question={"question":"secret-test-phrase"}
    def slow(*args):
        raise TimeoutError()
    with monkeypatch.context() as patch:
        patch.setattr(app,"status",slow)
        error=aws.post(path+"/chat",json=question)
        assert error.status_code==503
    class Fake:
        def invoke_model(self,**kwargs):
            return {"body":io.BytesIO(b'{"embedding":[1,0],"inputTextTokenCount":2}')}
        def converse(self,**kwargs):
            return {"usage":{"inputTokens":100,"outputTokens":20},
                    "output":{"message":{"content":[{"text":json.dumps(dict(answer="ok",citations=[]))}]}}}
    monkeypatch.setattr(ai,"client",lambda _:Fake())
    ok=aws.post(path+"/chat",json=question)
    assert ok.status_code==200
    data=aws.get(path+"/observability").json()
    first,second=data["traces"][:2]
    assert first["request_id"]==ok.headers["x-request-id"]
    assert second["request_id"]==error.headers["x-request-id"]
    assert second["stages"][0]["error"]=="TimeoutError"
    assert first["tokens"]=={"input":100,"output":20,"embedding":22}
    assert first["usd"]==pytest.approx((100*.037+20*.148+22*.026004)/1e6)
    assert not first["incomplete"]
    assert {s["stage"] for s in first["stages"]} >= {"tool.status","retrieval","llm"}
    assert data["origin"]
    class Logs:
        def put_log_events(self,**kw):
            assert "secret-test-phrase" not in json.dumps(kw)
            assert "alpha" not in json.dumps(kw)
            return {}
    obs.flush(Logs())
    assert aws.get(path+"/observability").json()["traces"][0]["exported"]
    aws.post("/login/B",headers={"password":"beta"})
    assert aws.get(path+"/observability").status_code==404


def test_visibility_heartbeat(aws,monkeypatch):
    """A long task must not reappear on the queue while it is still running."""
    import threading
    sqs=cloud.client("sqs")
    url=sqs.create_queue(QueueName="slow")["QueueUrl"]
    sqs.send_message(QueueUrl=url,MessageBody="x")
    monkeypatch.setattr(cloud,"VISIBILITY",1)
    handle=sqs.receive_message(QueueUrl=url,VisibilityTimeout=1)["Messages"][0]["ReceiptHandle"]
    calls=[]
    real=sqs.change_message_visibility
    def spy(**kw):
        calls.append(kw["VisibilityTimeout"])
        return real(**kw)
    monkeypatch.setattr(sqs,"change_message_visibility",spy)
    release=threading.Event()
    seen=[]
    def probe():
        # Poll for a redelivery while the slow task runs.
        for _ in range(4):
            seen.extend(sqs.receive_message(QueueUrl=url,WaitTimeSeconds=0).get("Messages",[]))
            time.sleep(.5)
        release.set()
    with ThreadPoolExecutor(2) as pool:
        slow=pool.submit(release.wait)
        threading.Thread(target=probe).start()
        cloud.heartbeat(sqs,url,[(handle,slow)],every=.3)
    assert calls and not seen
    fast=ThreadPoolExecutor(1).submit(lambda:True)
    fast.result()
    calls.clear()
    cloud.heartbeat(sqs,url,[(handle,fast)],every=.3)
    assert not calls


@pytest.mark.parametrize("reply,expected",[
    (dict(answer="It averages the latest seven days (P01).",citations=["P01"]),"Qwen2.5-1.5B-Instruct (local)"),
    (dict(answer="Use a 14-day window.",citations=["P09"]),ai.GUIDED),   # retired, never retrieved
    (dict(answer="It uses an average.",citations=[]),ai.GUIDED),         # required P01 missing
])
def test_open_source_model_is_validated(aws,monkeypatch,reply,expected):
    from botocore.exceptions import ClientError
    path=aws.post("/runs?upload="+upload(aws)).json()["status_url"]+"/chat"
    monkeypatch.setenv("LOCAL_FALLBACK","1")
    class Down:
        def __getattr__(self,name):
            def reject(**kw):
                raise ClientError({"Error":{"Code":"ValidationException","Message":"Operation not allowed"}},name)
            return reject
    seen=[]
    def offline(**kw):
        if "texts" in kw:
            return dict(value=[[1,0] for _ in kw["texts"]],model="bge-small-en-v1.5 (local)")
        if "generate" in kw:
            seen.append(kw)
            return dict(value=reply,model="Qwen2.5-1.5B-Instruct (local)")
        return dict(value="method",model="SmolLM2-135M-Instruct")
    monkeypatch.setattr(ai,"client",lambda _:Down())
    monkeypatch.setattr(ai,"local_llm",lambda:True)
    monkeypatch.setattr(ai,"local",offline)
    result=aws.post(path,json={"question":"How is the forecast calculated?"}).json()
    assert seen and seen[0]["system"]==ai.SYSTEM+ai.LOCAL_HINTS and "P01" in seen[0]["citations"]
    assert "Policies you may cite:" in seen[0]["generate"]
    assert "P09" not in seen[0]["citations"]
    assert result["chat_model"]==expected and result["embedding_model"]=="bge-small-en-v1.5 (local)"
    assert list(result["sources"])==["P01"]
    assert result["prompt"]==("v2-local" if expected!=ai.GUIDED else "v2")
