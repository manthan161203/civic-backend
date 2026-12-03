"""``python -m app.jobs``: the jobs process entry point."""

import asyncio

from app.jobs.job_runner import main

asyncio.run(main())
