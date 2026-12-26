"""Process Qwen analysis jobs outside web requests."""

import logging
import time
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import F, Q
from django.utils import timezone

from catalog.ai import AIServiceError, AITransientError, analyze_image, api_configured
from catalog.models import AIAnalysisJob, ImageRecord


logger = logging.getLogger(__name__)


def process_job(job):
    if not AIAnalysisJob.objects.filter(pk=job.pk, status="pending").update(
        status="running", attempts=F("attempts") + 1, error="",
    ):
        return
    job.refresh_from_db()
    record = job.image_record
    if not record.image or record.sha256 != job.image_sha256:
        job.status = "stale"
        job.finished_at = timezone.now()
        job.save(update_fields=["status", "finished_at"])
        return
    try:
        suggestions = analyze_image(record)
        if not ImageRecord.objects.filter(pk=record.pk).exists() or not AIAnalysisJob.objects.filter(pk=job.pk).exists():
            return
        record.refresh_from_db()
        if not record.image or record.sha256 != job.image_sha256:
            job.status = "stale"
        else:
            job.status = "done"
            job.suggestions = suggestions
        job.finished_at = timezone.now()
        job.save(update_fields=["status", "suggestions", "finished_at"])
    except AITransientError as exc:
        if job.attempts < 3:
            job.status = "pending"
            job.next_attempt_at = timezone.now() + timedelta(seconds=15 * job.attempts)
        else:
            job.status = "failed"
            job.finished_at = timezone.now()
        job.error = str(exc)[:300]
        job.save(update_fields=["status", "next_attempt_at", "finished_at", "error"])
    except AIServiceError as exc:
        job.status = "failed"
        job.error = str(exc)[:300]
        job.finished_at = timezone.now()
        job.save(update_fields=["status", "error", "finished_at"])
    except Exception:
        logger.exception("Unexpected error processing AI job %s", job.pk)
        job.status = "failed"
        job.error = "Внутренняя ошибка обработки"
        job.finished_at = timezone.now()
        job.save(update_fields=["status", "error", "finished_at"])


class Command(BaseCommand):
    help = "Process Qwen image-analysis jobs"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **options):
        if not api_configured():
            raise CommandError("Настройте HTTPS QWEN_API_BASE_URL и QWEN_API_KEY")
        AIAnalysisJob.objects.filter(status="running").update(status="pending")
        while True:
            job = AIAnalysisJob.objects.filter(status="pending").filter(
                Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=timezone.now())
            ).order_by("created_at", "pk").first()
            if job:
                process_job(job)
            if options["once"]:
                return
            if not job:
                time.sleep(5)
