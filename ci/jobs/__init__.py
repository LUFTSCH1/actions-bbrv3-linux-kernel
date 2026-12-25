"""Command-line entry points used by the release workflow."""

import argparse

# Load each command by its full module name without preloading other entry points.
# https://docs.python.org/3.11/reference/import.html#regular-packages


# Require full flag names at all job boundaries. A typo or new option must never turn a
# dry run into a publish request. Parse before opening artifacts or contacting upstream.
# https://docs.python.org/3.11/library/argparse.html#allow-abbrev
def job_parser(description: str | None) -> argparse.ArgumentParser:
    return argparse.ArgumentParser(description=description, allow_abbrev=False)
