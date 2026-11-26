"""Keep current test instructions free of platform-dependent test totals."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEST_GUIDES = (
    "README.md", "RELEASE_NOTES.md", "OPERATOR_TESTING_GUIDE.md",
    "QUICKSTART_WINDOWS.md", "docs/OPERATOR_TUNING_GUIDE.md",
    "docs/OPERATOR_TESTING_MANUAL.md", "docs/START_HERE.md",
    "docs/BROKER_DESK_TESTING_GUIDE.md",
)


def test_current_testing_docs_do_not_pin_platform_dependent_counts():
    fixed_counts = re.compile(r"\b[\d,]+ passed, [\d,]+ skipped\b")
    stale = [name for name in TEST_GUIDES
             if fixed_counts.search((ROOT / name).read_text(encoding="utf-8"))]
    assert not stale, f"Use the current pytest summary instead of a fixed pass/skip count in {stale}"
