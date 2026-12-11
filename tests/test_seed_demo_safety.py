"""The demo seeder deletes every user and issue, so it must refuse production.

Production's database host is "db", the same name the dev compose file uses, so
the old host-only check treated production as local. The guard now reads
ENVIRONMENT first.
"""

import importlib.util
from pathlib import Path

_SEED_DEMO_PATH = Path(__file__).resolve().parent.parent / "scripts" / "seed_demo.py"


def _load_seed_demo():
    spec = importlib.util.spec_from_file_location("seed_demo_under_test", _SEED_DEMO_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_seed_demo_refuses_to_run_when_environment_is_production():
    seed_demo = _load_seed_demo()
    reason = seed_demo.build_refusal_reason(
        environment="production",
        database_url="postgresql+asyncpg://db:5432/civic",
        is_forced=False,
    )
    assert reason is not None
    assert "production" in reason


def test_seed_demo_allows_run_when_environment_is_development_on_local_host():
    seed_demo = _load_seed_demo()
    reason = seed_demo.build_refusal_reason(
        environment="development",
        database_url="postgresql+asyncpg://127.0.0.1:5434/civic",
        is_forced=False,
    )
    assert reason is None


def test_seed_demo_refuses_to_run_when_host_is_remote_in_development():
    seed_demo = _load_seed_demo()
    reason = seed_demo.build_refusal_reason(
        environment="development",
        database_url="postgresql+asyncpg://db.example.com:5432/civic",
        is_forced=False,
    )
    assert reason is not None


def test_seed_demo_allows_run_when_forced_in_production():
    seed_demo = _load_seed_demo()
    reason = seed_demo.build_refusal_reason(
        environment="production",
        database_url="postgresql+asyncpg://db:5432/civic",
        is_forced=True,
    )
    assert reason is None
