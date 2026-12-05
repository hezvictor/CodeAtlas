"""Entry point for the judge worker container: ``python -m app.judge_runner``."""

import asyncio

from .config import get_settings
from .judge.runner import main
from .logging_config import configure_logging

if __name__ == "__main__":
    configure_logging(get_settings().log_level)
    asyncio.run(main())
