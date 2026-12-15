"""Assemble the CA bundle used by the official T-Invest REST endpoints."""

from importlib.resources import files
from pathlib import Path

import requests


def WriteBankTrustBundle(directory: str) -> str:
    """Combine the Requests and packaged T-Invest roots in a caller-owned directory."""

    default_roots = Path(requests.certs.where()).read_bytes()
    bank_root = files("tksbrokerapi").joinpath("certs", "russian-trusted-root-ca.pem").read_bytes()
    bundle = Path(directory, "ca.pem")
    bundle.write_bytes(default_roots + b"\n" + bank_root)

    return str(bundle)
