"""Fingerprint a named list of repository files."""

import hashlib


def source_sha256(root, names):
    digest = hashlib.sha256()
    for name in sorted(names):
        digest.update(name.encode() + b"\0" + (root / name).read_bytes())
    return digest.hexdigest()
