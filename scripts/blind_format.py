"""Portable JSON envelope shared by the offline collector and independent scorer."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def serialized(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def unique(items):
    result = {}
    for key, value in items:
        require(key not in result, f"重复的字段名 {key}")
        result[key] = value
    return result


def load(path):
    raw = Path(path).read_bytes()
    data = json.loads(raw, object_pairs_hook=unique)
    serialized(data)  # Refuse non-finite numbers and unpaired surrogates.
    return data, sha(raw)


def save(path, data):
    raw = serialized(data) + b"\n"
    with os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "wb") as output:
        output.write(raw)
        output.flush()
        os.fsync(output.fileno())
    return sha(raw)
