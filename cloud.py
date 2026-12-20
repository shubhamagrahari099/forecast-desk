"""AWS adapters. No network requests at import time."""
import json
import logging
import os
import time
from concurrent.futures import wait as wait_for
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


VISIBILITY = 60
HEARTBEAT = int(os.getenv("VISIBILITY_HEARTBEAT","20"))


def heartbeat(sqs, url, jobs, every=None):
    """Keep in-flight messages invisible while their task is still running.

    A three-minute job would otherwise reappear after 60 seconds and be received
    again. Every `every` seconds the visibility of each unfinished message is reset
    to VISIBILITY, so a crashed worker still releases it within one period.
    Total SQS visibility is capped at 12 hours per receipt."""
    every = every or HEARTBEAT
    pending = {job: handle for handle, job in jobs}
    while pending:
        finished, _ = wait_for(list(pending), timeout=every)
        for job in finished:
            pending.pop(job)
        for job, handle in list(pending.items()):
            try:
                sqs.change_message_visibility(QueueUrl=url, ReceiptHandle=handle,
                                              VisibilityTimeout=VISIBILITY)
            except ClientError as exc:
                # Receipt expired: another delivery may follow. Durable status makes it safe.
                logging.warning("Visibility extension failed: %s",exc.response["Error"]["Code"])
                pending.pop(job)


def consume(db, pool, process, slots, delay, wait=10):
    url = os.environ["QUEUE_URL"]
    sqs = client("sqs")
    sending = dispatch(db,sqs,url)
    messages = sqs.receive_message(QueueUrl=url,MaxNumberOfMessages=slots,
        WaitTimeSeconds=0 if sending else wait,VisibilityTimeout=VISIBILITY).get("Messages",[])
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
    heartbeat(sqs,url,jobs)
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
