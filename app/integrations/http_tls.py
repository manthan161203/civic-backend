"""How outbound HTTPS calls verify certificates.

Normally the httpx default: the certifi CAs with Python's strict checks. With
EXTRA_CA_BUNDLE_PATH set (development only; production refuses it), the machine's own CA
store and the extra CA are trusted and Python 3.13's VERIFY_X509_STRICT is cleared, because a TLS-inspecting firewall's
certificates lack the Authority Key Identifier that strict mode demands. The chain is still
verified to a trusted CA; an unknown or self-signed certificate is still refused.
"""

import ssl
from functools import lru_cache
from typing import Union

from app.core.config import settings


def build_verify(extra_ca_bundle_path: str | None) -> Union[bool, ssl.SSLContext]:
    """What to pass as httpx's ``verify=`` for ``extra_ca_bundle_path``."""
    if not extra_ca_bundle_path:
        return True
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=extra_ca_bundle_path)
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context


@lru_cache(maxsize=1)
def _verify_for(extra_ca_bundle_path: str | None) -> Union[bool, ssl.SSLContext]:
    return build_verify(extra_ca_bundle_path)


def outbound_verify() -> Union[bool, ssl.SSLContext]:
    """``verify=`` for outbound HTTPS clients, built once per configured path."""
    return _verify_for(settings.EXTRA_CA_BUNDLE_PATH)
