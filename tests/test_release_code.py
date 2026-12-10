import pytest

from ghostpaper.release.code import code_to_words, decode_code, encode_code, words_to_code

EXAM = "VTX14"
SLOT = 42
R = bytes(range(16))
CODE = bytes.fromhex("0140a0f52a000102030405060708090a0b0c0d0e0f7dec")
WORDS = (
    "access agree diary favorite abandon library army level alcohol "
    "debate across beef radio alley deal use ugly"
)


def test_release_code_round_trip():
    code = encode_code(R, EXAM, SLOT)
    assert len(code) == 23
    assert code == CODE
    words = code_to_words(code)
    assert len(words) == 17
    assert words == WORDS.split()
    assert words_to_code(words) == code
    assert decode_code(words_to_code(" \t" + "  \n".join(words).upper() + "  ")) == (
        bytes.fromhex("40a0f5"),
        SLOT,
        R,
    )


@pytest.mark.parametrize(
    ("words", "error"),
    [
        (WORDS.replace("diary", "dial"), "CRC"),
        (WORDS.replace("diary", "dairyx"), "unknown release code word"),
        (WORDS.removesuffix(" ugly"), "17 words"),
        (WORDS + " ugly", "17 words"),
        (WORDS.replace("ugly", "umbrella"), "padding"),
    ],
)
def test_bad_phone_words_are_rejected(words, error):
    with pytest.raises(ValueError, match=error):
        words_to_code(words)


def test_bad_hex_code_is_rejected():
    with pytest.raises(ValueError, match="23 bytes"):
        decode_code(CODE[:-1])
    damaged = CODE[:-1] + bytes([CODE[-1] ^ 1])
    with pytest.raises(ValueError, match="CRC"):
        decode_code(damaged)
