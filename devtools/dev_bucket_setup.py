"""Initialize the local development bucket and its persistent encryption key."""

import os
import sys
import time
from pathlib import Path


def key() -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    directory = Path("/app/dev-bucket-key")
    directory.mkdir(exist_ok=True)
    path = directory / "key.pem"
    if not path.exists():
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "wb") as file:
            file.write(pem)
        os.chown(path, 10001, -1)
    os.chown(directory, 10001, -1)


def bucket() -> None:
    import boto3
    from botocore.config import Config
    from botocore.exceptions import ClientError, ConnectionClosedError, EndpointConnectionError

    client = boto3.client("s3", endpoint_url="http://bucket:9000", region_name="us-east-1",
                          config=Config(signature_version="s3v4", connect_timeout=2, read_timeout=3,
                                        retries={"total_max_attempts": 1}, s3={"addressing_style": "path"}))
    name = "portal-dev"
    for attempt in range(60):
        try:
            client.list_buckets()
            break
        except (EndpointConnectionError, ConnectionClosedError):
            if attempt == 59:
                raise
            time.sleep(1)
        except ClientError as exc:
            if attempt == 59 or exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0) < 500:
                raise
            time.sleep(1)
    try:
        client.head_bucket(Bucket=name)
    except ClientError as exc:
        if exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") != 404:
            raise
        client.create_bucket(Bucket=name)
    client.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Enabled"})
    client.put_bucket_cors(Bucket=name, CORSConfiguration={"CORSRules": [{
        "AllowedOrigins": [os.environ["PORTAL_BASE_URL"]], "AllowedMethods": ["PUT"],
        "AllowedHeaders": ["Content-Type", "If-None-Match", "x-amz-checksum-sha256"],
    }]})


if __name__ == "__main__":
    if sys.argv[1:] == ["key"]:
        key()
    elif sys.argv[1:] == ["bucket"]:
        bucket()
    else:
        raise SystemExit("usage: dev_bucket_setup.py key|bucket")
