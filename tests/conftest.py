"""Pytest config: put the app root on sys.path so `import quantdesk` works in tests."""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Shared sample data path for tests. Portable: override with the QUANTDESK_TEST_CSV
# env var; otherwise fall back to the maintainer's local file. Tests that need it
# call `require_sample_csv()` (or use the `sample_csv` fixture) so they SKIP with a
# clear message on a machine that doesn't have the file, instead of erroring.
# Optional local OHLCV. Set QUANTDESK_TEST_CSV to a file on this machine.
# An empty default skips those tests instead of pointing at a personal path.
SAMPLE_CSV = os.environ.get("QUANTDESK_TEST_CSV", "")
# Data ROOT for tests that scan a folder (batch / 1-minute glob).
SAMPLE_DIR = os.environ.get("QUANTDESK_TEST_DIR", "")
# Skip a whole module when its data isn't on this machine (portable CI).
requires_sample = pytest.mark.skipif(
    not SAMPLE_CSV or not Path(SAMPLE_CSV).is_file(),
    reason="sample CSV not present; set QUANTDESK_TEST_CSV to run data-backed tests",
)


def require_sample_csv() -> str:
    """Return SAMPLE_CSV, or skip the test if the file isn't present on this machine."""
    if not SAMPLE_CSV or not Path(SAMPLE_CSV).is_file():
        pytest.skip(
            f"sample data not found at {SAMPLE_CSV}; set QUANTDESK_TEST_CSV to a "
            f"RELIANCE-style OHLCV CSV to run this test."
        )
    return SAMPLE_CSV


@pytest.fixture()
def sample_csv() -> str:
    return require_sample_csv()
