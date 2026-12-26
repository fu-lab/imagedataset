from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Create the moderator role for image and import management"

    def handle(self, *args, **options):
        group, _ = Group.objects.get_or_create(name="Модераторы")
        permissions = Permission.objects.filter(
            content_type__app_label="catalog",
            codename__in=[
                "add_imagerecord", "change_imagerecord", "view_imagerecord",
                "add_importjob", "view_importjob",
            ],
        )
        group.permissions.set(permissions)
        self.stdout.write(self.style.SUCCESS(f"Роль «Модераторы» готова: {permissions.count()} прав"))
