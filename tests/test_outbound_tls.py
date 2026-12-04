"""EXTRA_CA_BUNDLE_PATH: trusted on a development machine behind a TLS-inspecting firewall,
refused in production, and never a switch that turns verification off."""

import ssl

from app.core.config import Settings, collect_problems
from app.integrations.http_tls import build_verify


def test_without_an_extra_ca_httpx_keeps_its_default_strict_verification():
    assert build_verify(None) is True


def test_an_extra_ca_is_trusted_with_verification_still_on():
    # Any PEM bundle will do; the system's own is always there.
    context = build_verify(ssl.get_default_verify_paths().cafile)

    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert not context.verify_flags & ssl.VERIFY_X509_STRICT


def test_production_refuses_an_extra_ca():
    production = Settings(ENVIRONMENT="production", EXTRA_CA_BUNDLE_PATH="/etc/ssl/firewall-ca.pem")

    assert any("EXTRA_CA_BUNDLE_PATH" in problem for problem in collect_problems(production))
