"""Meta-test: every spec rule R-xx must have at least one test named test_R_xx_*.

Rules not yet built are listed in PENDING. As each rule gets tests, remove it from
PENDING; a rule cannot be both pending and tested, so the list can only shrink.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "specs" / "001-design-to-backlog.md"

PENDING = {
    "R-01", "R-03", "R-05", "R-06", "R-08", "R-10", "R-11", "R-12",
    "R-13", "R-14", "R-15", "R-16", "R-17", "R-18", "R-19", "R-20",
}


def _spec_rules():
    return set(re.findall(r"\bR-\d\d\b", SPEC.read_text()))


def _tested_rules():
    found = set()
    for f in (ROOT / "tests").glob("test_*.py"):
        found |= {f"R-{n}" for n in re.findall(r"def test_R_(\d\d)_", f.read_text())}
    return found


def test_every_rule_has_a_test_or_is_pending():
    missing = _spec_rules() - _tested_rules() - PENDING
    assert not missing, f"rules without tests: {sorted(missing)}"


def test_pending_list_contains_only_untested_rules():
    stale = PENDING & _tested_rules()
    assert not stale, f"remove from PENDING (now tested): {sorted(stale)}"


def test_tests_reference_only_rules_that_exist_in_spec():
    unknown = _tested_rules() - _spec_rules()
    assert not unknown, f"tests for rules not in spec: {sorted(unknown)}"
