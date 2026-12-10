"""Encode a reconstructed release for offline delivery."""

from collections.abc import Iterable
from pathlib import Path

from ghostpaper.release.shares import crc16, exam_tag

VERSION = 1
CODE_SIZE = 23
WORD_COUNT = 17
WORD_BITS = 11
WORD_MASK = (1 << WORD_BITS) - 1
PADDING_BITS = 3

_WORDS = Path(__file__).with_name("wordlist.txt").read_text(encoding="ascii").splitlines()
_WORD_INDEX = {word: index for index, word in enumerate(_WORDS)}


def encode_code(R: bytes, exam: str, slot: int) -> bytes:
    if len(R) != 16:
        raise ValueError("release secret must be 16 bytes")
    body = bytes((VERSION,)) + exam_tag(exam) + bytes((slot,)) + R
    return body + crc16(body)


def decode_code(code: bytes) -> tuple[bytes, int, bytes]:
    if len(code) != CODE_SIZE:
        raise ValueError(f"release code must be {CODE_SIZE} bytes")
    body, checksum = code[:-2], code[-2:]
    if checksum != crc16(body):
        raise ValueError("invalid release code CRC")
    if body[0] != VERSION:
        raise ValueError("unsupported release code version")
    return body[1:4], body[4], body[5:]


def code_to_words(code: bytes) -> list[str]:
    if len(code) != CODE_SIZE:
        raise ValueError(f"release code must be {CODE_SIZE} bytes")
    bits = int.from_bytes(code, "big") << PADDING_BITS
    shifts = range((WORD_COUNT - 1) * WORD_BITS, -1, -WORD_BITS)
    return [_WORDS[(bits >> shift) & WORD_MASK] for shift in shifts]


def words_to_code(words: str | Iterable[str]) -> bytes:
    phrase = words if isinstance(words, str) else " ".join(words)
    tokens = phrase.lower().split()
    if len(tokens) != WORD_COUNT:
        raise ValueError(f"release code must be {WORD_COUNT} words")
    bits = 0
    for word in tokens:
        try:
            index = _WORD_INDEX[word]
        except KeyError as exc:
            raise ValueError(f"unknown release code word: {word}") from exc
        bits = (bits << WORD_BITS) | index
    if bits & ((1 << PADDING_BITS) - 1):
        raise ValueError("nonzero release code padding")
    code = (bits >> PADDING_BITS).to_bytes(CODE_SIZE, "big")
    decode_code(code)
    return code
