"""The pytest capture drains every chunk and preserves complete characters at the retained boundary."""
from io import BytesIO

import pytest

from anaconda_harness import sandbox_io


class Chunked(BytesIO):
    def __init__(self, payload, size):
        super().__init__(payload)
        self.size = size

    def read(self, count):
        assert 0 < count <= 65536
        return super().read(min(count, self.size))


@pytest.mark.parametrize("extra", [-1, 0, 1, 200000])
@pytest.mark.parametrize("chunk", [31, 65536])
def test_tail_drains_large_output_and_keeps_the_original_limit(extra, chunk):
    payload = b"header\n" + b"z" * (sandbox_io.OUTPUT_LIMIT + extra - 12) + b"\nend\n"
    stream = Chunked(payload, chunk)
    parts = []
    sandbox_io._read_tail(stream, parts)
    assert stream.tell() == len(payload)
    actual = b"".join(parts)
    if extra > 0:
        assert actual.endswith(payload[-sandbox_io.OUTPUT_LIMIT:])
        assert len(actual) <= sandbox_io.OUTPUT_LIMIT + 200
        assert "saída truncada" in actual[:200].decode()
    else:
        assert actual == payload


@pytest.mark.parametrize("character", ["é", "水", "🌲"])
@pytest.mark.parametrize("windows", [False, True])
def test_tail_boundary_never_turns_a_valid_long_utf8_line_into_mojibake(monkeypatch, character, windows):
    monkeypatch.setattr("locale.getencoding", lambda: "cp1252")
    encoded = character.encode("utf-8")
    for offset in range(1, len(encoded)):
        rest = ("水🌲" * 13 + " END").encode("utf-8")
        expected = b"x" * (sandbox_io.OUTPUT_LIMIT - len(encoded) + offset - len(rest)) + rest
        payload = b"head" * 20000 + encoded + expected
        parts = []
        sandbox_io._read_tail(Chunked(payload, 117), parts)
        raw = b"".join(parts)
        shown = sandbox_io._output_text(raw, windows=windows)
        assert shown.endswith(expected.decode()) and "\ufffd" not in shown
        assert len(raw) <= sandbox_io.OUTPUT_LIMIT + 200


@pytest.mark.parametrize("encoding", ["cp1252", "cp850"])
def test_tail_preserves_the_windows_code_page_fallback_for_complete_lines(monkeypatch, encoding):
    monkeypatch.setattr("locale.getencoding", lambda: encoding)
    payload = b"header" * 15000 + "posição: ação\r\n".encode(encoding) + "UTF-8 水\n".encode()
    parts = []
    sandbox_io._read_tail(Chunked(payload, 1024), parts)
    assert sandbox_io._output_text(b"".join(parts), windows=True).endswith("posição: ação\r\nUTF-8 水\n")


def test_generic_processes_keep_the_existing_prefix_contract():
    payload = b"entry\n" + b"x" * 80000 + b"tail"
    parts = []
    sandbox_io._read_bounded(Chunked(payload, 257), parts)
    saved = b"".join(parts)
    assert saved.startswith(payload[:sandbox_io.OUTPUT_LIMIT]) and b"tail" not in saved
