from django.db import migrations


def normalize_photo_style(apps, schema_editor):
    ImageRecord = apps.get_model("catalog", "ImageRecord")
    ImageRecord.objects.filter(style="фото").update(style="Фотография")


class Migration(migrations.Migration):
    dependencies = [("catalog", "0002_imagesegment")]

    operations = [migrations.RunPython(normalize_photo_style, migrations.RunPython.noop)]
