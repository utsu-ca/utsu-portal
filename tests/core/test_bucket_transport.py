import pytest

from core.filesvc.buckets import BucketError, BucketUnavailable, S3Bucket


def test_bucket_read_distinguishes_missing_object_from_provider_outage(monkeypatch):
    from botocore.exceptions import EndpointConnectionError
    from botocore.stub import Stubber

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    bucket = S3Bucket("synthetic", "us-east-1", "http://127.0.0.1:19000")
    with Stubber(bucket.client) as stub:
        stub.add_client_error("get_object", service_error_code="NoSuchKey", http_status_code=404)
        with pytest.raises(BucketError) as missing:
            bucket.read("missing", 10)
        assert not isinstance(missing.value, BucketUnavailable)
        stub.add_client_error("get_object", service_error_code="SlowDown", http_status_code=503)
        with pytest.raises(BucketUnavailable):
            bucket.read("busy", 10)

    def unavailable(**kwargs):
        raise EndpointConnectionError(endpoint_url="http://127.0.0.1:19000")

    monkeypatch.setattr(bucket.client, "get_object", unavailable)
    with pytest.raises(BucketUnavailable):
        bucket.read("offline", 10)
