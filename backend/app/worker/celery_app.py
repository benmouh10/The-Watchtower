"""
GlobeLens AI — Celery application.

The worker and beat processes import `celery_app` from here. Broker and result
backend default to the project's Redis (see settings.celery_broker), so enabling
background jobs requires no additional configuration.

Beat drives these cadences:
  - event enrichment → every LLM_ENRICH_INTERVAL_MINUTES, which is what turns
    DRAFT clustering placeholders into scored, summarised, publishable events
  - event artwork → every ILLUSTRATION_INTERVAL_MINUTES, so an event that has
    just been enriched gets an image without anyone triggering it by hand
  - daily  brief   → every day at NEWSLETTER_DAILY_HOUR_UTC
  - weekly deep dive → NEWSLETTER_WEEKLY_DAY at NEWSLETTER_WEEKLY_HOUR_UTC
  - push briefing  → every day at PUSH_DAILY_BRIEFING_HOUR_UTC
"""
import logging

from celery import Celery
from celery.signals import worker_ready
from celery.schedules import crontab

from app.core.config import settings

logger = logging.getLogger(__name__)

celery_app = Celery(
    "globelens",
    broker=settings.celery_broker,
    backend=settings.celery_backend,
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    broker_connection_retry_on_startup=True,
)

# Threat Lens telemetry goes to its own queue so high-frequency request scoring
# can never starve enrichment/newsletter work on the default "celery" queue —
# and the main worker must not consume it, which the threat container's
# `-Q threat` flag makes explicit on the other end.
celery_app.conf.task_routes = {
    settings.THREAT_LENS_TASK: {"queue": settings.THREAT_LENS_QUEUE},
    "threat.analyze": {"queue": settings.THREAT_LENS_QUEUE},
    "app.tasks.threat.analyze": {"queue": settings.THREAT_LENS_QUEUE},
}

celery_app.conf.beat_schedule = {
    "enrich-pending-events": {
        "task": "app.worker.tasks.enrich_pending_events_task",
        "schedule": float(settings.LLM_ENRICH_INTERVAL_MINUTES * 60),
    },
    # Artwork for events enriched since the last pass. The task drains what it
    # finds and stops itself when a batch generates nothing, so this is a
    # re-check rather than a workload — and the Redis lock means a run still in
    # progress is skipped instead of doubling up.
    "illustrate-new-events": {
        "task": "app.worker.tasks.generate_illustrations_task",
        "schedule": float(settings.ILLUSTRATION_INTERVAL_MINUTES * 60),
    },
    "newsletter-daily-brief": {
        "task": "app.worker.tasks.send_digest_task",
        "schedule": crontab(hour=settings.NEWSLETTER_DAILY_HOUR_UTC, minute=0),
        "args": ("daily",),
    },
    "newsletter-weekly-deep-dive": {
        "task": "app.worker.tasks.send_digest_task",
        "schedule": crontab(
            day_of_week=settings.NEWSLETTER_WEEKLY_DAY,
            hour=settings.NEWSLETTER_WEEKLY_HOUR_UTC,
            minute=0,
        ),
        "args": ("weekly",),
    },
    "push-daily-briefing": {
        "task": "app.worker.tasks.send_push_briefings_task",
        "schedule": crontab(hour=settings.PUSH_DAILY_BRIEFING_HOUR_UTC, minute=0),
    },
}

# Ensures app.worker.tasks + app.worker.threat_tasks are imported when the
# worker starts. autodiscover's default related_name is "tasks", so the Threat
# Lens module must be imported explicitly or its task never registers and every
# telemetry message dies with a KeyError at the consumer.
celery_app.autodiscover_tasks(["app.worker"])
import app.worker.threat_tasks  # noqa: E402  (registers analyze_telemetry_task and threat.analyze)


@worker_ready.connect
def _warm_threat_lens_detector(sender=None, **kwargs):
    """Deserialize the Threat Lens model once, when the worker boots.

    Without this hook the first telemetry message pays the joblib load latency
    and the documented "loaded once at startup" contract only holds by accident
    (i.e. after the first event). The self-healing retry in ``_get_detector``
    still covers a missing or late-mounted artifact, so warming here never
    turns a boot into a crash: the worker stays fail-open either way.
    """
    try:
        # Imported lazily: threat_tasks imports celery_app at module level, so a
        # top-level import here would be circular. By signal time it is loaded.
        from app.worker.threat_tasks import _get_detector

        detector = _get_detector()
        logger.info(
            "Threat Lens detector warmed at startup (loaded=%s)",
            detector.is_loaded,
        )
    except Exception:
        logger.exception("Threat Lens startup warm failed; lazy retry will cover it")
