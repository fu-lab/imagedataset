from pathlib import Path
from django.core.management.base import BaseCommand
from openpyxl import load_workbook
from catalog.models import ImageRecord


class Command(BaseCommand):
    help = "Import metadata from 02.xlsx without replacing edits"

    def add_arguments(self, parser):
        parser.add_argument("workbook", type=Path)

    def handle(self, *args, **options):
        sheet = load_workbook(options["workbook"], read_only=True, data_only=True).active
        created = 0
        for row in sheet.iter_rows(min_row=3, values_only=True):
            if not row[0]:
                continue
            _, was_created = ImageRecord.objects.get_or_create(original_path=str(row[0]), defaults={
                "category": row[1] or "", "subcategory": row[2] or "", "concept": row[3] or "",
                "description": row[4] or "", "secondary_subject": row[5] or "", "style": row[6] or "",
                "extra_info": row[8] or "", "source": row[9] or "",
            })
            created += was_created
        self.stdout.write(self.style.SUCCESS(f"Создано карточек: {created}"))
