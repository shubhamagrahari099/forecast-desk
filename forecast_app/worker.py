"""The worker process: one replica, at most config.SLOTS tasks in flight.

Local mode drains the SQLite queue. AWS mode publishes the outbox to SQS and consumes from it.
"""
import fcntl
import logging
import time
from concurrent.futures import ThreadPoolExecutor

from . import aws, config, pipeline, storage


def drain(delay=None, continuous=False):
    delay = config.worker_delay() if delay is None else delay
    # One worker per database: a second process fails fast instead of exceeding the slot limit.
    with open(str(config.db_path()) + ".lock", "a") as lock, ThreadPoolExecutor(config.SLOTS) as pool:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        db = storage.connect()
        with db:   # tasks interrupted by a previous crash become pending again
            db.execute("update tasks set status='pending',attempts=attempts-1 where status='running'")
        if config.aws():
            return aws.worker(db, pool, pipeline.process, config.SLOTS, delay)
        while True:
            batch = db.execute("""select q.rowid,q.run,q.sid,r.mode from queue q
                join runs r on r.id=q.run order by q.rowid limit ?""", (config.SLOTS,)).fetchall()
            if not batch:
                if not continuous:
                    return
                time.sleep(.25)
            for job in [pool.submit(pipeline.process, item, delay) for item in batch]:
                job.result()


def main():
    config.bootstrap()
    logging.basicConfig(level=logging.INFO)
    storage.setup()
    logging.info("Worker starting: %s", config.summary())
    drain(continuous=True)
