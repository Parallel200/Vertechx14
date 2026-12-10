import json

import pytest

from ghostpaper.sealing.keys import generate_device_key
from ghostpaper.sealing.pinwrap import WrongPins, open_device_key, seal_device_key

PINS = ("012345", "654321")
CENTRE = 42


@pytest.fixture(scope="module")
def sealed_key():
    key = generate_device_key()
    box = json.loads(json.dumps(seal_device_key(key, PINS, CENTRE)))
    return key.private_bytes_raw(), box


def test_right_pins_open_device_key(sealed_key):
    raw, box = sealed_key
    assert open_device_key(box, PINS, CENTRE).private_bytes_raw() == raw


@pytest.mark.parametrize(
    ("pins", "centre"), [(("012345", "654320"), CENTRE), (PINS[::-1], CENTRE), (PINS, CENTRE + 1)]
)
def test_wrong_pins_or_centre_refused(sealed_key, pins, centre):
    _, box = sealed_key
    with pytest.raises(WrongPins, match="PIN verification failed"):
        open_device_key(box, pins, centre)


@pytest.mark.parametrize("field", ["ciphertext", "salt", "nonce"])
def test_tampering_refused(sealed_key, field):
    _, box = sealed_key
    tampered = bytearray.fromhex(box[field])
    tampered[0] ^= 1
    with pytest.raises(WrongPins):
        open_device_key(box | {field: tampered.hex()}, PINS, CENTRE)


@pytest.mark.parametrize(
    ("field", "value"),
    [("version", True), ("kdf", {}), ("salt", None), ("nonce", "gg" * 12), ("ciphertext", "")],
)
def test_invalid_fields_refused(sealed_key, field, value):
    _, box = sealed_key
    with pytest.raises(ValueError, match="invalid sealed device key"):
        open_device_key(box | {field: value}, PINS, CENTRE)
