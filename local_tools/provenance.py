"""Trusted hashes of the exact input bytes packaged by C; no model-provided versions."""
from hashlib import sha256
import json


def source_manifest(files):
    return {name:sha256(content).hexdigest() for name,content in sorted(files.items())}


def source_version(manifest):
    return sha256(json.dumps(manifest,sort_keys=True,separators=(',',':')).encode()).hexdigest()
