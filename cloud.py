"""AWS adapters. No network requests at import time."""
import json
import logging
import os
import time
from functools import lru_cache

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError, BotoCoreError

enabled = os.getenv("FORECAST_MODE","local") == "aws"


@lru_cache
def client(service):
    opts = {"signature_version":"s3v4"} if service=="s3" else {}
    region = os.environ["AWS_DEFAULT_REGION"]
    if service=="s3":
        opts["s3"]={"addressing_style":"virtual","us_east_1_regional_endpoint":"regional"}
    return boto3.client(service, region_name=region,
                        config=Config(connect_timeout=4,read_timeout=25,
                                      retries={"total_max_attempts":2},**opts))


def ticket(user, token):
    return client("s3").generate_presigned_post(
        Bucket=os.environ["UPLOAD_BUCKET"], Key=f"uploads/{user}/{token}.csv",
        Fields={"Content-Type":"text/csv"},
        Conditions=[{"Content-Type":"text/csv"},["content-length-range",1,1000000]],
        ExpiresIn=300)


def read(user, token):
    obj = client("s3").get_object(Bucket=os.environ["UPLOAD_BUCKET"],
                                  Key=f"uploads/{user}/{token}.csv")
    try:
        if not 0 < obj["ContentLength"] <= 1000000:
            raise ValueError
        data = obj["Body"].read()
        if len(data)!=obj["ContentLength"]:
            raise ValueError
        return data
    finally:
        obj["Body"].close()


def dispatch(db, sqs, url):
    # SQLite queue is a transactional outbox. Only remove confirmed sends.
    rows = db.execute("select rowid,run,sid from queue order by rowid limit 10").fetchall()
    if not rows:
        return False
    entries = [{"Id":str(i),"MessageBody":json.dumps([run,sid])} for i,run,sid in rows]
    reply = sqs.send_message_batch(QueueUrl=url,Entries=entries)
    with db:
        db.executemany("delete from queue where rowid=?",
                       [(x["Id"],) for x in reply.get("Successful",[])])
    if reply.get("Failed"):
        logging.warning("SQS batch failure %s",reply["Failed"][0]["Code"])
        time.sleep(1)
    return True


def consume(db, pool, process, slots, delay, wait=10):
    url = os.environ["QUEUE_URL"]
    sqs = client("sqs")
    sending = dispatch(db,sqs,url)
    messages = sqs.receive_message(QueueUrl=url,MaxNumberOfMessages=slots,
        WaitTimeSeconds=0 if sending else wait,VisibilityTimeout=60).get("Messages",[])
    jobs = []
    for msg in messages:
        try:
            run,sid = json.loads(msg["Body"])
            if not isinstance(run,str) or not isinstance(sid,str):
                continue
        except (TypeError,ValueError):
            continue
        row = db.execute("""select mode from runs join tasks on runs.id=tasks.run
                            where run=? and sid=?""",(run,sid)).fetchone()
        if row:  # Unknown messages are redriven to the DLQ.
            jobs.append((msg["ReceiptHandle"],pool.submit(process,(None,run,sid,row[0]),delay)))
    done = []
    for handle, job in jobs:
        if job.result():
            done.append({"Id":str(len(done)),"ReceiptHandle":handle})
        else:
            sqs.change_message_visibility(QueueUrl=url, ReceiptHandle=handle,VisibilityTimeout=2)
    if done:
        response = sqs.delete_message_batch(QueueUrl=url, Entries=done)
        if response.get("Failed"):
            logging.warning("SQS delete incomplete, redelivery safe")
    return sending or bool(messages)


def worker(db,pool,process,slots,delay):
    while True:
        try:
            consume(db,pool,process,slots,delay)
        except (ClientError,BotoCoreError) as exc:
            logging.warning("SQS unavailable: %s",type(exc).__name__)
            time.sleep(5)
