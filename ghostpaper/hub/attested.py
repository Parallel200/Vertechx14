"""Run the hub with an attested device key release."""

import argparse
import subprocess
from base64 import b64decode, b64encode
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Annotated

import uvicorn
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, StringConstraints

from ghostpaper.sealing.keys import key_id


def _run(*command: str, data: bytes | None = None) -> bytes:
    try:
        result = subprocess.run(command, input=data, capture_output=True, check=False)  # noqa: S603
    except OSError as exc:
        raise ValueError(str(exc)) from exc
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or f"{command[0]} failed")
    return result.stdout


class KeyRelease:
    """Keep the attested recipient key in memory."""

    def __init__(self) -> None:
        self._key = generate_private_key(public_exponent=65537, key_size=2048)

    def document(self) -> bytes:
        """Attest the recipient's public key."""
        public = self._key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
        with NamedTemporaryFile() as file:
            file.write(public)
            file.flush()
            return _run("/usr/bin/nitro-tpm-attest", "--public-key", file.name)

    def open(self, ciphertext: bytes) -> bytes:
        """Open the CMS envelope returned by KMS."""
        private = self._key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
        with NamedTemporaryFile() as file:
            file.write(ciphertext)
            file.flush()
            return _run(
                "openssl",
                "cms",
                "-decrypt",
                "-inform",
                "DER",
                "-in",
                file.name,
                "-inkey",
                "/dev/stdin",
                data=private,
            )


class KeyRequest(BaseModel):
    ciphertext: Annotated[str, StringConstraints(max_length=16 * 1024)]


def add_key_release(app: FastAPI, release: KeyRelease | None = None) -> None:
    """Expose attestation and accept a device key once."""
    recipient = release if release is not None else KeyRelease()
    lock = Lock()

    @app.get("/attestation")
    def attestation() -> dict[str, str]:
        try:
            return {"document": b64encode(recipient.document()).decode("ascii")}
        except ValueError as exc:
            raise HTTPException(502, str(exc)) from exc

    @app.post("/key")
    def load_key(request: KeyRequest) -> dict[str, str]:
        with lock:
            if getattr(app.state, "device_key", None) is not None:
                raise HTTPException(409, "the device key is already set")
            try:
                raw = recipient.open(b64decode(request.ciphertext, validate=True))
                if len(raw) != 32:
                    raise ValueError("the device key must be 32 bytes")
                key = X25519PrivateKey.from_private_bytes(raw)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            app.state.device_key = key
            return {"device_key_id": key_id(key.public_key().public_bytes_raw()).hex()}


def main() -> None:
    from ghostpaper.hub.app import app

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    add_key_release(app)
    print("Hub ready", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
