import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from django.conf import settings

from debates.api_contract import ContractError
from .checks import UPLOAD_TTL


def client():
    if not settings.DEBATE_IMAGE_BUCKET:
        raise ContractError(503, "IMAGE_STORAGE_UNAVAILABLE", "Image storage is not configured.")
    return boto3.client("s3", region_name=settings.DEBATE_IMAGE_REGION, config=Config(signature_version="s3v4"))


def upload_url(image):
    return client().generate_presigned_url(
        "put_object", Params={"Bucket": settings.DEBATE_IMAGE_BUCKET, "Key": "uploads/" + image.storage_key,
                              "ContentType": image.content_type, "ContentLength": image.file_size_bytes},
        ExpiresIn=int(UPLOAD_TTL.total_seconds()),
    )


def upload_exists(image):
    try:
        client().head_object(Bucket=settings.DEBATE_IMAGE_BUCKET, Key="uploads/" + image.storage_key)
    except ClientError as exc:
        if exc.response["Error"]["Code"] in {"404", "NoSuchKey", "NotFound"}:
            return False
        raise
    return True


def read_url(image):
    return client().generate_presigned_url(
        "get_object", Params={"Bucket": settings.DEBATE_IMAGE_BUCKET, "Key": image.storage_key}, ExpiresIn=900,
    )


def delete_objects(key):
    s3 = client()
    for object_key in (key, "uploads/" + key):
        s3.delete_object(Bucket=settings.DEBATE_IMAGE_BUCKET, Key=object_key)
