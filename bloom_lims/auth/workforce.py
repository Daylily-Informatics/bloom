"""Admission of verified staff identities to Bloom's configured workforce."""

from bloom_lims.config import get_settings


def workforce_email(value):
    if not isinstance(value, str):
        raise PermissionError("A workforce email is required")
    email = value.strip().lower()
    local, separator, domain = email.partition("@")
    if (
        not local
        or not separator
        or "@" in domain
        or any(c.isspace() for c in email)
        or domain not in get_settings().auth.cognito_allowed_domains
    ):
        raise PermissionError("This email domain is outside Bloom's workforce")
    return email


def verified_workforce_email(email, verified):
    if verified is not True and verified != "true":
        raise PermissionError("A verified workforce email is required")
    return workforce_email(email)


def require_access_admin_email(email):
    domain = workforce_email(email).partition("@")[2]
    if not domain or domain != get_settings().auth.access_admin_domain:
        raise PermissionError(
            "Bloom access administration requires the configured administrator domain"
        )
