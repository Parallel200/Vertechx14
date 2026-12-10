import json
import subprocess
import sys
from base64 import b64encode
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any

import demo_kms_release
import nitro_aws
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ghostpaper.hub import attested
from ghostpaper.hub.attested import KeyRelease, add_key_release
from ghostpaper.sealing.keys import key_id


def _envelope(tmp_path: Path, release: KeyRelease, plaintext: bytes) -> bytes:
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Release test")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(release._key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(minutes=1))
        .sign(release._key, hashes.SHA256())
    )
    cert_path = tmp_path / "cert.pem"
    cert_path.write_bytes(cert.public_bytes(Encoding.PEM))
    command = (
        "openssl",
        "cms",
        "-encrypt",
        "-binary",
        "-outform",
        "DER",
        "-aes-256-cbc",
        "-recip",
        str(cert_path),
        "-keyopt",
        "rsa_padding_mode:oaep",
        "-keyopt",
        "rsa_oaep_md:sha256",
    )
    return subprocess.run(command, input=plaintext, check=True, capture_output=True).stdout  # noqa: S603


def test_open_cms(tmp_path: Path) -> None:
    release = KeyRelease()
    raw = bytes(range(32))
    assert release.open(_envelope(tmp_path, release, raw)) == raw


def test_open_refuses_another_recipient(tmp_path: Path) -> None:
    ciphertext = _envelope(tmp_path, KeyRelease(), bytes(range(32)))
    with pytest.raises(ValueError):
        KeyRelease().open(ciphertext)


def test_attestation_returns_document(monkeypatch: pytest.MonkeyPatch) -> None:
    release = KeyRelease()

    def run(command: tuple[str, ...], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        assert command[:2] == ("/usr/bin/nitro-tpm-attest", "--public-key")
        assert Path(command[2]).read_bytes() == release._key.public_key().public_bytes(
            Encoding.DER, PublicFormat.SubjectPublicKeyInfo
        )
        assert kwargs["input"] is None
        return subprocess.CompletedProcess(command, 0, stdout=b"attestation", stderr=b"")

    monkeypatch.setattr(attested.subprocess, "run", run)
    app = FastAPI()
    add_key_release(app, release)
    response = TestClient(app).get("/attestation")
    assert response.status_code == 200
    assert response.json() == {"document": b64encode(b"attestation").decode("ascii")}


def test_attestation_missing_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(command: tuple[str, ...], **kwargs: Any) -> None:
        assert command[0] == "/usr/bin/nitro-tpm-attest"
        raise FileNotFoundError("attestation tool is missing")

    monkeypatch.setattr(attested.subprocess, "run", missing)
    app = FastAPI()
    add_key_release(app)
    response = TestClient(app).get("/attestation")
    assert response.status_code == 502
    assert response.json() == {"detail": "attestation tool is missing"}


def test_post_accepts_key_once(tmp_path: Path) -> None:
    release = KeyRelease()
    device = X25519PrivateKey.generate()
    raw = device.private_bytes_raw()
    ciphertext = b64encode(_envelope(tmp_path, release, raw)).decode("ascii")
    app = FastAPI()
    add_key_release(app, release)
    client = TestClient(app)

    response = client.post("/key", json={"ciphertext": ciphertext})
    assert response.status_code == 200
    assert response.json() == {"device_key_id": key_id(device.public_key().public_bytes_raw()).hex()}
    assert app.state.device_key.private_bytes_raw() == raw
    assert client.post("/key", json={"ciphertext": ciphertext}).status_code == 409


def test_post_rejects_wrong_length(tmp_path: Path) -> None:
    release = KeyRelease()
    ciphertext = b64encode(_envelope(tmp_path, release, b"short key")).decode("ascii")
    app = FastAPI()
    add_key_release(app, release)

    assert TestClient(app).post("/key", json={"ciphertext": ciphertext}).status_code == 400
    assert getattr(app.state, "device_key", None) is None


def test_post_rejects_invalid_ciphertext() -> None:
    app = FastAPI()
    add_key_release(app)
    client = TestClient(app)

    assert client.post("/key", json={"ciphertext": "!"}).status_code == 400
    assert client.post("/key", json={"ciphertext": "A" * (16 * 1024 + 1)}).status_code == 422


def test_key_policy_requires_both_pcrs() -> None:
    policy = nitro_aws.key_policy("123456789012", "a" * 64, "b" * 64)
    assert len(policy["Statement"]) == 2
    decrypts = 0
    for statement in policy["Statement"]:
        assert statement["Effect"] == "Allow"
        assert statement["Principal"] == {"AWS": "arn:aws:iam::123456789012:root"}
        actions = statement["Action"]
        if isinstance(actions, str):
            actions = [actions]
        assert all("*" not in action for action in actions)
        assert not any(
            action.startswith(("kms:GenerateDataKey", "kms:ReEncrypt", "kms:CreateGrant"))
            for action in actions
        )
        if "kms:Decrypt" in actions:
            decrypts += 1
            assert statement["Condition"] == {
                "StringEqualsIgnoreCase": {
                    "kms:RecipientAttestation:NitroTPMPCR4": "a" * 64,
                    "kms:RecipientAttestation:NitroTPMPCR12": "b" * 64,
                }
            }
    assert decrypts == 1


def test_upload_snapshot_splits_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    block_size = 512 * 1024
    first, last = b"a" * block_size, b"last block"
    image = tmp_path / "hub.raw"
    image.write_bytes(first + bytes(block_size) + last)
    blocks = {}
    calls = []

    def aws(*args: str) -> dict[str, str]:
        calls.append(args)
        if args[:2] == ("ebs", "start-snapshot"):
            assert args[2:] == ("--volume-size", "1", "--tags", "Key=project,Value=ghostpaper-18")
            return {"SnapshotId": "snap-test"}
        if args[:2] == ("ebs", "put-snapshot-block"):
            options = dict(zip(args[2::2], args[3::2], strict=True))
            block = Path(options["--block-data"]).read_bytes()
            assert len(block) == block_size
            assert options["--data-length"] == "524288"
            assert options["--checksum"] == b64encode(sha256(block).digest()).decode("ascii")
            assert options["--checksum-algorithm"] == "SHA256"
            assert options["--snapshot-id"] == "snap-test"
            blocks[int(options["--block-index"])] = block
        return {}

    monkeypatch.setattr(nitro_aws, "aws", aws)
    assert nitro_aws.upload_snapshot(image) == "snap-test"
    assert blocks == {0: first, 2: last.ljust(block_size, b"\0")}
    assert calls[-2:] == [
        ("ebs", "complete-snapshot", "--snapshot-id", "snap-test", "--changed-blocks-count", "2"),
        ("ec2", "wait", "snapshot-completed", "--snapshot-ids", "snap-test"),
    ]


def test_cleanup_continues_after_a_delete_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    arn = "arn:aws:kms:ap-south-1:123456789012:key/key-test"
    ours = {"Tags": [{"Key": "project", "Value": "ghostpaper-18"}], "State": {"Name": "running"}}
    other = {"Tags": [{"Key": "project", "Value": "another"}], "State": {"Name": "running"}}
    instances = [{"InstanceId": "i-test", **ours}, {"InstanceId": "i-other", **other}]
    listings = {
        "describe-instances": {"Reservations": [{"Instances": instances}]},
        "describe-images": {"Images": [{"ImageId": "ami-test", **ours}, {"ImageId": "ami-other"}]},
        "describe-snapshots": {"Snapshots": [{"SnapshotId": "snap-test", **ours}]},
        "describe-security-groups": {"SecurityGroups": [{"GroupId": "sg-test", **ours}]},
        "describe-volumes": {"Volumes": []},
    }
    calls = []
    key_state = "Enabled"

    def aws(service: str, operation: str, *args: str) -> dict[str, Any]:
        nonlocal key_state
        if operation in listings:
            assert service == "ec2"
            return listings[operation]
        if operation == "get-resources":
            assert service == "resourcegroupstaggingapi"
            assert args == (
                "--resource-type-filters",
                "kms:key",
                "--tag-filters",
                "Key=project,Values=ghostpaper-18",
            )
            return {"ResourceTagMappingList": [{"ResourceARN": arn}]}
        if operation == "describe-key":
            assert args == ("--key-id", arn)
            return {"KeyMetadata": {"KeyState": key_state}}
        calls.append((operation, *args))
        match operation:
            case "wait":
                listings["describe-instances"] = {"Reservations": []}
            case "deregister-image":
                listings["describe-images"] = {"Images": []}
            case "delete-snapshot":
                raise RuntimeError("An error occurred (InvalidSnapshot.InUse)")
            case "delete-security-group":
                listings["describe-security-groups"] = {"SecurityGroups": []}
            case "schedule-key-deletion":
                key_state = "PendingDeletion"
        return {}

    monkeypatch.setattr(nitro_aws, "aws", aws)
    assert nitro_aws.cleanup() == 1
    assert calls == [
        ("terminate-instances", "--instance-ids", "i-test"),
        ("wait", "instance-terminated", "--instance-ids", "i-test"),
        ("deregister-image", "--image-id", "ami-test"),
        ("delete-snapshot", "--snapshot-id", "snap-test"),
        ("delete-security-group", "--group-id", "sg-test"),
        ("schedule-key-deletion", "--key-id", arn, "--pending-window-in-days", "7"),
    ]
    output = capsys.readouterr()
    assert "snapshots remaining (snap-test)" in output.out
    assert "keys remaining (none)" in output.out
    assert "delete-snapshot failed (InvalidSnapshot.InUse)" in output.err


def test_demo_checks_all_cases_without_disclosing_error_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    approved, modified = "192.0.2.1:8080", "192.0.2.2:8080"
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps(
            {
                "key_id": "key-test",
                "wrapped_device_key": b64encode(b"wrapped").decode("ascii"),
                "device_key_id": "device-test",
                "ghostpaper-hub": approved,
                "ghostpaper-hub-modified": modified,
            }
        )
    )
    docs = []

    def hub_request(hub: str, path: str, data: dict[str, str] | None = None) -> dict[str, str]:
        if path == "/attestation":
            return {"document": b64encode(hub.encode()).decode("ascii")}
        assert (hub, path, data) == (approved, "/key", {"ciphertext": b64encode(b"cms").decode("ascii")})
        return {"device_key_id": "device-test"}

    def decrypt(key: str, ciphertext: bytes, document: bytes | None = None) -> bytes:
        assert (key, ciphertext) == ("key-test", b"wrapped")
        docs.append(document)
        if document == approved.encode():
            return b"cms"
        raise RuntimeError(
            "An error occurred (AccessDeniedException) when calling the Decrypt operation: "
            "arn:aws:iam::123456789012:root"
        )

    monkeypatch.setattr(demo_kms_release, "_hub_request", hub_request)
    monkeypatch.setattr(demo_kms_release, "decrypt", decrypt)
    monkeypatch.setattr(sys, "argv", ["demo", "--state", str(state)])
    assert demo_kms_release.main() == 0
    assert docs == [approved.encode(), modified.encode(), None]
    assert capsys.readouterr().out.splitlines() == [
        "Approved hub accepted the device key",
        "Modified hub denied as expected (AccessDeniedException)",
        "Decrypt without attestation denied as expected (AccessDeniedException)",
    ]
