import io
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import upload
from forecast_app import aws as cloud
from forecast_app import config, pipeline, runs, storage
from forecast_app import telemetry as obs
from forecast_app.chat import assistant, intent, prompts, providers


@pytest.mark.parametrize("mode",["A1","A2"])
def test_sqs(aws,tmp_path,mode):
    token=upload(aws)
    path="/runs?mode="+mode+"&upload="+token
    run=aws.post(path).json()["status_url"]
    assert aws.post(path).json()["duplicate"]
    db=storage.connect()
    with ThreadPoolExecutor(8) as pool:
        for _ in range(200):
            if not cloud.consume(db,pool,pipeline.process,8,.001,1) and aws.get(run).json()["pending"]==0:
                break
    assert aws.get(run).json()["success"]==(1000 if mode=="A1" else 999)
    file=tmp_path/(mode+".csv")
    file.write_bytes(aws.get(run+"/results.csv").content)
    subprocess.run([sys.executable,config.DATA.parent/"check_results.py",mode,file],check=True)
    aws.post("/login/B",headers={"password":"beta"})
    assert aws.post(path).status_code==422
    assert aws.get(run).status_code==404
    assert aws.post(run+"/chat",json={"question":"status?"}).status_code==404


def test_chat(aws,monkeypatch):
    monkeypatch.setattr(intent, "classify", lambda q, **kw: ("method", False))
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
    monkeypatch.setattr(providers,"bedrock",lambda:fake)
    body={"question":"forecast method?"}
    assert "P01" in aws.post(path,json=body).json()["sources"]
    fake.citation="P09"
    assert aws.post(path,json=body).status_code==503


@pytest.mark.parametrize("chat_down,embed_down",[(True,True),(False,True),(True,False),(False,False)])
def test_independent_fallbacks(aws,monkeypatch,chat_down,embed_down):
    monkeypatch.setattr(intent, "classify", lambda q, **kw: ("method", False))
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
        raise AssertionError(kw)
    monkeypatch.setattr(providers,"local_llm",lambda:False)
    monkeypatch.setattr(providers,"bedrock",lambda:Fake())
    monkeypatch.setattr(providers,"local",offline)
    response=aws.post(path,json={"question":"What forecast method was used?"})
    if chat_down:
        assert response.status_code==503
        return
    result=response.json()
    assert (result["chat_model"]=="Bedrock")== (not chat_down)
    assert (result["embedding_model"]=="Bedrock")== (not embed_down)
    assert ("texts" in calls)==embed_down
    assert list(result["sources"])==["P01"]


def test_trace_timeout_recovery_and_cost(aws,monkeypatch):
    monkeypatch.setattr(intent, "classify", lambda q, **kw: ("other", False))
    path=aws.post("/runs?upload="+upload(aws)).json()["status_url"]
    monkeypatch.setenv("AWS_DEFAULT_REGION","ap-southeast-2")
    monkeypatch.setenv("CHAT_MODEL",obs.models["input"])
    monkeypatch.setenv("EMBED_MODEL",obs.models["embedding"])
    question={"question":"secret-test-phrase"}
    def slow(*args):
        raise TimeoutError()
    with monkeypatch.context() as patch:
        patch.setattr(runs,"status",slow)
        error=aws.post(path+"/chat",json=question)
        assert error.status_code==503
    class Fake:
        def invoke_model(self,**kwargs):
            return {"body":io.BytesIO(b'{"embedding":[1,0],"inputTextTokenCount":2}')}
        def converse(self,**kwargs):
            return {"usage":{"inputTokens":100,"outputTokens":20},
                    "output":{"message":{"content":[{"text":json.dumps(dict(answer="ok",citations=[]))}]}}}
    monkeypatch.setattr(providers,"bedrock",lambda:Fake())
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
    (dict(answer="Use a 14-day window.",citations=["P09"]),None),   # retired, never retrieved
    (dict(answer="It uses an average.",citations=[]),None),         # required P01 missing
])
def test_open_source_model_is_validated(aws,monkeypatch,reply,expected):
    monkeypatch.setattr(intent, "classify", lambda q, **kw: ("method", False))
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
        raise AssertionError(kw)
    monkeypatch.setattr(providers,"bedrock",lambda:Down())
    monkeypatch.setattr(providers,"local_llm",lambda:True)
    monkeypatch.setattr(providers,"local",offline)
    response=aws.post(path,json={"question":"How is the forecast calculated?"})
    result=response.json()
    assert seen and seen[0]["system"]==prompts.SYSTEM_V2+prompts.LOCAL_HINTS and "P01" in seen[0]["citations"]
    assert "Policies you may cite:" in seen[0]["generate"]
    assert "P09" not in seen[0]["citations"]
    if expected is None:
        assert response.status_code==503
        return
    assert result["chat_model"]==expected and result["embedding_model"]=="bge-small-en-v1.5 (local)"
    assert list(result["sources"])==["P01"]
    assert result["prompt"]=="v2-local"


GROK="https://api.x.ai/v1/chat/completions"


def bedrock_down(monkeypatch):
    from botocore.exceptions import ClientError
    class Down:
        def __getattr__(self,name):
            def reject(**kw):
                raise ClientError({"Error":{"Code":"ValidationException","Message":"Operation not allowed"}},name)
            return reject
    monkeypatch.setattr(providers,"bedrock",lambda:Down())
    monkeypatch.setenv("LOCAL_FALLBACK","1")
    monkeypatch.setenv("LLM_API_KEY","xai-secret-test-key")
    monkeypatch.setenv("LLM_API_MODEL","grok-test")


def offline_models(monkeypatch,qwen=None):
    def offline(**kw):
        if "texts" in kw:
            return dict(value=[[1,0] for _ in kw["texts"]],model="bge-small-en-v1.5 (local)")
        if "generate" in kw:
            return dict(value=qwen,model="Qwen2.5-1.5B-Instruct (local)")
        if "choose" in kw:
            return dict(value=kw["actions"][1],model="Qwen2.5-1.5B-Instruct (local)")
        raise AssertionError(kw)
    monkeypatch.setattr(providers,"local",offline)
    monkeypatch.setattr(providers,"local_llm",lambda:qwen is not None)


def grok(rsps,reply,status=200):
    body={"choices":[{"message":{"content":json.dumps(reply)}}],"usage":{"prompt_tokens":120,"completion_tokens":20}}
    rsps.add("POST",GROK,json=body if status==200 else {"error":"boom"},status=status)


@pytest.mark.parametrize("reply,status,qwen,expected",[
    (dict(answer="It is the mean of the latest seven days.",citations=["P01"]),200,None,"grok-test (xAI API)"),
    (None,500,dict(answer="Mean of seven days.",citations=["P01"]),"Qwen2.5-1.5B-Instruct (local)"),
    (dict(answer="Use a 14-day window.",citations=["P09"]),200,None,None),
])
def test_grok_api_fallback_is_validated(aws,monkeypatch,reply,status,qwen,expected):
    monkeypatch.setattr(intent, "classify", lambda q, **kw: ("method", False))
    import responses
    path=aws.post("/runs?upload="+upload(aws)).json()["status_url"]+"/chat"
    bedrock_down(monkeypatch)
    offline_models(monkeypatch,qwen)
    with responses.RequestsMock() as rsps:
        grok(rsps,reply,status)
        response=aws.post(path,json={"question":"How is the forecast calculated?"})
        result=response.json()
        sent=json.loads(rsps.calls[0].request.body)
        assert rsps.calls[0].request.headers["Authorization"]=="Bearer xai-secret-test-key"
    assert sent["model"]=="grok-test" and sent["messages"][0]["content"]==prompts.SYSTEM_V2
    schema=sent["response_format"]["json_schema"]["schema"]
    assert "P09" not in json.dumps(schema) and "P01" in json.dumps(schema)
    if expected is None:
        assert response.status_code==503
        return
    assert result["chat_model"]==expected and list(result["sources"])==["P01"]
    assert result["prompt"]==("v2" if expected=="grok-test (xAI API)" else "v2-local")
    traces=json.dumps(aws.get(path.rsplit("/",1)[0]+"/observability").json())
    assert "xai-secret-test-key" not in traces


def test_grok_review_draft(aws,monkeypatch):
    import responses
    from forecast_app import review
    bedrock_down(monkeypatch)
    offline_models(monkeypatch)
    evidence=dict(run="r",failures=[dict(sid="S0005",attempts=3,error="Temporary upstream error")],
                  policies={"P03":"x","P04":"y"})
    with responses.RequestsMock() as rsps:
        grok(rsps,{"recommendation":review.ACTIONS[2]})
        assert assistant.recommend(evidence,review.ACTIONS)==(review.ACTIONS[2],"grok-test (xAI API)")
        sent=json.loads(rsps.calls[0].request.body)
    assert sent["response_format"]["json_schema"]["schema"]["properties"]["recommendation"]["enum"]==list(review.ACTIONS)
    with responses.RequestsMock() as rsps:
        import requests
        rsps.add("POST",GROK,body=requests.exceptions.ConnectionError("down"))
        with pytest.raises(ValueError,match="No review model"):
            assistant.recommend(evidence,review.ACTIONS)


def test_groq_strict_rejection_retries_in_json_mode(aws,monkeypatch):
    monkeypatch.setattr(intent, "classify", lambda q, **kw: ("method", False))
    import responses
    path=aws.post("/runs?upload="+upload(aws)).json()["status_url"]+"/chat"
    bedrock_down(monkeypatch)
    offline_models(monkeypatch)
    monkeypatch.setenv("LLM_API_BASE","https://api.groq.com/openai/v1")
    monkeypatch.setenv("LLM_API_MODEL","openai/gpt-oss-120b")
    monkeypatch.setenv("LLM_API_REASONING_EFFORT","low")
    url="https://api.groq.com/openai/v1/chat/completions"
    fenced="```json\n"+json.dumps(dict(answer="The mean of the latest seven days.",citations=["P01"]))+"\n```"
    with responses.RequestsMock() as rsps:
        rsps.add("POST",url,json={"error":{"message":"invalid JSON schema for response_format"}},status=400)
        rsps.add("POST",url,json={"choices":[{"message":{"content":fenced}}],"usage":{"prompt_tokens":9,"completion_tokens":5}})
        response=aws.post(path,json={"question":"How is the forecast calculated?"})
        result=response.json()
        first,second=(json.loads(c.request.body) for c in rsps.calls)
    assert first["response_format"]["type"]=="json_schema" and second["response_format"]=={"type":"json_object"}
    assert "JSON schema" in second["messages"][0]["content"] and first["reasoning_effort"]=="low"
    assert result["chat_model"]=="openai/gpt-oss-120b (Groq API)" and list(result["sources"])==["P01"]


def test_api_rate_limit_is_retried(aws,monkeypatch):
    import responses
    bedrock_down(monkeypatch)
    monkeypatch.setattr("time.sleep",lambda s:None)
    with responses.RequestsMock() as rsps:
        rsps.add("POST",GROK,status=429,headers={"retry-after":"1"},json={})
        grok(rsps,dict(answer="ok",citations=[]))
        assert providers.api_chat("s","u",providers.reply_schema([]))[0]=={"answer":"ok","citations":[]}
    with responses.RequestsMock() as rsps:
        for _ in range(3):
            rsps.add("POST",GROK,status=429,json={})
        with pytest.raises(ValueError,match="HTTP 429"):
            providers.api_chat("s","u",providers.reply_schema([]))


def test_refused_bedrock_is_skipped_until_retry(aws,monkeypatch):
    """Zero quota: one refused call, then the API answers directly until BEDROCK_RETRY_SECONDS pass."""
    monkeypatch.setattr(intent, "classify", lambda q, **kw: ("method", False))
    import responses
    path=aws.post("/runs?upload="+upload(aws)).json()["status_url"]+"/chat"
    bedrock_down(monkeypatch)
    offline_models(monkeypatch)
    calls=[]
    down=providers.bedrock()
    monkeypatch.setattr(providers,"bedrock",lambda:calls.append(1) or down)
    body={"question":"How is the forecast calculated?"}
    with responses.RequestsMock() as rsps:
        for _ in range(2):
            grok(rsps,dict(answer="The mean of the latest seven days.",citations=["P01"]))
        for _ in range(2):
            assert aws.post(path,json=body).json()["chat_model"]=="grok-test (xAI API)"
    assert len(calls)==2            # embedding + chat refused once each, then skipped
    monkeypatch.setenv("BEDROCK_RETRY_SECONDS","0")
    with responses.RequestsMock() as rsps:
        grok(rsps,dict(answer="The mean of the latest seven days.",citations=["P01"]))
        aws.post(path,json=body)
    assert len(calls)==4


def test_run_ids_are_not_counted_as_numbers():
    from forecast_app.chat import guards
    info=dict(status="complete",success=1000,failed=0,errors=[])
    ok="The run ByH5mTClh04VRZn_ztx1bQ is complete with 1,000 successful tasks."
    assert guards.numbers_ok(ok,info,{},"A1")
    assert not guards.numbers_ok("The run is complete with 1000 successful tasks in 42 minutes.",info,{},"A1")


def test_run_reply_answers_the_pending_question(aws,monkeypatch):
    monkeypatch.setattr(intent, "classify", lambda q, **kw: ("method", False))
    run=aws.post("/runs?mode=A1&upload="+upload(aws)).json()["id"]
    seen=[]
    def ask(target,question,info,context):
        seen.append(question)
        return {"answer":"ok","sources":{}}
    monkeypatch.setattr(assistant,"ask",ask)
    tid=aws.post("/threads").json()["id"]
    def send(q):
        return aws.post("/threads/"+tid+"/messages",json={"question":q}).json()
    assert send("How is the prediction made?")["run"] is None
    assert send("A1")["run"]==run
    assert seen==["How is the prediction made? (A1)"]
    send("A1")                      # a second bare reference is a plain status question
    assert seen[-1]=="A1"


def test_generated_forecast_count_is_status():
    from forecast_app.chat import guards
    question = "How many forecasts were successfully generated?"
    info = {"success": 999, "total": 1000}
    assert guards.required_policies("status") == []
    assert guards.numbers_ok("999 successful", info, {}, question, "status")
    assert not guards.numbers_ok("1000 successful", info, {}, question, "status")
    assert guards.required_policies("method") == ["P01"]
