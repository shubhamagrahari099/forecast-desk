import os
import subprocess
import sys
import forecast as f
from fastapi.testclient import TestClient


def test_local(tmp_path,monkeypatch):
    monkeypatch.setattr(f,"DB",tmp_path/"test.sqlite")
    from app import app
    f.setup()
    import telemetry
    telemetry.setup()
    client = TestClient(app)
    raw = (f.DATA/"demand.csv").read_bytes()
    assert client.get("/runs").status_code==401
    client.post("/login/A")
    for invalid in (b"",raw.replace(b"2026-01-01",b"2026-01-02",1)):
        assert client.post("/runs",content=invalid).status_code==422
    assert not client.get("/runs").json()["runs"]
    for mode in ("A1","A2"):
        url = "/runs?mode="+mode
        r = client.post(url,content=raw)
        assert r.status_code==202
        path = r.json()["status_url"]
        assert client.post(url,content=raw).json()["status_url"]==path
        assert client.get(path+"/results.csv").status_code==409
        f.drain(.005)
        info = client.get(path).json()
        assert info["status"]==("complete" if mode=="A1" else "partial")
        file = tmp_path/(mode+".csv")
        file.write_bytes(client.get(path+"/results.csv").content)
        subprocess.run([sys.executable,f.DATA.parent/"check_results.py",mode,file],check=True)
        events = list(f.csv.DictReader(io for io in client.get(path+"/events.csv").text.splitlines()))
        active = peak = 0
        for e in events:
            active += int(e["event"]=="start")-int(e["event"] in ("success","retry","quarantined"))
            peak = max(active,peak)
        print(mode,"peak",peak)
        assert active==0 and 0<peak<=8
        if mode=="A2":
            def log(s):
                return [e["event"] for e in events if e["series_id"]==s]
            for s in ("S0001","S0002","S0006"):
                assert log(s).count("success")==1 and "redelivery_ignored" in log(s)
            assert "simulated_crash_before_ack" in log("S0006")
            assert log("S0003")==log("S0004")==["start","retry","start","success"]
            assert log("S0005")==["start","retry"]*2+["start","quarantined"]
        if os.getenv("SAVE_LOCAL_RESULTS")=="1":
            out = f.ROOT/"local-results"
            out.mkdir(exist_ok=True)
            (out/file.name).write_bytes(file.read_bytes())
            (out/(mode+"-events.csv")).write_bytes(client.get(path+"/events.csv").content)
        client.post("/login/B")
        assert not client.get("/runs").json()["runs"]
        for suffix in ("","/results.csv","/events.csv"):
            assert client.get(path+suffix).status_code==404
        client.post("/login/A")
