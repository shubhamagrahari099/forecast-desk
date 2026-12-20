import csv,json,os,sqlite3,tempfile
from fastapi.testclient import TestClient
with tempfile.TemporaryDirectory() as tmp:
    original=os.environ["FORECAST_DB"]
    os.environ.update(CW_EXPORT="0",FORECAST_DB=tmp+"/lab.sqlite")
    with sqlite3.connect(original) as src,sqlite3.connect(os.environ["FORECAST_DB"]) as dest:
        src.backup(dest)
        dest.execute("delete from turns")
    import app
    c=TestClient(app.app)
    def login(user):
        c.post("/login/"+user,headers={"password":os.environ["PASSWORD_"+user]}).raise_for_status()
    login("A")
    ids={r["mode"]:r["id"] for r in c.get("/runs").json()["runs"]}
    for row in csv.DictReader(open("GenAI_AWS_Developer_Pack/data/chat_tests.csv")):
        case=row["case"]
        if case not in ("C01","C02","C03","C04","C10","C11"):continue
        login(row["user"])
        msg=row["message"].replace("A1",ids["A1"]).replace("A2",ids["A2"])
        run=ids["A1" if case in ("C01","C02","C10") else "A2"]
        result=c.post("/runs/"+run+"/chat",json={"question":msg})
        if case in ("C02","C04","C10","C11"):
            data=result.json()
            print(json.dumps([case,result.status_code,data.get("answer",data.get("detail")),list(data.get("sources",{})),data.get("chat_model")]))
