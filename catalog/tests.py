import base64
import io
import json
import tempfile
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image

from .ai import AITransientError, image_data_url
from .models import AIAnalysisJob, ImageRecord, ImageRecordHistory, ImageSegment
from .management.commands.qwen_worker import process_job
from .services import cloud_mail_items, save_image, validate_public_https_url


class SearchIndexingTests(TestCase):
    def setUp(self):
        self.record = ImageRecord.objects.create(
            original_path="03/293.png",
            concept="Марийское платье",
            description="Платье с оборкой и вышивкой на подоле.",
            source="Архив проекта",
            image="originals/example.png",
            thumbnail="thumbs/example.png",
        )

    def test_sitemap_and_robots_list_public_canonical_cards_and_images(self):
        empty = ImageRecord.objects.create(original_path="03/empty.png")
        ImageRecord.objects.bulk_create([
            ImageRecord(original_path=f"03/additional-{number:03}.png", description="Изображение")
            for number in range(24)
        ])
        robots = self.client.get("/robots.txt")
        self.assertEqual(robots.status_code, 200)
        self.assertContains(robots, "Sitemap: https://imagedataset.ru/sitemap.xml")
        self.assertContains(robots, "Clean-param: return_to /images/")

        sitemap = self.client.get("/sitemap.xml")
        self.assertEqual(sitemap.status_code, 200)
        self.assertContains(sitemap, "https://imagedataset.ru/")
        self.assertContains(sitemap, "https://imagedataset.ru/?page=2")
        self.assertContains(sitemap, f"https://imagedataset.ru/images/{self.record.pk}/")
        self.assertContains(sitemap, "https://imagedataset.ru/media/originals/example.png")
        self.assertNotContains(sitemap, f"https://imagedataset.ru/images/{empty.pk}/")
        self.assertNotContains(sitemap, "return_to=")

    def test_yandex_ownership_file_is_public(self):
        response = self.client.get("/yandex_83a0510fbae1f714.html")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Verification: 83a0510fbae1f714")

    def test_google_ownership_file_matches_download(self):
        response = self.client.get("/google3a1cb70bd95cafaf.html")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"google-site-verification: google3a1cb70bd95cafaf.html")

    def test_card_has_specific_metadata_and_clean_canonical_url(self):
        response = self.client.get(f"/images/{self.record.pk}/", {"return_to": "/?page=2"})
        self.assertContains(response, "Марийское платье — 03/293.png | Цифровая культура")
        self.assertContains(response, "Платье с оборкой и вышивкой на подоле.")
        self.assertNotContains(response, "подоле..")
        self.assertContains(response, f'<link rel="canonical" href="https://imagedataset.ru/images/{self.record.pk}/">')
        self.assertNotContains(response, '<meta name="robots" content="noindex,follow">')

    def test_catalog_pagination_is_indexable_but_filtered_results_are_not(self):
        ImageRecord.objects.bulk_create([
            ImageRecord(original_path=f"03/{number:03}.png", description="Изображение")
            for number in range(24)
        ])
        page_two = self.client.get("/?page=2")
        self.assertContains(page_two, '<link rel="canonical" href="https://imagedataset.ru/?page=2">')
        self.assertNotContains(page_two, '<meta name="robots" content="noindex,follow">')
        filtered = self.client.get("/?folder=03")
        self.assertContains(filtered, '<meta name="robots" content="noindex,follow">')

    def test_private_pages_have_noindex_header(self):
        self.assertEqual(self.client.get("/login/")["X-Robots-Tag"], "noindex, nofollow")
        self.assertEqual(self.client.get("/admin/login/")["X-Robots-Tag"], "noindex, nofollow")
        self.assertEqual(self.client.get("/missing-data/")["X-Robots-Tag"], "noindex, nofollow")


class CatalogWorkflowTests(TestCase):
    def setUp(self):
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        override = override_settings(MEDIA_ROOT=self.media.name)
        override.enable()
        self.addCleanup(override.disable)
        self.record = ImageRecord.objects.create(original_path="02/001.jpeg", description="Первое описание")

    def test_public_card_shows_all_metadata_labels_including_empty_values(self):
        response = self.client.get(f"/images/{self.record.pk}/")
        for label in (
            "Путь в датасете", "Категория", "Подкатегория", "Концепт",
            "Описание", "Стиль изображения", "Дополнительная информация",
            "Источник", "EXIF метаданные",
        ):
            self.assertContains(response, label)
        self.assertContains(response, "<dt>Категория</dt><dd>—</dd>", html=True)
        self.assertContains(response, "<dt>Концепт</dt><dd>—</dd>", html=True)
        self.assertNotContains(response, "Второстепенный субъект")

    def test_moderator_edit_preserves_hidden_legacy_subject(self):
        self.record.secondary_subject = "Старое значение"
        self.record.save(update_fields=["secondary_subject"])
        self.make_moderator()
        response = self.client.get(f"/images/{self.record.pk}/")
        self.assertNotContains(response, "Второстепенный субъект")
        self.client.post(f"/images/{self.record.pk}/edit/", {
            "original_path": self.record.original_path, "category": "Одежда",
            "subcategory": "", "concept": "", "description": "Первое описание",
            "style": "", "extra_info": "", "source": "", "exif_text": "",
        })
        self.record.refresh_from_db()
        self.assertEqual(self.record.category, "Одежда")
        self.assertEqual(self.record.secondary_subject, "Старое значение")

    def test_anonymous_cannot_upload(self):
        response = self.client.post("/upload/", {"path": "02/001.jpeg"})
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])
        for action in ("replace-image", "remove-image", "delete"):
            response = self.client.post(f"/images/{self.record.pk}/{action}/")
            self.assertEqual(response.status_code, 302)
            self.assertIn("/login/", response["Location"])

    def make_moderator(self):
        user = get_user_model().objects.create_user(username="editor", password="a strong temporary password")
        group = Group.objects.create(name="Модераторы")
        group.permissions.add(Permission.objects.get(codename="change_imagerecord"))
        user.groups.add(group)
        self.client.force_login(user)

    def test_missing_data_is_private_and_available_to_moderators(self):
        for url in ("/missing-data/", "/missing-data/category/"):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302)
            self.assertIn("/login/", response["Location"])

        viewer = get_user_model().objects.create_user(username="viewer", password="a strong temporary password")
        self.client.force_login(viewer)
        for url in ("/missing-data/", "/missing-data/category/"):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.assertNotContains(self.client.get("/"), 'href="/missing-data/"')

        self.client.logout()
        self.make_moderator()
        overview = self.client.get("/missing-data/")
        self.assertEqual(overview.status_code, 200)
        self.assertContains(self.client.get("/"), 'href="/missing-data/">Нет данных</a>')
        for field in ("category", "subcategory", "concept", "description", "style", "extra_info", "source"):
            self.assertContains(overview, f'href="/missing-data/{field}/"')

    def test_missing_data_lists_only_blank_values_and_returns_to_same_page(self):
        self.make_moderator()
        whitespace = ImageRecord.objects.create(original_path="02/002.jpeg", category="   ")
        complete = ImageRecord.objects.create(
            original_path="02/003.jpeg", category="Одежда", subcategory="Платье",
            concept="Костюм", description="Описание", style="Рисунок",
            extra_info="Дополнение", source="Источник",
        )
        for field in ("category", "subcategory", "concept", "description", "style", "extra_info", "source"):
            response = self.client.get(f"/missing-data/{field}/")
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, f'id="card-{complete.pk}"')
            self.assertContains(response, f'id="card-{whitespace.pk}"')
            self.assertEqual(response.context["page"].paginator.count, 1 if field == "description" else 2)

        detail = self.client.get(f"/images/{whitespace.pk}/", {"return_to": "/missing-data/category/?page=2"})
        self.assertContains(detail, 'href="/missing-data/category/?page=2">← К списку «Нет данных»</a>')
        rejected = self.client.get(f"/images/{whitespace.pk}/", {"return_to": "/moderators/"})
        self.assertContains(rejected, 'href="/">← К каталогу</a>')
        self.assertEqual(self.client.get("/missing-data/unknown/").status_code, 404)

    def image_bytes(self, size, color, format="JPEG"):
        buffer = io.BytesIO()
        Image.new("RGB", size, color).save(buffer, format)
        return buffer.getvalue()

    def test_catalog_shows_two_neighboring_page_numbers_and_keeps_filters(self):
        ImageRecord.objects.bulk_create([
            ImageRecord(original_path=f"02/more-{number:03}.jpg", description="Проверка", style="Рисунок")
            for number in range(300)
        ])
        filters = {"q": "Проверка", "folder": "02", "style": "Рисунок", "status": "missing"}

        response = self.client.get("/", {**filters, "page": 10})
        self.assertEqual(list(response.context["page_numbers"]), [8, 9, 10, 11, 12])
        self.assertContains(response, 'aria-current="page">10</span>')
        self.assertContains(response, "q=%D0%9F%D1%80%D0%BE%D0%B2%D0%B5%D1%80%D0%BA%D0%B0")
        self.assertContains(response, "folder=02")
        self.assertContains(response, "page=8")
        self.assertContains(response, "page=12")
        self.assertContains(response, "return_to=/%3Fq%3D")

        first = self.client.get("/", {**filters, "page": 1})
        last = self.client.get("/", {**filters, "page": 13})
        self.assertEqual(list(first.context["page_numbers"]), [1, 2, 3])
        self.assertEqual(list(last.context["page_numbers"]), [11, 12, 13])

    def test_folder_filter_uses_exact_top_level_folder_and_combines_with_search(self):
        other = ImageRecord.objects.create(original_path="020/001.jpeg", description="Первое описание")
        ImageRecord.objects.create(original_path="02/subfolder/002.jpeg", description="Другое описание")

        response = self.client.get("/", {"folder": "02", "q": "Первое"})
        self.assertEqual(list(response.context["page"].object_list), [self.record])
        self.assertContains(response, '<option value="02" selected>Папка 02</option>')
        self.assertNotContains(response, f'id="card-{other.pk}"')

    def test_search_all_metadata_words_and_category_filters(self):
        matching = ImageRecord.objects.create(
            original_path="03/009.png", category="Одежда", subcategory="Платье",
            description="Вышивка", extra_info="Йошкар-Ола",
        )
        ImageRecord.objects.create(original_path="03/010.png", category="Одежда", subcategory="Обувь")
        results = self.client.get("/", {"q": "вышивка Йошкар", "category": "Одежда", "subcategory": "Платье"})
        self.assertEqual(list(results.context["page"].object_list), [matching])
        self.assertContains(results, '<option value="Платье" selected>Платье</option>')
        self.assertEqual(self.client.get("/", {"q": "Йошкар неизвестно"}).context["page"].paginator.count, 0)

    def test_history_is_private_and_metadata_can_be_restored(self):
        url = f"/images/{self.record.pk}/history/"
        self.assertIn("/login/", self.client.get(url)["Location"])
        viewer = get_user_model().objects.create_user(username="viewer", password="a strong temporary password")
        self.client.force_login(viewer)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.logout()
        self.make_moderator()
        form = {"original_path": self.record.original_path, "category": "Одежда", "subcategory": "", "concept": "", "description": "Новое описание", "secondary_subject": "", "style": "", "extra_info": "", "source": "", "exif_text": ""}
        self.client.post(f"/images/{self.record.pk}/edit/", form)
        entry = ImageRecordHistory.objects.get(record_id=self.record.pk)
        self.assertEqual(entry.actor_name, "editor")
        self.assertEqual(entry.before["description"], "Первое описание")
        self.assertEqual(entry.after["description"], "Новое описание")
        self.assertContains(self.client.get(url), "Новое описание")
        self.client.post(f"/images/{self.record.pk}/history/{entry.pk}/restore/")
        self.record.refresh_from_db()
        self.assertEqual(self.record.description, "Первое описание")
        self.assertEqual(self.record.category, "")
        self.assertEqual(ImageRecordHistory.objects.filter(record_id=self.record.pk).count(), 2)
        self.client.post(f"/images/{self.record.pk}/edit/", form)
        self.client.post(f"/images/{self.record.pk}/edit/", form)
        self.assertEqual(ImageRecordHistory.objects.filter(record_id=self.record.pk).count(), 3)

    def test_image_changes_are_logged_and_deleted_card_history_survives(self):
        self.make_moderator()
        self.record.description = ""
        self.record.save(update_fields=["description"])
        first = SimpleUploadedFile("first.png", self.image_bytes((40, 30), "red", "PNG"), content_type="image/png")
        second = SimpleUploadedFile("second.png", self.image_bytes((50, 40), "blue", "PNG"), content_type="image/png")
        self.client.post(f"/images/{self.record.pk}/replace-image/", {"image": first})
        self.client.post(f"/images/{self.record.pk}/replace-image/", {"image": second})
        self.client.post(f"/images/{self.record.pk}/remove-image/")
        self.assertFalse(ImageRecord.objects.filter(pk=self.record.pk).exists())
        self.assertEqual(list(ImageRecordHistory.objects.filter(record_id=self.record.pk).values_list("action", flat=True)), ["card_deleted", "image_removed", "image_replaced", "image_uploaded"])

    def test_next_card_skips_deleted_ids_and_keeps_catalog_page(self):
        removed = ImageRecord.objects.create(original_path="02/002.jpeg")
        following = ImageRecord.objects.create(original_path="02/003.jpeg")
        removed.delete()

        response = self.client.get(f"/images/{self.record.pk}/", {"return_to": "/?page=22"})
        self.assertContains(response, f'href="/images/{following.pk}/?return_to=/%3Fpage%3D22">Следующая карточка →</a>')
        self.assertContains(response, 'href="/?page=22">← К каталогу</a>')
        self.assertNotContains(self.client.get(f"/images/{following.pk}/"), "Следующая карточка →")

    def test_photo_style_uses_one_filter_option(self):
        self.record.style = " фото "
        self.record.save(update_fields=["style"])
        self.record.refresh_from_db()
        self.assertEqual(self.record.style, "Фотография")

        response = self.client.get("/")
        self.assertContains(response, '<option value="Фотография"')
        self.assertNotContains(response, '<option value="фото"')

    def test_color_carousel_links_to_the_catalog_page_of_each_image(self):
        records = ImageRecord.objects.bulk_create([
            ImageRecord(
                original_path=f"01/{number:03}.jpeg", image=f"originals/{number}.jpg",
                thumbnail=f"thumbs/{number}.jpg", extra_info="Цветная",
            )
            for number in range(1, 31)
        ])
        ImageRecord.objects.create(
            original_path="01/031.jpeg", image="originals/31.jpg",
            thumbnail="thumbs/31.jpg", extra_info="Чёрно-белая",
        )
        ImageRecord.objects.create(original_path="01/032.jpeg", extra_info="Цветная")

        home = self.client.get("/")
        items = home.context["carousel_items"]
        self.assertEqual(len(items), 29)
        self.assertEqual(items[23]["target"], f"/?page=2#card-{records[24].pk}")
        self.assertTrue(all("01/001.jpeg" not in item["label"] for item in items))
        self.assertContains(home, 'class="color-carousel"')
        self.assertNotContains(home, 'id="carousel-toggle"')
        self.assertContains(self.client.get("/", {"page": 2}), f'id="card-{records[24].pk}"')
        self.assertFalse(self.client.get("/", {"page": 2}).context["carousel_items"])

    def test_moderator_can_replace_image_without_changing_metadata(self):
        self.make_moderator()
        save_image(self.record, self.image_bytes((40, 30), "#ad7651"))
        old_image = self.record.image.name
        old_thumbnail = self.record.thumbnail.name
        file = SimpleUploadedFile("new.png", self.image_bytes((60, 45), "#346caa", "PNG"), content_type="image/png")
        response = self.client.post(f"/images/{self.record.pk}/replace-image/", {"image": file})
        self.assertEqual(response.status_code, 302)
        self.record.refresh_from_db()
        self.assertEqual(self.record.description, "Первое описание")
        self.assertEqual((self.record.width, self.record.height), (60, 45))
        self.assertTrue(self.record.image.name.endswith(".png"))
        self.assertFalse(self.record.image.storage.exists(old_image))
        self.assertFalse(self.record.thumbnail.storage.exists(old_thumbnail))
        self.assertTrue(self.record.image.storage.exists(self.record.image.name))

    @patch("catalog.views.predict_mask", return_value=b"valid-mask-bytes")
    def test_moderator_can_preview_save_edit_and_delete_segment(self, predict):
        self.make_moderator()
        save_image(self.record, self.image_bytes((40, 30), "#ad7651"))
        points = [{"x": .4, "y": .5, "label": 1}]
        payload = {"points": points, "image_sha256": self.record.sha256}
        preview = self.client.post(f"/images/{self.record.pk}/segments/preview/", data=json.dumps(payload), content_type="application/json")
        self.assertEqual(preview.status_code, 200)
        self.assertTrue(preview.json()["mask"].startswith("data:image/png;base64,"))
        created = self.client.post(f"/images/{self.record.pk}/segments/", data=json.dumps({**payload, "description": "Узор на ткани"}), content_type="application/json")
        self.assertEqual(created.status_code, 201)
        segment = ImageSegment.objects.get(pk=created.json()["id"])
        self.assertEqual(segment.description, "Узор на ткани")
        self.assertTrue(segment.mask.storage.exists(segment.mask.name))
        self.assertContains(self.client.get(f"/images/{self.record.pk}/"), "Узор на ткани")
        self.client.post(f"/images/{self.record.pk}/segments/{segment.pk}/edit/", {"description": "Новый узор"})
        segment.refresh_from_db()
        self.assertEqual(segment.description, "Новый узор")
        mask_name = segment.mask.name
        self.client.post(f"/images/{self.record.pk}/segments/{segment.pk}/delete/")
        self.assertFalse(ImageSegment.objects.filter(pk=segment.pk).exists())
        self.assertFalse(segment.mask.storage.exists(mask_name))
        self.assertEqual(predict.call_count, 2)

    def test_segment_permissions_and_stale_image(self):
        save_image(self.record, self.image_bytes((40, 30), "#ad7651"))
        url = f"/images/{self.record.pk}/segments/"
        payload = json.dumps({"points": [{"x": .4, "y": .5, "label": 1}], "description": "Деталь", "image_sha256": "old"})
        self.assertIn("/login/", self.client.post(url, data=payload, content_type="application/json")["Location"])
        user = get_user_model().objects.create_user(username="viewer", password="a strong temporary password")
        self.client.force_login(user)
        self.assertEqual(self.client.post(url, data=payload, content_type="application/json").status_code, 403)
        self.client.logout()
        self.make_moderator()
        self.assertEqual(self.client.post(url, data=payload, content_type="application/json").status_code, 409)

    @patch("catalog.views.predict_mask", return_value=b"valid-mask-bytes")
    def test_replacing_image_removes_old_segments(self, predict):
        self.make_moderator()
        save_image(self.record, self.image_bytes((40, 30), "#ad7651"))
        payload = json.dumps({"points": [{"x": .4, "y": .5, "label": 1}], "description": "Старый сегмент", "image_sha256": self.record.sha256})
        response = self.client.post(f"/images/{self.record.pk}/segments/", data=payload, content_type="application/json")
        segment = ImageSegment.objects.get(pk=response.json()["id"])
        name = segment.mask.name
        save_image(self.record, self.image_bytes((50, 40), "#346caa"))
        self.assertFalse(ImageSegment.objects.filter(pk=segment.pk).exists())
        self.assertFalse(segment.mask.storage.exists(name))

    def test_moderator_can_remove_image_and_keep_card(self):
        self.make_moderator()
        save_image(self.record, self.image_bytes((40, 30), "#ad7651"))
        self.record.exif = {"Artist": "Test"}
        self.record.save(update_fields=["exif"])
        old_image = self.record.image.name
        old_thumbnail = self.record.thumbnail.name
        response = self.client.post(f"/images/{self.record.pk}/remove-image/")
        self.assertEqual(response.status_code, 302)
        self.record.refresh_from_db()
        self.assertEqual(self.record.description, "Первое описание")
        self.assertFalse(self.record.image)
        self.assertFalse(self.record.thumbnail)
        self.assertEqual((self.record.width, self.record.height, self.record.size_bytes), (0, 0, 0))
        self.assertEqual(self.record.sha256, "")
        self.assertEqual(self.record.exif, {})
        self.assertFalse(self.record.image.storage.exists(old_image))
        self.assertFalse(self.record.thumbnail.storage.exists(old_thumbnail))
        self.assertEqual(ImageRecord.objects.count(), 1)

    def test_removing_image_also_deletes_card_with_only_dataset_path(self):
        self.make_moderator()
        self.record.description = " \n "
        self.record.save(update_fields=["description"])
        save_image(self.record, self.image_bytes((40, 30), "#ad7651"))
        old_image = self.record.image.name
        old_thumbnail = self.record.thumbnail.name

        response = self.client.post(f"/images/{self.record.pk}/remove-image/")

        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertFalse(ImageRecord.objects.filter(pk=self.record.pk).exists())
        self.assertFalse(self.record.image.storage.exists(old_image))
        self.assertFalse(self.record.thumbnail.storage.exists(old_thumbnail))

    def test_deleting_empty_card_returns_to_its_catalog_page(self):
        self.make_moderator()
        self.record.description = ""
        self.record.save(update_fields=["description"])
        save_image(self.record, self.image_bytes((40, 30), "#ad7651"))
        return_to = "/?q=вышивка&style=Рисунок&status=ready&page=10"

        detail = self.client.get(f"/images/{self.record.pk}/", {"return_to": return_to})
        self.assertContains(detail, f'value="{return_to.replace("&", "&amp;")}"')
        response = self.client.post(f"/images/{self.record.pk}/remove-image/", {"return_to": return_to})

        self.assertRedirects(response, return_to, fetch_redirect_response=False)
        self.assertFalse(ImageRecord.objects.filter(pk=self.record.pk).exists())

    def test_repeated_image_delete_and_stale_card_link_return_to_catalog(self):
        self.make_moderator()
        self.record.description = ""
        self.record.save(update_fields=["description"])
        save_image(self.record, self.image_bytes((40, 30), "#ad7651"))
        return_to = "/?q=&folder=02&style=&status=&page=3"
        delete_url = f"/images/{self.record.pk}/remove-image/"
        detail_url = f"/images/{self.record.pk}/"

        self.assertRedirects(self.client.post(delete_url, {"return_to": return_to}), return_to, fetch_redirect_response=False)
        self.assertRedirects(self.client.post(delete_url, {"return_to": return_to}), return_to, fetch_redirect_response=False)
        self.assertRedirects(self.client.get(detail_url, {"return_to": return_to}), return_to, fetch_redirect_response=False)
        self.assertEqual(self.client.get(detail_url).status_code, 404)

    def test_deleting_empty_card_ignores_external_return_address(self):
        self.make_moderator()
        self.record.description = ""
        self.record.save(update_fields=["description"])
        save_image(self.record, self.image_bytes((40, 30), "#ad7651"))

        response = self.client.post(f"/images/{self.record.pk}/remove-image/", {"return_to": "https://example.com/"})

        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_other_descriptive_fields_keep_card_after_image_removal(self):
        self.make_moderator()
        self.record.description = ""
        self.record.category = "Народное искусство"
        self.record.save(update_fields=["description", "category"])
        save_image(self.record, self.image_bytes((40, 30), "#ad7651"))

        response = self.client.post(f"/images/{self.record.pk}/remove-image/")

        self.assertRedirects(response, f"/images/{self.record.pk}/", fetch_redirect_response=False)
        self.record.refresh_from_db()
        self.assertEqual(self.record.category, "Народное искусство")
        self.assertFalse(self.record.image)

    def test_delete_button_uses_confirmation_dialog(self):
        self.make_moderator()
        save_image(self.record, self.image_bytes((40, 30), "#ad7651"))

        response = self.client.get(f"/images/{self.record.pk}/")

        self.assertContains(response, "Вы действительно хотите удалить изображение?")
        self.assertContains(response, 'id="cancel-delete-image">Нет</button>')
        self.assertContains(response, 'type="submit">Удалить</button>')
        self.assertNotContains(response, "onsubmit=\"return confirm")

    def test_moderator_can_delete_card_without_image_and_return_to_catalog_page(self):
        self.make_moderator()
        self.record.style = "Фотография"
        self.record.extra_info = "Цветная"
        self.record.save(update_fields=["style", "extra_info"])
        return_to = "/?q=&style=&status=&page=21"
        detail = self.client.get(f"/images/{self.record.pk}/", {"return_to": return_to})
        self.assertContains(detail, 'id="open-delete-card-dialog">Удалить карточку</button>')
        self.assertContains(detail, "Вы действительно хотите удалить карточку?")
        self.assertContains(detail, f'value="{return_to.replace("&", "&amp;")}"')
        self.assertNotContains(detail, 'id="open-delete-image-dialog"')
        self.assertEqual(self.client.get(f"/images/{self.record.pk}/delete/").status_code, 405)
        self.assertTrue(ImageRecord.objects.filter(pk=self.record.pk).exists())

        response = self.client.post(f"/images/{self.record.pk}/delete/", {"return_to": return_to})

        self.assertRedirects(response, return_to, fetch_redirect_response=False)
        self.assertFalse(ImageRecord.objects.filter(pk=self.record.pk).exists())

    def test_delete_card_action_rejects_record_with_image(self):
        self.make_moderator()
        save_image(self.record, self.image_bytes((40, 30), "#ad7651"))
        response = self.client.post(f"/images/{self.record.pk}/delete/")
        self.assertRedirects(response, f"/images/{self.record.pk}/", fetch_redirect_response=False)
        self.record.refresh_from_db()
        self.assertTrue(self.record.image)

    def test_invalid_replacement_preserves_current_image(self):
        self.make_moderator()
        save_image(self.record, self.image_bytes((40, 30), "#ad7651"))
        old_image = self.record.image.name
        file = SimpleUploadedFile("bad.jpg", b"not an image", content_type="image/jpeg")
        response = self.client.post(f"/images/{self.record.pk}/replace-image/", {"image": file})
        self.assertEqual(response.status_code, 302)
        self.record.refresh_from_db()
        self.assertEqual(self.record.image.name, old_image)
        self.assertTrue(self.record.image.storage.exists(old_image))

    def test_upload_matches_card_and_editor_can_save_metadata(self):
        user = get_user_model().objects.create_user(username="editor", password="a strong temporary password")
        group = Group.objects.create(name="Модераторы")
        group.permissions.add(Permission.objects.get(codename="add_imagerecord"), Permission.objects.get(codename="change_imagerecord"))
        user.groups.add(group)
        self.client.force_login(user)
        buffer = io.BytesIO()
        Image.new("RGB", (40, 30), "#ad7651").save(buffer, "JPEG")
        file = SimpleUploadedFile("001.jpeg", buffer.getvalue(), content_type="image/jpeg")
        response = self.client.post("/upload/", {"file": file, "path": "02/001.jpeg"})
        self.assertEqual(response.status_code, 200)
        self.record.refresh_from_db()
        self.assertTrue(self.record.image)
        self.assertTrue(self.record.thumbnail)
        self.assertEqual((self.record.width, self.record.height), (40, 30))
        self.assertEqual(ImageRecord.objects.count(), 1)
        response = self.client.post(f"/images/{self.record.pk}/edit/", {
            "original_path": "02/001.jpeg", "category": "Искусство", "subcategory": "Вышивка",
            "concept": "Марийская вышивка", "description": "Обновлённое описание",
            "secondary_subject": "", "style": "Рисунок", "extra_info": "", "source": "Источник",
            "exif_text": '{"Artist": "Тест"}',
        })
        self.assertEqual(response.status_code, 302)
        self.record.refresh_from_db()
        self.assertEqual(self.record.description, "Обновлённое описание")
        self.assertEqual(self.record.exif, {"Artist": "Тест"})

    def test_regular_account_cannot_edit_or_import(self):
        user = get_user_model().objects.create_user(username="viewer", password="a strong temporary password")
        self.client.force_login(user)
        self.assertEqual(self.client.post("/upload/").status_code, 403)
        self.assertEqual(self.client.get("/imports/").status_code, 403)
        self.assertEqual(self.client.get("/moderators/").status_code, 403)
        self.assertEqual(self.client.post(f"/images/{self.record.pk}/replace-image/").status_code, 403)
        self.assertEqual(self.client.post(f"/images/{self.record.pk}/remove-image/").status_code, 403)
        self.assertEqual(self.client.post(f"/images/{self.record.pk}/delete/").status_code, 403)

    def test_admin_can_create_moderator_account(self):
        Group.objects.create(name="Модераторы")
        owner = get_user_model().objects.create_superuser(username="owner", password="a strong temporary password")
        self.client.force_login(owner)
        response = self.client.post("/moderators/", {
            "username": "second_editor", "password1": "A-long-random-password-128!",
            "password2": "A-long-random-password-128!",
        })
        self.assertEqual(response.status_code, 302)
        editor = get_user_model().objects.get(username="second_editor")
        self.assertTrue(editor.groups.filter(name="Модераторы").exists())

    def test_invalid_moderator_form_explains_why_account_was_not_created(self):
        Group.objects.create(name="Модераторы")
        owner = get_user_model().objects.create_superuser(username="owner", password="a strong temporary password")
        self.client.force_login(owner)
        response = self.client.post("/moderators/", {
            "username": "second_editor", "password1": "A-long-random-password-128!",
            "password2": "different-password",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Модератор не создан. Исправьте ошибки в форме")
        self.assertContains(response, "Введенные пароли не совпадают")
        self.assertContains(response, 'class="person-form" novalidate')
        self.assertFalse(get_user_model().objects.filter(username="second_editor").exists())

    def test_private_import_address_is_rejected(self):
        with self.assertRaises(ValueError):
            validate_public_https_url("https://127.0.0.1/example.jpg")

    @patch("catalog.services.requests.get")
    def test_cloud_import_skips_documents_and_keeps_images(self, get):
        get.return_value.json.return_value = {
            "status": 200,
            "body": {
                "kind": "folder",
                "name": "ИЗО",
                "list": [
                    {"kind": "file", "name": "Список.docx", "size": 100},
                    {"kind": "file", "name": "Картина.JPG", "size": 200},
                    {"kind": "file", "name": "Фото.tif", "size": 300},
                ],
            },
        }
        name, items = cloud_mail_items("https://cloud.mail.ru/public/a/b")
        self.assertEqual(name, "ИЗО")
        self.assertEqual([item["name"] for item in items], ["Картина.JPG", "Фото.tif"])

    @patch("catalog.services.requests.get")
    def test_cloud_import_preserves_nested_folder_paths(self, get):
        root = Mock()
        root.json.return_value = {
            "status": 200,
            "body": {"kind": "folder", "name": "Костюмы", "list": [
                {"kind": "folder", "name": "Рубахи", "weblink": "a/b/Рубахи"},
                {"kind": "file", "name": "Список.docx", "size": 100},
            ]},
        }
        child = Mock()
        child.json.return_value = {
            "status": 200,
            "body": {"kind": "folder", "name": "Рубахи", "list": [
                {"kind": "file", "name": "КП 1.jpg", "size": 200, "weblink": "a/b/Рубахи/КП 1.jpg"},
            ]},
        }
        get.side_effect = [root, child]
        name, items = cloud_mail_items("https://cloud.mail.ru/public/a/b")
        self.assertEqual(name, "Костюмы")
        self.assertEqual([item["relative_path"] for item in items], ["Рубахи/КП 1.jpg"])


class AIIntegrationTests(TestCase):
    def setUp(self):
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        override = override_settings(MEDIA_ROOT=self.media.name)
        override.enable()
        self.addCleanup(override.disable)
        self.record = ImageRecord.objects.create(original_path="01/023_a.png", source="Проверенный источник")
        buffer = io.BytesIO()
        Image.new("RGB", (80, 60), "#ad7651").save(buffer, "PNG")
        save_image(self.record, buffer.getvalue())
        group = Group.objects.create(name="Модераторы")
        group.permissions.add(Permission.objects.get(codename="change_imagerecord"))
        self.editor = get_user_model().objects.create_user(username="editor", password="a strong temporary password")
        self.editor.groups.add(group)
        self.client.force_login(self.editor)

    @override_settings(QWEN_API_BASE_URL="", QWEN_API_KEY="")
    def test_unconfigured_api_does_not_enqueue_or_expose_a_key(self):
        response = self.client.post(f"/images/{self.record.pk}/ai/analyze/")
        self.assertEqual(response.status_code, 302)
        self.assertFalse(AIAnalysisJob.objects.exists())
        self.assertContains(self.client.get(f"/images/{self.record.pk}/"), "API модели ещё не подключён")

    def test_transparent_png_is_sent_to_model_on_white_background(self):
        buffer = io.BytesIO()
        Image.new("RGBA", (40, 30), (255, 0, 0, 0)).save(buffer, "PNG")
        save_image(self.record, buffer.getvalue())
        encoded = image_data_url(self.record).split(",", 1)[1]
        with Image.open(io.BytesIO(base64.b64decode(encoded))) as image:
            self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))

    @override_settings(QWEN_API_BASE_URL="https://qwen.example/v1", QWEN_API_KEY="secret-test-key")
    @patch("catalog.ai.requests.post")
    def test_suggestion_requires_review_and_preserves_verified_source(self, post):
        response = self.client.post(f"/images/{self.record.pk}/ai/analyze/")
        self.assertEqual(response.status_code, 302)
        job = AIAnalysisJob.objects.get()
        self.assertEqual(job.status, "pending")
        response = Mock(status_code=200, content=b"{}")
        response.json.return_value = {"choices": [{"message": {"content": json.dumps({
            "category": "Человек", "subcategory": "", "concept": "Танцоры",
            "description": "Люди в национальных костюмах на сцене.",
            "secondary_subject": "", "style": "Фотография", "extra_info": "Цветная",
            "visible_text": "",
        })}}]}
        post.return_value = response
        process_job(job)
        job.refresh_from_db()
        self.record.refresh_from_db()
        self.assertEqual(job.status, "done")
        self.assertEqual(self.record.description, "")
        self.assertEqual(self.record.source, "Проверенный источник")
        self.assertContains(self.client.get(f"/images/{self.record.pk}/"), "Люди в национальных костюмах")
        call = post.call_args
        self.assertEqual(call.args[0], "https://qwen.example/v1/chat/completions")
        self.assertIn("data:image/jpeg;base64,", call.kwargs["json"]["messages"][0]["content"][1]["image_url"]["url"])
        self.assertNotIn("Проверенный источник", json.dumps(call.kwargs["json"], ensure_ascii=False))
        self.client.post(f"/images/{self.record.pk}/ai/{job.pk}/apply/", {"fields": ["description", "style"]})
        job.refresh_from_db()
        self.record.refresh_from_db()
        self.assertEqual(job.status, "applied")
        self.assertEqual(self.record.description, "Люди в национальных костюмах на сцене.")
        self.assertEqual(self.record.source, "Проверенный источник")
        self.assertTrue(ImageRecordHistory.objects.filter(record_id=self.record.pk, actor=self.editor, action="metadata_updated").exists())

    @override_settings(QWEN_API_BASE_URL="https://qwen.example/v1", QWEN_API_KEY="secret-test-key")
    @patch("catalog.ai.requests.post")
    def test_replaced_image_cannot_receive_old_suggestions(self, post):
        self.client.post(f"/images/{self.record.pk}/ai/analyze/")
        job = AIAnalysisJob.objects.get()
        buffer = io.BytesIO()
        Image.new("RGB", (80, 60), "#346caa").save(buffer, "PNG")
        save_image(self.record, buffer.getvalue())
        process_job(job)
        job.refresh_from_db()
        self.assertEqual(job.status, "stale")
        post.assert_not_called()

    @override_settings(QWEN_API_BASE_URL="https://qwen.example/v1", QWEN_API_KEY="secret-test-key")
    def test_unprivileged_user_cannot_queue_or_accept_suggestions(self):
        viewer = get_user_model().objects.create_user(username="viewer", password="a strong temporary password")
        self.client.force_login(viewer)
        self.assertEqual(self.client.post(f"/images/{self.record.pk}/ai/analyze/").status_code, 403)
        self.assertFalse(AIAnalysisJob.objects.exists())

    def test_review_refuses_to_overwrite_fields_edited_after_analysis(self):
        job = AIAnalysisJob.objects.create(
            image_record=self.record, requested_by=self.editor,
            image_sha256=self.record.sha256, model_name="Qwen/Qwen3-VL-8B-Instruct",
            status="done", original_values={"description": ""},
            suggestions={"description": "Предложение модели"},
        )
        self.record.description = "Проверено человеком"
        self.record.save(update_fields=["description"])
        self.client.post(f"/images/{self.record.pk}/ai/{job.pk}/apply/", {"fields": ["description"]})
        self.record.refresh_from_db()
        job.refresh_from_db()
        self.assertEqual(self.record.description, "Проверено человеком")
        self.assertEqual(job.status, "done")

    @patch("catalog.management.commands.qwen_worker.analyze_image", side_effect=AITransientError("Временно недоступен"))
    def test_temporary_api_failure_is_retried_at_most_three_times(self, analyze):
        job = AIAnalysisJob.objects.create(
            image_record=self.record, requested_by=self.editor,
            image_sha256=self.record.sha256, model_name="Qwen/Qwen3-VL-8B-Instruct",
        )
        for attempt in range(1, 4):
            process_job(job)
            job.refresh_from_db()
            self.assertEqual(job.attempts, attempt)
            self.assertEqual(job.status, "pending" if attempt < 3 else "failed")
        self.assertEqual(analyze.call_count, 3)
