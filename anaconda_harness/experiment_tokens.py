"""Count tokens in offline experiments without downloading or changing the operator's vocabulary."""
from __future__ import annotations

import hashlib
import importlib.util
import os
from pathlib import Path
import tempfile
from threading import Lock
from unittest.mock import patch


_LOAD_LOCK = Lock()


def _read_cached_vocabulary(blobpath: str, expected_hash: str | None = None) -> bytes:
    # Match tiktoken's lookup order. Its standard loader removes a bad entry
    # before downloading a replacement, which an offline check should never do.
    directory = os.environ.get("TIKTOKEN_CACHE_DIR", os.environ.get("DATA_GYM_CACHE_DIR"))
    if directory is None:
        directory = os.path.join(tempfile.gettempdir(), "data-gym-cache")
    if not directory or not expected_hash:
        raise FileNotFoundError
    filename = hashlib.sha1(blobpath.encode(), usedforsecurity=False).hexdigest()
    path = Path(directory) / filename
    if not path.is_file():
        raise FileNotFoundError
    # cl100k_base is about 1.7 MB. Bound reads even for incomplete or unrelated files.
    with path.open("rb") as stream:
        data = stream.read(4 * 1024 * 1024)
    if hashlib.sha256(data).hexdigest() != expected_hash:
        raise ValueError("Unexpected tokenizer vocabulary digest")
    return data


def estimate_tokens(text: str) -> int:
    """Preserve the original byte estimate when replaying without a vocabulary."""
    return -(-len(text.encode("utf-8")) // 4)


def token_counter():
    """Use a cached cl100k_base vocabulary or estimate one token per four UTF-8 bytes."""
    if importlib.util.find_spec("tiktoken") is not None:
        try:
            import tiktoken
            from tiktoken import load

            # Concurrent offline callers must restore the original loader in order.
            with (
                _LOAD_LOCK,
                patch.object(load, "read_file_cached", _read_cached_vocabulary),
                patch.object(load, "read_file", side_effect=FileNotFoundError),
            ):
                encoding = tiktoken.get_encoding("cl100k_base")
        except (ImportError, OSError, ValueError, AttributeError):
            pass
        else:
            return (lambda text: len(encoding.encode_ordinary(text))), "tiktoken:cl100k_base"
    return estimate_tokens, "bytes/4"
