"""The seeded HEALTHCHECK's start period outlasts the owner seed's deadline.

When it did not, Docker declared a seeded console unhealthy while its seed was
still working, and testcontainers stopped waiting (ubitofu run 2197).
"""

import re
from pathlib import Path

from unifi_runtime.seed import uos_owner

SEEDED = Path(__file__).resolve().parents[2] / "unifi-os" / "seeded" / "Dockerfile"

MARGIN = 2 * 60


def start_period_seconds():
    match = re.search(r"--start-period=(\d+)(m|s)", SEEDED.read_text())
    assert match, f"no --start-period in {SEEDED}"
    value, unit = int(match.group(1)), match.group(2)
    return value * 60 if unit == "m" else value


def test_the_start_period_covers_the_seed_deadline_with_margin():
    # The deadline counts from container start, as the start period does.
    needed = uos_owner.SEED_DEADLINE_SECONDS + MARGIN
    assert start_period_seconds() >= needed, (
        f"seeded start period {start_period_seconds()}s is shorter than the seed's "
        f"{uos_owner.SEED_DEADLINE_SECONDS}s deadline plus {MARGIN}s margin ({needed}s)"
    )
