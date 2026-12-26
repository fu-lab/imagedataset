from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("catalog", "0001_initial")]

    operations = [
        migrations.CreateModel(
            name="ImageSegment",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("description", models.TextField(verbose_name="Описание сегмента")),
                ("mask", models.ImageField(upload_to="segments/", verbose_name="Маска сегмента")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("image_record", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="segments", to="catalog.imagerecord")),
            ],
            options={"ordering": ["id"]},
        ),
    ]
