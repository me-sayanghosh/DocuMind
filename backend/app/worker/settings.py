from arq.connections import RedisSettings

from app.core.config import settings
from app.worker.tasks import ingest_document, run_eval_job


class WorkerSettings:
    functions = [ingest_document, run_eval_job]
    # The queue worker needs Redis; the API runs without it when REDIS_URL is empty,
    # so this must not fail at import time.
    redis_settings = RedisSettings.from_dsn(settings.REDIS_URL or "redis://localhost:6379/0")
    max_tries = 3
    job_timeout = 300
