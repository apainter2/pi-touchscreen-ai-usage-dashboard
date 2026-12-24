"""Launch the dashboard setup menu from a checkout: sudo python3 setup.py

Packaging metadata lives in pyproject.toml. A build tool also runs this file, so
build commands are passed to setuptools.
"""

import sys
from pathlib import Path

_BUILD_COMMANDS = {
    "bdist",
    "bdist_wheel",
    "build",
    "clean",
    "develop",
    "dist_info",
    "editable_wheel",
    "egg_info",
    "install",
    "sdist",
}

if _BUILD_COMMANDS.intersection(sys.argv[1:]):
    from setuptools import setup

    setup()
elif __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
    from ai_usage_dashboard.setup_cli import main

    sys.exit(main())
