"""Ledger of issues this tool created (R-12 / R-28). Written before the implementation."""
import pytest

from d2b.cache import DiskCache
from d2b.ledger import Ledger

SID_A, SID_B = "a" * 12, "b" * 12


def make(tmp_path, repo="octo/my-repo", file_key="FILEKEY1"):
    return Ledger(DiskCache(tmp_path), repo, file_key)


def test_R_12_records_survive_a_new_instance(tmp_path):
    make(tmp_path).record(SID_A, 5)
    assert make(tmp_path).entries() == {SID_A: 5}


def test_R_12_ledgers_are_separate_per_repo_and_file(tmp_path):
    make(tmp_path).record(SID_A, 5)
    assert make(tmp_path, repo="octo/other").entries() == {}
    assert make(tmp_path, file_key="OTHERFILE").entries() == {}


def test_R_12_recording_again_overwrites_the_number(tmp_path):
    ledger = make(tmp_path)
    ledger.record(SID_A, 5)
    ledger.record(SID_A, 9)
    assert ledger.entries() == {SID_A: 9}


def test_R_12_without_a_cache_the_ledger_is_empty_and_harmless():
    ledger = Ledger(None, "octo/r", "FILEKEY1")
    ledger.record(SID_A, 5)
    assert ledger.entries() == {}


@pytest.mark.parametrize("bad_id,bad_number", [("short", 1), ("A" * 12, 1), (SID_A, 0), (SID_A, -3), (SID_A, True), (SID_A, "7"), (SID_A, 1.5)])
def test_R_12_invalid_entries_are_rejected(tmp_path, bad_id, bad_number):
    ledger = make(tmp_path)
    with pytest.raises(ValueError):
        ledger.record(bad_id, bad_number)
    assert ledger.entries() == {}


def test_R_12_corrupt_or_wrong_shaped_storage_reads_as_empty_and_can_be_repaired(tmp_path):
    ledger = make(tmp_path)
    ledger.record(SID_A, 5)
    for f in tmp_path.rglob("*.json"):
        f.write_text("[1, 2, 3]")
    assert ledger.entries() == {}
    ledger.record(SID_B, 6)
    assert ledger.entries() == {SID_B: 6}


def test_R_12_garbage_pairs_inside_valid_storage_are_filtered(tmp_path):
    ledger = make(tmp_path)
    ledger.record(SID_A, 5)
    for f in tmp_path.rglob("*.json"):
        f.write_text('{"entries": {"%s": 5, "nope": 1, "%s": "x", "%s": -2}}' % (SID_A, SID_B, "c" * 12))
    assert ledger.entries() == {SID_A: 5}


def test_R_12_ledger_is_capped_keeping_the_newest(tmp_path):
    ledger = make(tmp_path)
    for i in range(Ledger.MAX_ENTRIES + 20):
        ledger.record(f"{i:012x}", i + 1)
    entries = ledger.entries()
    assert len(entries) == Ledger.MAX_ENTRIES and f"{Ledger.MAX_ENTRIES + 19:012x}" in entries and f"{0:012x}" not in entries
