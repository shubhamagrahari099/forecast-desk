"""Forecast desk: forecast runs, a read-only chat assistant and human review.

    config      every setting; local vs aws mode        storage    SQLite schema and connections
    pipeline    validate, enqueue, process a task        worker     the worker loop (SQLite or SQS)
    aws         S3 presign, SQS outbox/consumer          telemetry  request traces, CloudWatch export
    auth        sessions and ownership                   runs       run API routes
    threads     chat threads, memory, preference         review     versioned human review
    chat/       prompts, guards, providers, retrieval, guided replies, assistant
"""
