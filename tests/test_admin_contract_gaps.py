"""Fields and parameters the admin console relied on that the API never had.

Found in the browser check on 2026-12-03. The issue search box and the worker-complaints
`worker_name` are tested with their moved routes (tests/test_admin_issues.py,
tests/test_worker_complaints.py). Still here: background jobs are off unless a process
asks for them.
"""

from app.core.config import Settings


def test_background_jobs_default_to_off():
    assert Settings.model_fields["RUN_BACKGROUND_JOBS"].default is False
