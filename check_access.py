"""Explicit smoke checks. Never prints tokens, account IDs, bucket names or URLs."""
import argparse
import os
from botocore.exceptions import ClientError, BotoCoreError
from cloud import client


def check(label, action):
    try:
        action()
    except (ClientError,BotoCoreError,KeyError,ValueError) as exc:
        reason = exc.response["Error"]["Code"] if isinstance(exc,ClientError) else type(exc).__name__
        print(label,"BLOCKED",reason)
        return False
    print(label,"PASS")
    return True


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--bedrock",action="store_true",help="Run two metered inference requests")
    args=parser.parse_args()
    if not os.getenv("AWS_DEFAULT_REGION"):
        raise SystemExit("Set AWS_DEFAULT_REGION to the approved region")
    if not check("Identity",lambda:client("sts").get_caller_identity()):
        raise SystemExit(1)
    if args.bedrock:
        from assistant_api import embedding
        ok=check("Converse",lambda:client("bedrock-runtime").converse(
            modelId=os.environ["CHAT_MODEL"],messages=[{"role":"user","content":[{"text":"Reply OK"}]}],
            inferenceConfig={"maxTokens":12}))
        vectors=check("Embedding",lambda:embedding("Forecast policy"))
        raise SystemExit(0 if ok and vectors else 1)
