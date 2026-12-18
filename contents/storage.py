import uuid
from io import BytesIO
from pathlib import Path

from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage, Storage
from django.urls import reverse
from django.utils.deconstruct import deconstructible
from PIL import Image, ImageOps


@deconstructible
class ArticleImageStorage(Storage):
    """Small, durable WebP assets in the existing database; old files remain readable."""
    def _model(self):
        from .models import ArticleImageBlob
        return ArticleImageBlob

    def _open(self, name, mode="rb"):
        blob = self._model().objects.filter(name=name).first()
        if blob is not None:
            return ContentFile(bytes(blob.data), name=name)
        return FileSystemStorage().open(name, mode)

    def _save(self, name, content):
        raw = content.read(20 * 1024 * 1024 + 1)
        if len(raw) > 20 * 1024 * 1024:
            raise ValueError("대표 이미지는 20MB 이하만 저장할 수 있습니다.")
        with Image.open(BytesIO(raw)) as source:
            if source.format == "WEBP" and max(source.size) <= 1280 and len(raw) <= 1024 * 1024:
                source.load()
                encoded = raw
            else:
                image = ImageOps.exif_transpose(source).convert("RGB")
                image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
                output = BytesIO()
                image.save(output, format="WEBP", quality=82, method=3)
                encoded = output.getvalue()
        name = f"article_images/{uuid.uuid4().hex}.webp"
        self._model().objects.create(name=name, data=encoded)
        return name

    def persistent_exists(self, name):
        return self._model().objects.filter(name=name).exists()

    def exists(self, name):
        return self.persistent_exists(name) or FileSystemStorage().exists(name)

    def size(self, name):
        with self.open(name) as f:
            return f.size

    def delete(self, name):
        self._model().objects.filter(name=name).delete()
        FileSystemStorage().delete(name)

    def url(self, name):
        return reverse("contents:article_image", kwargs={"name": name})

    def path(self, name):
        # Existing video renderers require a filesystem path. Materialize an
        # immutable DB asset into a disposable local cache only when needed.
        local = FileSystemStorage()
        if not local.exists(name):
            with self.open(name) as source:
                path = Path(local.path(name))
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
                try:
                    tmp.write_bytes(source.read())
                    tmp.replace(path)
                finally:
                    tmp.unlink(missing_ok=True)
        return local.path(name)
