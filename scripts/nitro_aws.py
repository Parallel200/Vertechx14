"""Manage the tagged AWS resources for the NitroTPM demo."""

import argparse
import json
import re
import subprocess
import sys
import time
from base64 import b64decode, b64encode
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from ipaddress import IPv4Network
from itertools import batched
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, BinaryIO

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from ghostpaper.sealing.keys import key_id

TAG_KEY = "project"
TAG_VALUE = "ghostpaper-18"
TAG = f"Key={TAG_KEY},Value={TAG_VALUE}"
GIB = 1024**3
BLOCK_SIZE = 512 * 1024
ZERO_BLOCK = bytes(BLOCK_SIZE)
WORKERS = 16
HUBS = ("ghostpaper-hub", "ghostpaper-hub-modified")
INSTANCE_TYPE = "t8i.small"  # the NitroTPM of T3 is too small for an attestation document
OS = Path(__file__).resolve().parent.parent / "os"
IMAGES = OS / "mkosi.output"
PCR_TOOL = OS / "nitro" / "usr" / "bin" / "nitro-tpm-pcr-compute"
PENDING_KEY_STATES = {"PendingDeletion", "PendingReplicaDeletion"}


def aws(*args: str, region: str = "ap-south-1") -> dict[str, Any]:
    """Run the CLI with the profile inherited from the environment."""
    command = ("aws", *args, "--region", region, "--output", "json", "--no-cli-pager")
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
    except OSError as exc:
        raise RuntimeError(str(exc)) from exc
    if result.returncode:
        raise RuntimeError(result.stderr.strip())
    try:
        return json.loads(result.stdout) if result.stdout.strip() else {}
    except json.JSONDecodeError as exc:
        raise RuntimeError("the AWS CLI returned invalid JSON") from exc


def error_code(error: RuntimeError) -> str | None:
    """Extract the CLI's error code without exposing its message."""
    match = re.search(r"An error occurred \(([A-Za-z][A-Za-z0-9._-]*)\)", str(error))
    return match[1] if match else None


def _tag_spec(resource: str) -> str:
    return f"ResourceType={resource},Tags=[{{{TAG}}}]"


def _blocks(source: BinaryIO) -> Iterator[tuple[int, bytes]]:
    for index, data in enumerate(iter(lambda: source.read(BLOCK_SIZE), b"")):
        block = data.ljust(BLOCK_SIZE, b"\0")
        if block != ZERO_BLOCK:
            yield index, block


def _put_block(snapshot: str, index: int, block: bytes) -> None:
    checksum = b64encode(sha256(block).digest()).decode("ascii")
    with NamedTemporaryFile() as file:
        file.write(block)
        file.flush()
        for attempt in range(4):
            try:
                aws(
                    "ebs",
                    "put-snapshot-block",
                    "--snapshot-id",
                    snapshot,
                    "--block-index",
                    str(index),
                    "--block-data",
                    file.name,
                    "--data-length",
                    str(BLOCK_SIZE),
                    "--checksum",
                    checksum,
                    "--checksum-algorithm",
                    "SHA256",
                )
                return
            except RuntimeError:
                if attempt == 3:
                    raise
                time.sleep(2**attempt)


def upload_snapshot(image: Path) -> str:
    """Upload the image's nonzero blocks and wait for the snapshot."""
    size = max(1, (image.stat().st_size + GIB - 1) // GIB)
    with image.open("rb") as source:
        snapshot = aws("ebs", "start-snapshot", "--volume-size", str(size), "--tags", TAG)["SnapshotId"]
        changed = 0
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            for batch in batched(_blocks(source), WORKERS):
                futures = [pool.submit(_put_block, snapshot, index, block) for index, block in batch]
                for future in futures:
                    future.result()
                    changed += 1
    aws("ebs", "complete-snapshot", "--snapshot-id", snapshot, "--changed-blocks-count", str(changed))
    aws("ec2", "wait", "snapshot-completed", "--snapshot-ids", snapshot)
    return snapshot


def register_image(snapshot: str, name: str) -> str:
    """Register a UEFI image with NitroTPM support."""
    root = "/dev/xvda"
    mapping = {
        "DeviceName": root,
        "Ebs": {"SnapshotId": snapshot, "VolumeType": "gp3", "DeleteOnTermination": True},
    }
    return aws(
        "ec2",
        "register-image",
        "--name",
        name,
        "--architecture",
        "x86_64",
        "--virtualization-type",
        "hvm",
        "--ena-support",
        "--boot-mode",
        "uefi",
        "--tpm-support",
        "v2.0",
        "--root-device-name",
        root,
        "--block-device-mappings",
        json.dumps([mapping]),
        "--tag-specifications",
        _tag_spec("image"),
    )["ImageId"]


def create_security_group(cidr: str) -> str:
    """Allow hub traffic from one IPv4 address in the default VPC."""
    network = IPv4Network(cidr)
    if network.prefixlen != 32:
        raise ValueError("the source must be an IPv4 /32")
    vpcs = aws("ec2", "describe-vpcs", "--filters", "Name=is-default,Values=true")["Vpcs"]
    if not vpcs:
        raise RuntimeError("no default VPC")
    group = aws(
        "ec2",
        "create-security-group",
        "--group-name",
        TAG_VALUE,
        "--description",
        "Ghost Paper hub",
        "--vpc-id",
        vpcs[0]["VpcId"],
        "--tag-specifications",
        _tag_spec("security-group"),
    )["GroupId"]
    aws(
        "ec2",
        "authorize-security-group-ingress",
        "--group-id",
        group,
        "--protocol",
        "tcp",
        "--port",
        "8080",
        "--cidr",
        str(network),
        "--tag-specifications",
        _tag_spec("security-group-rule"),
    )
    return group


def launch(ami: str, group: str, instance_type: str) -> str:
    """Launch the hub with a public IPv4 address and required IMDSv2."""
    groups = aws("ec2", "describe-security-groups", "--group-ids", group)["SecurityGroups"]
    vpc = groups[0]["VpcId"]
    subnets = aws(
        "ec2",
        "describe-subnets",
        "--filters",
        f"Name=vpc-id,Values={vpc}",
        "Name=default-for-az,Values=true",
        "Name=state,Values=available",
    )["Subnets"]
    if not subnets:
        raise RuntimeError("no available default subnet")
    subnet = subnets[0]["SubnetId"]
    interface = f"DeviceIndex=0,AssociatePublicIpAddress=true,DeleteOnTermination=true,Groups={group}"
    return aws(
        "ec2",
        "run-instances",
        "--image-id",
        ami,
        "--instance-type",
        instance_type,
        "--count",
        "1",
        "--network-interfaces",
        f"{interface},SubnetId={subnet}",
        "--metadata-options",
        "HttpTokens=required,HttpEndpoint=enabled",
        "--instance-initiated-shutdown-behavior",
        "terminate",
        "--tag-specifications",
        *(_tag_spec(kind) for kind in ("instance", "volume", "network-interface")),
    )["Instances"][0]["InstanceId"]


def public_ip(instance: str) -> str:
    """Return the running instance's public IPv4 address."""
    aws("ec2", "wait", "instance-running", "--instance-ids", instance)
    result = aws("ec2", "describe-instances", "--instance-ids", instance)
    ip = result["Reservations"][0]["Instances"][0].get("PublicIpAddress")
    if not ip:
        raise RuntimeError("the instance has no public IPv4 address")
    return ip


def key_policy(account: str, pcr4: str, pcr12: str) -> dict[str, Any]:
    """Allow decryption only with both approved NitroTPM measurements."""
    allow = {"Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{account}:root"}, "Resource": "*"}
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                **allow,
                "Action": [
                    "kms:DescribeKey",
                    "kms:GetKeyPolicy",
                    "kms:PutKeyPolicy",
                    "kms:Encrypt",
                    "kms:ScheduleKeyDeletion",
                    "kms:TagResource",
                    "kms:ListResourceTags",
                ],
            },
            {
                **allow,
                "Action": "kms:Decrypt",
                "Condition": {
                    "StringEqualsIgnoreCase": {
                        "kms:RecipientAttestation:NitroTPMPCR4": pcr4,
                        "kms:RecipientAttestation:NitroTPMPCR12": pcr12,
                    },
                },
            },
        ],
    }


def create_key(pcr4: str, pcr12: str) -> str:
    """Create a symmetric KMS key with the attestation policy."""
    account = aws("sts", "get-caller-identity")["Account"]
    policy = json.dumps(key_policy(account, pcr4, pcr12))
    tags = f"TagKey={TAG_KEY},TagValue={TAG_VALUE}"
    return aws("kms", "create-key", "--policy", policy, "--tags", tags)["KeyMetadata"]["KeyId"]


def encrypt(key: str, plaintext: bytes) -> bytes:
    """Wrap plaintext with the KMS key."""
    with NamedTemporaryFile() as file:
        file.write(plaintext)
        file.flush()
        result = aws("kms", "encrypt", "--key-id", key, "--plaintext", f"fileb://{file.name}")
    return b64decode(result["CiphertextBlob"], validate=True)


def decrypt(key: str, ciphertext: bytes, document: bytes | None = None) -> bytes:
    """Ask KMS to decrypt, using the document's recipient key when supplied."""
    with NamedTemporaryFile() as wrapped, NamedTemporaryFile() as attestation:
        wrapped.write(ciphertext)
        wrapped.flush()
        args = ["kms", "decrypt", "--key-id", key, "--ciphertext-blob", f"fileb://{wrapped.name}"]
        field = "Plaintext"
        if document is not None:
            attestation.write(document)
            attestation.flush()
            args.extend(
                (
                    "--recipient",
                    f"KeyEncryptionAlgorithm=RSAES_OAEP_SHA_256,AttestationDocument@=fileb://{attestation.name}",
                )
            )
            field = "CiphertextForRecipient"
        return b64decode(aws(*args)[field], validate=True)


def _try_aws(*args: str, ignore: str | None = None) -> dict[str, Any] | None:
    try:
        return aws(*args)
    except RuntimeError as exc:
        code = error_code(exc)
        if code is not None and code == ignore:
            return {}
        print(f"{' '.join(args[:2])} failed ({code or 'CLI error'})", file=sys.stderr)
        return None


def _is_ours(resource: dict[str, Any]) -> bool:
    return {"Key": TAG_KEY, "Value": TAG_VALUE} in resource.get("Tags", [])


def _tagged_ids(kind: str) -> list[str] | None:
    """List our resources. Tags are compared here because EC2's tag filter misses pending snapshots."""
    collection, field, options = {
        "instances": ("Reservations", "InstanceId", ()),
        "images": ("Images", "ImageId", ("--owners", "self", "--include-disabled", "--include-deprecated")),
        "snapshots": ("Snapshots", "SnapshotId", ("--owner-ids", "self")),
        "volumes": ("Volumes", "VolumeId", ()),
        "security-groups": ("SecurityGroups", "GroupId", ()),
    }[kind]
    result = _try_aws("ec2", f"describe-{kind}", *options)
    if result is None:
        return None
    items = result[collection]
    if kind == "instances":
        items = [item for group in items for item in group["Instances"]]
        items = [item for item in items if item["State"]["Name"] != "terminated"]
    return sorted(item[field] for item in items if _is_ours(item))


def _tagged_key_states() -> dict[str, str | None] | None:
    result = _try_aws(
        "resourcegroupstaggingapi",
        "get-resources",
        "--resource-type-filters",
        "kms:key",
        "--tag-filters",
        f"Key={TAG_KEY},Values={TAG_VALUE}",
    )
    if result is None:
        return None
    states = {}
    for mapping in result["ResourceTagMappingList"]:
        arn = mapping["ResourceARN"]
        key = _try_aws("kms", "describe-key", "--key-id", arn, ignore="NotFoundException")
        if key is None:
            states[arn] = None
        elif key:
            states[arn] = key["KeyMetadata"]["KeyState"]
    return states


def status() -> int:
    """List tagged resources that still need attention."""
    remaining = {
        kind: _tagged_ids(kind) for kind in ("instances", "images", "snapshots", "volumes", "security-groups")
    }
    keys = _tagged_key_states()
    remaining["keys"] = (
        None
        if keys is None
        else sorted(arn for arn, state in keys.items() if state not in PENDING_KEY_STATES)
    )
    for kind, ids in remaining.items():
        summary = "unknown" if ids is None else ", ".join(ids) or "none"
        print(f"{kind} remaining ({summary})")
    return int(any(ids is None or ids for ids in remaining.values()))


def cleanup() -> int:
    """Remove tagged resources in dependency order and list the remainder."""
    instances = _tagged_ids("instances") or []
    terminating = [
        instance
        for instance in instances
        if _try_aws("ec2", "terminate-instances", "--instance-ids", instance) is not None
    ]
    for instance in terminating:
        _try_aws("ec2", "wait", "instance-terminated", "--instance-ids", instance)
    for kind, operation, option in (
        ("images", "deregister-image", "--image-id"),
        ("snapshots", "delete-snapshot", "--snapshot-id"),
        ("security-groups", "delete-security-group", "--group-id"),
    ):
        for resource in _tagged_ids(kind) or []:
            _try_aws("ec2", operation, option, resource)
    for arn, state in (_tagged_key_states() or {}).items():
        if state == "Enabled":
            _try_aws("kms", "schedule-key-deletion", "--key-id", arn, "--pending-window-in-days", "7")
    return status()


def measure(uki: Path) -> dict[str, str]:
    """Compute the boot measurements EC2 will report for a unified kernel image."""
    result = subprocess.run([PCR_TOOL, "--image", uki], capture_output=True, text=True, check=True)  # noqa: S603
    return json.loads(result.stdout)["Measurements"]


def deploy(cidr: str, state: Path, instance_type: str) -> None:
    """Create the key, both images and both hubs, and write what the demo needs to `state`."""
    pcrs = measure(IMAGES / "ghostpaper-hub.efi")
    device = X25519PrivateKey.generate()
    key = create_key(pcrs["PCR4"], pcrs["PCR12"])
    details = {
        "key_id": key,
        "wrapped_device_key": b64encode(encrypt(key, device.private_bytes_raw())).decode("ascii"),
        "device_key_id": key_id(device.public_key().public_bytes_raw()).hex(),
    }
    group = create_security_group(cidr)
    for name in HUBS:
        print(f"{name}: uploading", flush=True)
        ami = register_image(upload_snapshot(IMAGES / f"{name}.raw"), f"{name}-{int(time.time())}")
        details[name] = f"{public_ip(launch(ami, group, instance_type))}:8080"
        print(f"{name}: launched", flush=True)
        state.write_text(json.dumps(details))


def relaunch(name: str, state: Path, instance_type: str) -> None:
    """Start a fresh hub from an image that `deploy` already uploaded. It can accept the key again."""
    images = aws("ec2", "describe-images", "--owners", "self")["Images"]
    ami = next(i["ImageId"] for i in images if _is_ours(i) and i["Name"].rpartition("-")[0] == name)
    groups = _tagged_ids("security-groups") or []
    details = json.loads(state.read_text())
    details[name] = f"{public_ip(launch(ami, groups[0], instance_type))}:8080"
    state.write_text(json.dumps(details))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("deploy", help="create everything (costs money until cleanup)")
    create.add_argument("--cidr", required=True, help="your public IPv4 address as a /32")
    create.add_argument("--state", type=Path, required=True, help="file to write for demo_kms_release.py")
    again = commands.add_parser("relaunch", help="start a fresh hub from an uploaded image")
    again.add_argument("--hub", choices=HUBS, required=True)
    again.add_argument("--state", type=Path, required=True, help="file written by deploy")
    for command in (create, again):
        command.add_argument("--instance-type", default=INSTANCE_TYPE)
    commands.add_parser("cleanup", help="delete everything with our tag")
    commands.add_parser("status", help="list what still exists")
    args = parser.parse_args()
    if args.command == "deploy":
        deploy(args.cidr, args.state, args.instance_type)
        return 0
    if args.command == "relaunch":
        relaunch(args.hub, args.state, args.instance_type)
        return 0
    return cleanup() if args.command == "cleanup" else status()


if __name__ == "__main__":
    sys.exit(main())
