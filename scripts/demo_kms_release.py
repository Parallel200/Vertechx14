"""Check the KMS key release for approved and modified hubs."""

import argparse
import json
import sys
from base64 import b64decode, b64encode
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from nitro_aws import decrypt, error_code


def _hub_request(hub: str, path: str, data: dict[str, str] | None = None) -> dict[str, str]:
    with closing(HTTPConnection(hub, timeout=10)) as connection:
        if data is None:
            connection.request("GET", path)
        else:
            connection.request("POST", path, json.dumps(data), {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(json.loads(response.read())["detail"])
        return json.loads(response.read())


def _check(
    label: str, key: str, ciphertext: bytes, hub: str | None = None, expected_id: str | None = None
) -> bool:
    document = None
    try:
        if hub is not None:
            document = b64decode(_hub_request(hub, "/attestation")["document"], validate=True)
            if not document:
                raise ValueError("empty attestation document")
    except (HTTPException, OSError, ValueError, KeyError, TypeError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        print(f"{label} could not provide an attestation document ({reason})")
        return False
    try:
        released = decrypt(key, ciphertext, document)
    except RuntimeError as exc:
        code = error_code(exc) or "CLI error"
        if expected_id is None and code == "AccessDeniedException":
            print(f"{label} denied as expected ({code})")
            return True
        print(f"{label} decrypt failed ({code})")
        return False
    except (KeyError, ValueError, TypeError):
        print(f"{label} received an invalid decrypt response")
        return False
    if hub is None or expected_id is None:
        print(f"{label} unexpectedly allowed decrypt")
        return False
    try:
        result = _hub_request(hub, "/key", {"ciphertext": b64encode(released).decode("ascii")})
        if result["device_key_id"] == expected_id:
            print(f"{label} accepted the device key")
            return True
        print(f"{label} returned an unexpected device key ID")
    except (HTTPException, OSError, ValueError, KeyError, TypeError):
        print(f"{label} could not accept the device key")
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--state",
        type=Path,
        required=True,
        help="file written by nitro_aws.py deploy",
    )
    args = parser.parse_args()
    try:
        state = json.loads(args.state.read_text())
        key = state["key_id"]
        expected_id = state["device_key_id"]
        approved, modified = state["ghostpaper-hub"], state["ghostpaper-hub-modified"]
        ciphertext = b64decode(state["wrapped_device_key"], validate=True)
        if not isinstance(key, str) or not isinstance(expected_id, str):
            raise ValueError("invalid state fields")
    except (OSError, KeyError, ValueError, TypeError):
        print("Could not read the release state", file=sys.stderr)
        return 1

    results = (
        _check("Approved hub", key, ciphertext, approved, expected_id),
        _check("Modified hub", key, ciphertext, modified),
        _check("Decrypt without attestation", key, ciphertext),
    )
    return int(not all(results))


if __name__ == "__main__":
    sys.exit(main())
