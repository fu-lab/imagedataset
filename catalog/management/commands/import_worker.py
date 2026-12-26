import time
from django.core.management.base import BaseCommand
from django.utils import timezone
from catalog.models import ImportJob
from catalog.services import import_url_job


class Command(BaseCommand):
    help = "Process URL imports from the queue"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **options):
        # A service restart can interrupt a download. Existing images are skipped on retry.
        ImportJob.objects.filter(status="running").update(status="pending")
        while True:
            job = ImportJob.objects.filter(status="pending").first()
            if job:
                job.status = "running"
                job.save(update_fields=["status"])
                try:
                    import_url_job(job)
                    job.status = "done"
                except Exception as exc:
                    job.status = "failed"
                    job.error = str(exc)[:4000]
                job.finished_at = timezone.now()
                job.save(update_fields=["status", "error", "finished_at"])
            if options["once"]:
                return
            if not job:
                time.sleep(4)
