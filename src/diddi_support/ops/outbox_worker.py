from __future__ import annotations

import asyncio

from prometheus_client import start_http_server
from redis.asyncio import Redis

from diddi_support.core.config import settings
from diddi_support.core.database import session_factory
from diddi_support.core.observability.async_context import execution_context
from diddi_support.core.observability.logging import configure_logging, shutdown_logging
from diddi_support.core.observability.tracing import configure_tracing, shutdown_tracing
from diddi_support.infrastructure.outbox import OutboxDispatcher, RedisStreamPublisher

configure_logging()
configure_tracing()


async def main() -> None:
    if session_factory is None or not settings.redis_url:
        raise RuntimeError("DATABASE_URL and REDIS_URL are required for the outbox worker")
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    dispatcher = OutboxDispatcher(
        session_factory,
        RedisStreamPublisher(
            redis,
            stream_name=settings.outbox_stream_name,
            maxlen=settings.outbox_stream_maxlen,
        ),
    )
    start_http_server(settings.outbox_metrics_port, registry=dispatcher.metrics.registry)
    try:
        while True:
            with execution_context():
                processed = await dispatcher.run_once()
            if processed == 0:
                await asyncio.sleep(settings.outbox_poll_interval_seconds)
    finally:
        await redis.aclose()
        shutdown_tracing()
        shutdown_logging()


if __name__ == "__main__":
    asyncio.run(main())
