"""
The reporter's phone number is not public.
=========================================

``IssueReporterInfo`` carried ``phone``, and ``IssueResponse`` is
``from_attributes`` over a model with a ``reporter`` relationship — so *every*
``IssueResponse.model_validate(issue)`` populated it, at 24 call sites. The
exposure was never limited to admins:

* ``GET /issues/nearby`` takes only ``Depends(get_current_user)`` and returns a
  **list**. Any signed-in citizen got the phone number of everyone who had
  reported an issue near a chosen coordinate — no UUID guessing needed, and the
  coordinate is attacker-supplied.
* ``GET /issues/{id}``'s own docstring says "Citizens can view any issue"; the
  single access check there restricts *workers*, not citizens.

The fix is structural rather than a filter at each of the 24 sites: ``phone`` is
gone from the base schema, so no ``model_validate`` can put it on the wire. An
admin variant re-adds it and the admin routes opt in explicitly. A new endpoint
that forgets to opt in leaks nothing, which is the property a per-site strip
could not give.
"""

REPORTER_PHONE = "+919812345678"


def _reporter(db):
    """A citizen whose phone we can look for in responses."""
    from tests.conftest import make_user

    return make_user(db, "citizen", phone=REPORTER_PHONE, name="Reporter Rita")


# ── citizen-facing endpoints must not carry the phone ────────────────────────


def test_base_schema_cannot_carry_a_phone():
    """The guarantee is structural, not a filter a new route could forget.

    If someone re-adds ``phone`` to ``IssueReporterInfo``, this fails here rather
    than silently on whichever endpoint is written next.
    """
    from app.schemas.issue_schemas import (
        IssueReporterAdminInfo,
        IssueReporterInfo,
        IssueResponse,
    )

    assert "phone" not in IssueReporterInfo.model_fields
    assert "phone" in IssueReporterAdminInfo.model_fields

    annotation = IssueResponse.model_fields["reporter"].annotation
    assert IssueReporterAdminInfo not in getattr(annotation, "__args__", ()), (
        "IssueResponse.reporter must be the narrow type; the admin variant "
        "belongs on IssueAdminResponse only"
    )


# ── admins still get it ───────────────────────────────────────────────────────


def test_admin_variant_is_a_superset_of_the_public_one(db):
    """Guards against the admin schema drifting into a different shape."""
    from app.schemas.issue_schemas import IssueAdminResponse, IssueResponse

    missing = set(IssueResponse.model_fields) - set(IssueAdminResponse.model_fields)
    assert not missing, f"admin response dropped public fields: {sorted(missing)}"
