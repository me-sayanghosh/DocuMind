import time
import uuid
from typing import Dict, List, Optional

from redis.asyncio import Redis

from app.core.config import settings
from app.core.errors import QuotaExceededException, RateLimitException

# In-memory sliding window fallback
_rate_limits: Dict[str, List[float]] = {}
_daily_quotas: Dict[str, Dict[str, int]] = {}  # {user_id: {date_str: count}}
_REDIS_RETRY_SECONDS = 30.0


class QuotaService:
    def __init__(self) -> None:
        self._redis: Optional[Redis] = None
        self._redis_unavailable = False
        self._redis_failed_at = 0.0

    async def _check_rate_limit_redis(
        self,
        key: str,
        max_requests: int,
        window_seconds: int,
    ) -> Optional[int]:
        redis = self._get_redis()
        if redis is None:
            return None

        try:
            now = time.time()
            redis_key = f"docchat:rate:{key}"
            member = f"{now}:{uuid.uuid4()}"
            async with redis.pipeline(transaction=True) as pipe:
                await pipe.zremrangebyscore(redis_key, 0, now - window_seconds)
                await pipe.zcard(redis_key)
                await pipe.zrange(redis_key, 0, 0, withscores=True)
                count, oldest = (await pipe.execute())[1:]

                if count >= max_requests:
                    oldest_score = oldest[0][1] if oldest else now
                    return max(1, int(window_seconds - (now - oldest_score)) + 1)

                await redis.zadd(redis_key, {member: now})
                await redis.expire(redis_key, window_seconds)
                return 0
        except Exception:
            await self._mark_redis_unavailable()
            return None

    def _redis_enabled(self) -> bool:
        if settings.DATABASE_URL.startswith("sqlite") or not settings.REDIS_URL.strip():
            return False
        if self._redis_unavailable:
            # Retry Redis periodically instead of falling back to per-process memory forever
            if time.time() - self._redis_failed_at < _REDIS_RETRY_SECONDS:
                return False
            self._redis_unavailable = False
        return True

    def _get_redis(self) -> Optional[Redis]:
        if not self._redis_enabled():
            return None
        if self._redis is None:
            self._redis = Redis.from_url(
                settings.REDIS_URL,
                decode_responses=True,
                socket_connect_timeout=0.2,
                socket_timeout=0.2,
            )
        return self._redis

    async def _mark_redis_unavailable(self) -> None:
        self._redis_unavailable = True
        self._redis_failed_at = time.time()
        if self._redis is not None:
            try:
                await self._redis.close()
            except Exception:
                pass
            self._redis = None

    async def check_rate_limit(
        self,
        key: str,
        max_requests: int = 30,
        window_seconds: int = 60,
    ) -> None:
        retry_after = await self._check_rate_limit_redis(key, max_requests, window_seconds)
        if retry_after:
            raise RateLimitException(
                detail=f"Rate limit exceeded. Try again in {retry_after} seconds.",
                retry_after=retry_after,
            )
        if retry_after == 0:
            # Redis handled (and allowed) the request
            return

        now = time.time()
        timestamps = _rate_limits.setdefault(key, [])
        # Prune expired
        timestamps[:] = [t for t in timestamps if now - t < window_seconds]

        if len(timestamps) >= max_requests:
            retry_after = int(window_seconds - (now - timestamps[0])) + 1
            raise RateLimitException(
                detail=f"Rate limit exceeded. Try again in {retry_after} seconds.",
                retry_after=max(1, retry_after),
            )

        timestamps.append(now)

    async def check_chat_rate_limit(self, user_id: uuid.UUID) -> None:
        await self.check_rate_limit(
            key=f"chat:{user_id}",
            max_requests=settings.CHAT_RATE_LIMIT_PER_MINUTE,
            window_seconds=60,
        )

    async def check_auth_rate_limit(self, key: str, action: str) -> None:
        await self.check_rate_limit(
            key=f"auth:{action}:{key}",
            max_requests=5 if action == "login" else 20,
            window_seconds=15 * 60,
        )

    async def check_daily_quota(self, user_id: uuid.UUID) -> None:
        today = time.strftime("%Y-%m-%d", time.gmtime())
        limit = settings.DAILY_QUESTION_QUOTA
        exceeded = QuotaExceededException(
            detail=f"Daily question quota ({limit}) reached. Please try again tomorrow."
        )

        # Shared counter across API workers/replicas when Redis is available
        redis = self._get_redis()
        if redis is not None:
            try:
                key = f"docchat:quota:{user_id}:{today}"
                count = await redis.incr(key)
                if count == 1:
                    await redis.expire(key, 2 * 24 * 3600)
                if count > limit:
                    await redis.decr(key)
                    raise exceeded
                return
            except QuotaExceededException:
                raise
            except Exception:
                await self._mark_redis_unavailable()

        user_counts = _daily_quotas.setdefault(str(user_id), {})
        # Drop counters for previous days so memory does not grow forever
        for day in [d for d in user_counts if d != today]:
            del user_counts[day]
        current = user_counts.get(today, 0)

        if current >= limit:
            raise exceeded

        user_counts[today] = current + 1


quota_service = QuotaService()
