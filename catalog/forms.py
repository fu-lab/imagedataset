import json
from django import forms
from .models import ImageRecord


class ImageRecordForm(forms.ModelForm):
    exif_text = forms.CharField(label="EXIF метаданные (JSON)", required=False, widget=forms.Textarea(attrs={"rows": 4}))

    class Meta:
        model = ImageRecord
        fields = ["original_path", "category", "subcategory", "concept", "description", "style", "extra_info", "source"]
        widgets = {"description": forms.Textarea(attrs={"rows": 5}), "extra_info": forms.Textarea(attrs={"rows": 3}), "source": forms.Textarea(attrs={"rows": 2})}

    def clean_original_path(self):
        value = self.cleaned_data["original_path"].strip().replace("\\", "/")
        if not value or value.startswith("/") or ".." in value.split("/"):
            raise forms.ValidationError("Укажите относительный путь без ../")
        return value

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and self.instance.exif:
            self.fields["exif_text"].initial = json.dumps(self.instance.exif, ensure_ascii=False, indent=2)

    def clean_exif_text(self):
        value = self.cleaned_data["exif_text"].strip()
        if not value:
            return {}
        try:
            result = json.loads(value)
        except json.JSONDecodeError as exc:
            raise forms.ValidationError("Введите корректный JSON") from exc
        if not isinstance(result, dict):
            raise forms.ValidationError("EXIF должен быть объектом JSON")
        return result

    def save(self, commit=True):
        record = super().save(commit=False)
        record.exif = self.cleaned_data["exif_text"]
        if commit:
            record.save()
        return record
