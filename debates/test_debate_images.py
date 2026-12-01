from datetime import timedelta
from io import BytesIO
from unittest.mock import patch

from botocore.exceptions import ClientError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from accounts.models import User, UserIdentityVerification
from .api.assets.checks import MAX_IMAGE_BYTES
from .api.participation.serializers import image_data
from .models import Category, Debate, DebateImage
from .tasks.images import check_debate_image


@override_settings(DEBATE_IMAGE_BUCKET="test-bucket")
class DebateImageTests(TestCase):
    def setUp(self):
        connection = patch("debates.api.assets.storage.client")
        self.s3 = connection.start().return_value
        self.addCleanup(connection.stop)
        self.s3.generate_presigned_url.return_value = "https://example.test/signed"
        output = BytesIO()
        Image.new("RGB", (2, 2)).save(output, "PNG")
        self.png = output.getvalue()
        self.creator = User.objects.create_user("creator@example.com", "Creator", coin_balance=5)
        self.other = User.objects.create_user("other@example.com", "Other")
        self.debate = Debate.objects.create(
            creator=self.creator, category=Category.objects.create(name="Society"),
            type=Debate.Type.QUICK, title="Draft", content="Topic", duration_minutes=10,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.creator)
        self.assets_url = reverse("debate-assets", args=[self.debate.pk])

    def body(self, **fields):
        return {"fileName": "photo.png", "contentType": "image/png", "fileSizeBytes": len(self.png), **fields}

    def reserve(self, **fields):
        return self.client.post(self.assets_url, self.body(**fields), format="json")


    def verify(self, user):
        now = timezone.now()
        UserIdentityVerification.objects.create(
            user=user, provider="test", request_id=str(user.pk), status="VERIFIED",
            identity_key_hash=f"{user.pk:064x}", verified_at=now, expires_at=now + timedelta(minutes=5),
        )

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status, response.content)
        self.assertEqual(response.json()["error"]["code"], code)

    def test_invalid_body(self):
        self.verify(self.creator)
        self.assert_error(self.reserve(fileSizeBytes=MAX_IMAGE_BYTES + 1), 400, "FILE_TOO_LARGE")
        for fields in (
            {"contentType": "image/gif"}, {"fileSizeBytes": 0}, {"fileSizeBytes": "10"},
            {"fileSizeBytes": True}, {"fileName": ""}, {"contentType": "x" * 101},
        ):
            with self.subTest(fields):
                self.assert_error(self.reserve(**fields), 400, "VALIDATION_ERROR")
        self.assertFalse(DebateImage.objects.exists())

    def test_access_rules(self):
        self.verify(self.creator)
        self.assertEqual(APIClient().post(self.assets_url, self.body(), format="json").status_code, 401)
        self.verify(self.other)
        self.client.force_authenticate(self.other)
        self.assert_error(self.reserve(), 403, "NOT_DEBATE_CREATOR")
        self.client.force_authenticate(self.creator)
        Debate.objects.filter(pk=self.debate.pk).update(status=Debate.Status.OPEN)
        self.assert_error(self.reserve(), 409, "NOT_DRAFT")
        Debate.objects.filter(pk=self.debate.pk).update(status=Debate.Status.CANCELED)
        self.assert_error(self.reserve(), 404, "DEBATE_NOT_FOUND")

    def test_limit_counts_active_images_and_reclaims_expired_reservations(self):
        self.verify(self.creator)
        for _ in range(3):
            self.assertEqual(self.reserve().status_code, 201)
        self.assert_error(self.reserve(), 409, "ASSET_LIMIT_EXCEEDED")

        first, second, third = DebateImage.objects.order_by("id")
        DebateImage.objects.filter(pk=first.pk).update(status=DebateImage.Status.REJECTED)
        self.assertEqual(self.reserve().status_code, 201)
        self.assert_error(self.reserve(), 409, "ASSET_LIMIT_EXCEEDED")

        DebateImage.objects.filter(pk=second.pk).update(created_at=timezone.now() - timedelta(minutes=16))
        self.assertEqual(self.reserve().status_code, 201)
        self.assertFalse(DebateImage.objects.filter(pk=second.pk).exists())
        self.assertEqual(list(DebateImage.objects.order_by("id").values_list("sort_order", flat=True)), [0, 2, 3, 4])

    def test_reject_remove_replace_and_publish(self):
        self.verify(self.creator)
        for content, expected in [(self.png[:12], "REJECTED"), (self.png, "READY")]:
            reserved = self.reserve(fileSizeBytes=len(content))
            self.assertEqual(reserved.status_code, 201, reserved.content)
            image = DebateImage.objects.get(pk=reserved.json()["data"]["assetId"])
            self.s3.generate_presigned_url.assert_called_with("put_object", Params={
                "Bucket": "test-bucket", "Key": "uploads/" + image.storage_key,
                "ContentType": "image/png", "ContentLength": len(content),
            }, ExpiresIn=900)
            url = reverse("asset-complete", args=[image.pk])
            self.s3.get_object.return_value = {"Body": BytesIO(content)}
            with patch.object(check_debate_image, "delay", side_effect=check_debate_image.run):
                with self.captureOnCommitCallbacks(execute=True):
                    response = self.client.post(url)
            self.assertEqual(response.status_code, 202, response.content)
            image.refresh_from_db()
            self.assertEqual(image.status, expected)
            if expected == "REJECTED":
                self.assertEqual(self.client.delete(reverse("asset-delete", args=[image.pk])).status_code, 204)
            else:
                self.s3.put_object.assert_called_once_with(Bucket="test-bucket", Key=image.storage_key,
                                                           Body=content, ContentType="image/png")
                self.assertEqual(image_data(image, True)["imageUrl"], "https://example.test/signed")
                self.assertEqual(self.client.post(url).json()["data"]["status"], "READY")
        response = self.client.post(reverse("debate-publish", args=[self.debate.pk]),
                                    headers={"Idempotency-Key": "publish-image"})
        self.assertEqual(response.status_code, 200, response.content)

    def test_identity_owner_and_upload_required(self):
        self.assert_error(self.reserve(), 403, "IDENTITY_VERIFICATION_REQUIRED")
        self.verify(self.creator)
        image_id = self.reserve().json()["data"]["assetId"]
        complete = reverse("asset-complete", args=[image_id])
        delete = reverse("asset-delete", args=[image_id])
        self.client.force_authenticate(self.other)
        self.assert_error(self.client.post(complete), 403, "IDENTITY_VERIFICATION_REQUIRED")
        self.verify(self.other)
        self.assert_error(self.client.post(complete), 403, "NOT_ASSET_OWNER")
        self.assert_error(self.client.delete(delete), 403, "NOT_ASSET_OWNER")
        self.client.force_authenticate(self.creator)
        self.s3.head_object.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadObject")
        self.assert_error(self.client.post(complete), 409, "ASSET_NOT_UPLOADED")
