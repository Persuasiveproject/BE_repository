from contextlib import closing
from io import BytesIO

from celery import shared_task
from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from PIL import Image

from debates.api.assets import storage
from debates.api.assets.checks import MAX_IMAGE_BYTES
from debates.models import DebateImage


def validate_image(data, image):
    if not data or len(data) != image.file_size_bytes or len(data) > MAX_IMAGE_BYTES:
        return "Image size does not match the reservation."
    try:
        with Image.open(BytesIO(data)) as decoded:
            if Image.MIME.get(decoded.format) != image.content_type:
                return "Image type does not match the reservation."
            if decoded.width * decoded.height > 25000000 or getattr(decoded, "n_frames", 1) != 1:
                return "Image dimensions or frame count are unsupported."
            decoded.verify()
        with Image.open(BytesIO(data)) as decoded:
            decoded.load()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return "Invalid image."
    return None


@shared_task(name="debates.tasks.check_debate_image", autoretry_for=(BotoCoreError, ClientError), retry_backoff=True)
@transaction.atomic
def check_debate_image(image_id):
    image = DebateImage.objects.select_for_update().filter(pk=image_id, status=DebateImage.Status.CHECKING).first()
    if image is None:
        return
    s3 = storage.client()
    bucket = settings.DEBATE_IMAGE_BUCKET
    source = "uploads/" + image.storage_key
    try:
        result = s3.get_object(Bucket=bucket, Key=source)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in {"404", "NoSuchKey", "NotFound"}:
            raise
        reason = "Uploaded image no longer exists."
    else:
        with closing(result["Body"]) as body:
            data = body.read(MAX_IMAGE_BYTES + 1)
        reason = validate_image(data, image)
    if reason:
        image.status = DebateImage.Status.REJECTED
        image.rejection_reason = reason
    else:
        s3.put_object(Bucket=bucket, Key=image.storage_key, Body=data, ContentType=image.content_type)
        image.image_url = f"https://s3.{settings.DEBATE_IMAGE_REGION}.amazonaws.com/{bucket}/{image.storage_key}"
        image.status = DebateImage.Status.READY
    image.checked_at = timezone.now()
    image.save(update_fields=["status", "checked_at", "rejection_reason", "image_url"])
    transaction.on_commit(lambda: s3.delete_object(Bucket=bucket, Key=source), robust=True)
    return image.status
