"""Errors raised by the cache backend (Redis) when it is unreachable.

Callers that can work without the cache catch these and degrade instead of failing the request.
"""

from redis.exceptions import RedisError

CACHE_ERRORS: tuple[type[BaseException], ...] = (RedisError, OSError)
