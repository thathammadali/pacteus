"""Cache, bounded locks, rate limits & pub/sub coordination: Redis with safe fallback (TRD §3.5)."""
from __future__ import annotations

import fnmatch
import time
from typing import Any, Protocol
from uuid import uuid4

from app.config import settings


class CacheBackend(Protocol):
    mode: str

    def get(self, key: str) -> str | None: ...
    def set(self, key: str, value: str, ttl_seconds: int = 60) -> None: ...
    def delete(self, key: str) -> None: ...
    def invalidate_prefix(self, prefix: str) -> None: ...
    def acquire_lock(self, lock_key: str, ttl_seconds: int = 10) -> str | None: ...
    def release_lock(self, lock_key: str, token: str) -> bool: ...
    def publish_pubsub(self, channel: str, message: str) -> int: ...
    def ping(self) -> bool: ...


class InMemoryCacheBackend:
    mode: str = "memory"

    def __init__(self) -> None:
        self._store: dict[str, tuple[str, float | None]] = {}
        self._locks: dict[str, tuple[str, float]] = {}

    def get(self, key: str) -> str | None:
        item = self._store.get(key)
        if item is None:
            return None
        val, exp = item
        if exp is not None and time.monotonic() > exp:
            self._store.pop(key, None)
            return None
        return val

    def set(self, key: str, value: str, ttl_seconds: int = 60) -> None:
        exp = time.monotonic() + ttl_seconds if ttl_seconds > 0 else None
        self._store[key] = (value, exp)

    def delete(self, key: str) -> None:
        self._store.pop(key, None)

    def invalidate_prefix(self, prefix: str) -> None:
        pattern = f"{prefix}*"
        for k in list(self._store.keys()):
            if fnmatch.fnmatch(k, pattern):
                self._store.pop(k, None)

    def acquire_lock(self, lock_key: str, ttl_seconds: int = 10) -> str | None:
        now = time.monotonic()
        existing = self._locks.get(lock_key)
        if existing is not None and existing[1] > now:
            return None
        token = str(uuid4())
        self._locks[lock_key] = (token, now + max(1, ttl_seconds))
        return token

    def release_lock(self, lock_key: str, token: str) -> bool:
        existing = self._locks.get(lock_key)
        if existing is not None and existing[0] == token:
            self._locks.pop(lock_key, None)
            return True
        return False

    def publish_pubsub(self, channel: str, message: str) -> int:
        return 0

    def ping(self) -> bool:
        return True


class RedisCacheBackend:
    mode: str = "redis"

    _UNLOCK_LUA = """
    if redis.call("get", KEYS[1]) == ARGV[1] then
        return redis.call("del", KEYS[1])
    else
        return 0
    end
    """

    def __init__(self, redis_url: str) -> None:
        import redis

        self._client: Any = redis.Redis.from_url(redis_url, decode_responses=True, socket_connect_timeout=1.5)
        self._fallback = InMemoryCacheBackend()

    def get(self, key: str) -> str | None:
        try:
            return self._client.get(key)
        except Exception:
            return self._fallback.get(key)

    def set(self, key: str, value: str, ttl_seconds: int = 60) -> None:
        try:
            self._client.set(key, value, ex=ttl_seconds)
        except Exception:
            self._fallback.set(key, value, ttl_seconds)

    def delete(self, key: str) -> None:
        try:
            self._client.delete(key)
        except Exception:
            self._fallback.delete(key)

    def invalidate_prefix(self, prefix: str) -> None:
        try:
            keys = list(self._client.scan_iter(match=f"{prefix}*"))
            if keys:
                self._client.delete(*keys)
        except Exception:
            self._fallback.invalidate_prefix(prefix)

    def acquire_lock(self, lock_key: str, ttl_seconds: int = 10) -> str | None:
        token = str(uuid4())
        try:
            acquired = self._client.set(f"lock:{lock_key}", token, nx=True, ex=max(1, ttl_seconds))
            return token if acquired else None
        except Exception:
            return self._fallback.acquire_lock(lock_key, ttl_seconds)

    def release_lock(self, lock_key: str, token: str) -> bool:
        try:
            res = self._client.eval(self._UNLOCK_LUA, 1, f"lock:{lock_key}", token)
            return bool(res)
        except Exception:
            return self._fallback.release_lock(lock_key, token)

    def publish_pubsub(self, channel: str, message: str) -> int:
        try:
            return int(self._client.publish(channel, message))
        except Exception:
            return 0

    def ping(self) -> bool:
        try:
            return bool(self._client.ping())
        except Exception:
            return False


def create_cache_backend(redis_url: str | None = None) -> CacheBackend:
    url = redis_url if redis_url is not None else settings.redis_url
    if url:
        backend = RedisCacheBackend(url)
        if backend.ping():
            return backend
    return InMemoryCacheBackend()


cache_backend: CacheBackend = create_cache_backend()
