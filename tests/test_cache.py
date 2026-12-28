"""Disk cache and Figma caching wrapper (R-13). Written before the implementation."""
import json

import pytest

from d2b.cache import CachingFigmaClient, DiskCache, sha
from d2b.figma import FigmaError
from d2b.scout import Scout
from tests.fakes import FakeFigmaClient, canvas, client_for, frame, load_fixture, text

KEY = "a" * 64


# ---- DiskCache ----

def test_R_13_roundtrip_and_miss(tmp_path):
    c = DiskCache(tmp_path / "cache")
    assert c.get("draft", KEY) is None
    c.put("draft", KEY, {"epics": [1, 2]})
    assert c.get("draft", KEY) == {"epics": [1, 2]}


def test_R_13_namespaces_are_separate(tmp_path):
    c = DiskCache(tmp_path)
    c.put("draft", KEY, {"a": 1})
    assert c.get("figma", KEY) is None


def test_R_13_corrupt_entry_is_a_miss_and_can_be_overwritten(tmp_path):
    c = DiskCache(tmp_path)
    c.put("draft", KEY, {"a": 1})
    (tmp_path / "draft" / f"{KEY}.json").write_text("{not json")
    assert c.get("draft", KEY) is None
    c.put("draft", KEY, {"b": 2})
    assert c.get("draft", KEY) == {"b": 2}


@pytest.mark.parametrize("bad", ["", "../x", "a/b", "..", "A" * 64, "z" * 64, "ab", "a" * 65, "a\x00b", "a b"])
def test_R_13_bad_keys_are_rejected_and_nothing_is_written_outside(tmp_path, bad):
    root = tmp_path / "cache"
    c = DiskCache(root)
    with pytest.raises(ValueError):
        c.put("draft", bad, {"x": 1})
    with pytest.raises(ValueError):
        c.get("draft", bad)
    assert sorted(p.name for p in tmp_path.iterdir()) in ([], ["cache"])


@pytest.mark.parametrize("ns", ["", "../x", "a/b", "DRAFT", "x" * 40])
def test_R_13_bad_namespaces_are_rejected(tmp_path, ns):
    with pytest.raises(ValueError):
        DiskCache(tmp_path).put(ns, KEY, {})


def test_R_13_unserializable_value_leaves_no_file(tmp_path):
    c = DiskCache(tmp_path)
    with pytest.raises(TypeError):
        c.put("draft", KEY, {"x": object()})
    assert not list(tmp_path.rglob("*.json")) and not list(tmp_path.rglob("*.tmp"))


def test_R_13_writes_leave_no_temp_files(tmp_path):
    c = DiskCache(tmp_path)
    c.put("draft", KEY, {"a": 1})
    assert [p.name for p in (tmp_path / "draft").iterdir()] == [f"{KEY}.json"]


def test_R_13_sha_is_stable_and_order_sensitive_to_content():
    assert sha({"a": 1, "b": 2}) == sha({"b": 2, "a": 1}) and len(sha("x")) == 64
    assert sha("a", "b") != sha("b", "a") and sha({"a": 1}) != sha({"a": 2})


# ---- CachingFigmaClient ----

def _client():
    c = canvas("0:1", "P", [frame("1:1", "S", [text("t", "hello")])])
    return client_for(c, version="v1")


def scan_with(inner, cache):
    cc = CachingFigmaClient(inner, cache)
    return Scout(cc).scan("FILEKEY"), cc


def test_R_13_second_scan_of_an_unchanged_file_skips_the_nodes_call(tmp_path):
    cache, inner = DiskCache(tmp_path), _client()
    first, c1 = scan_with(inner, cache)
    second, c2 = scan_with(inner, cache)
    assert first == second
    assert inner.calls == {"get_file_info": 2, "get_nodes": 1}     # info is always fetched (it carries the version)
    assert (c1.hits, c1.misses, c2.hits, c2.misses) == (0, 1, 1, 0)


def test_R_13_new_file_version_is_a_miss(tmp_path):
    cache = DiskCache(tmp_path)
    inner = _client()
    scan_with(inner, cache)
    inner.version = "v2"
    _, cc = scan_with(inner, cache)
    assert inner.calls["get_nodes"] == 2 and cc.misses == 1


def test_R_13_different_files_and_ids_do_not_collide(tmp_path):
    cache, inner = DiskCache(tmp_path), _client()
    cc = CachingFigmaClient(inner, cache)
    cc.get_file_info("FILE_ONE_X")
    cc.get_nodes("FILE_ONE_X", ["0:1"])
    cc.get_file_info("FILE_TWO_X")
    cc.get_nodes("FILE_TWO_X", ["0:1"])
    assert inner.calls["get_nodes"] == 2


def test_R_13_id_order_does_not_matter(tmp_path):
    cache = DiskCache(tmp_path)
    inner = FakeFigmaClient(pages=[("0:1", "P"), ("0:2", "Q")], nodes={"0:1": canvas("0:1", "P"), "0:2": canvas("0:2", "Q")})
    cc = CachingFigmaClient(inner, cache)
    cc.get_file_info("FILEKEY1")
    cc.get_nodes("FILEKEY1", ["0:1", "0:2"])
    cc.get_nodes("FILEKEY1", ["0:2", "0:1"])
    assert inner.calls["get_nodes"] == 1


def test_R_13_errors_are_never_cached(tmp_path):
    cache, inner = DiskCache(tmp_path), _client()
    cc = CachingFigmaClient(inner, cache)
    cc.get_file_info("FILEKEY1")
    inner.error = FigmaError("boom", 500)
    with pytest.raises(FigmaError):
        cc.get_nodes("FILEKEY1", ["0:1"])
    inner.error = None
    assert cc.get_nodes("FILEKEY1", ["0:1"])["nodes"]["0:1"]["document"]["name"] == "P"


def test_R_13_corrupt_or_wrong_shaped_entry_falls_back_to_the_real_call(tmp_path):
    cache, inner = DiskCache(tmp_path), _client()
    scan_with(inner, cache)
    for f in tmp_path.rglob("*.json"):
        f.write_text(json.dumps(["not", "a", "nodes", "dict"]))
    result, _ = scan_with(inner, cache)
    assert result.screens and inner.calls["get_nodes"] == 2


def test_R_13_without_a_known_version_nothing_is_cached(tmp_path):
    cache, inner = DiskCache(tmp_path), _client()
    inner.nodes_version = False                                    # neither a prior file-info call nor a version in the response
    cc = CachingFigmaClient(inner, cache)
    cc.get_nodes("FILEKEY1", ["0:1"])
    cc.get_nodes("FILEKEY1", ["0:1"])
    assert inner.calls["get_nodes"] == 2 and not list(tmp_path.rglob("*.json"))


def test_R_13_recorded_file_roundtrips_through_the_cache(tmp_path):
    fx = load_fixture()
    cache = DiskCache(tmp_path)
    a, _ = scan_with(FakeFigmaClient.from_fixture(fx), cache)
    b, cc = scan_with(FakeFigmaClient.from_fixture(fx), cache)
    assert a == b and cc.hits == 1


# ---- stale-if-error and offline (R-35) ----

from d2b.figma import FigmaUnavailable  # noqa: E402


def _warm(tmp_path):
    cache, inner = DiskCache(tmp_path), _client()
    first, _ = scan_with(inner, cache)
    return cache, inner, first


def test_R_35_outage_serves_the_last_cached_design_and_flags_it_stale(tmp_path):
    cache, inner, first = _warm(tmp_path)
    inner.error = FigmaUnavailable("Figma rate limit: server asked to retry after 48233s", 429)
    nodes_calls = inner.calls["get_nodes"]
    again, cc = scan_with(inner, cache)
    assert again == first and cc.stale is True and cc.stale_version == "v1" and cc.offline is False
    assert inner.calls["get_nodes"] == nodes_calls                 # nodes served from cache, not requested


def test_R_35_outage_with_a_newer_upstream_version_still_serves_the_last_known_one(tmp_path):
    cache, inner, first = _warm(tmp_path)
    inner.version, inner.error = "v2", FigmaUnavailable("down", 503)
    again, cc = scan_with(inner, cache)
    assert again == first and cc.stale_version == "v1"


def test_R_35_outage_with_nothing_cached_raises_the_original_error(tmp_path):
    inner = _client()
    inner.error = FigmaUnavailable("down", 503)
    with pytest.raises(FigmaUnavailable, match="down"):
        scan_with(inner, DiskCache(tmp_path))


@pytest.mark.parametrize("error", [FigmaError("token rejected", 403), FigmaError("not found", 404),
                                   FigmaError("unsupported", 400), FigmaError("bad key")])
def test_R_35_permanent_errors_are_never_masked_by_the_cache(tmp_path, error):
    cache, inner, _ = _warm(tmp_path)
    inner.error = error
    with pytest.raises(FigmaError) as exc:
        scan_with(inner, cache)
    assert exc.value is error


def test_R_35_info_ok_but_nodes_unavailable_falls_back_to_the_last_cached_nodes(tmp_path):
    cache, inner, first = _warm(tmp_path)

    class NodesDown(FakeFigmaClient):
        def get_nodes(self, file_key, ids):
            raise FigmaUnavailable("nodes endpoint rate limited", 429)

    down = NodesDown(version="v2", pages=[("0:1", "P")], nodes=inner.nodes)
    again, cc = scan_with(down, cache)
    assert again.screens == first.screens and again.version == "v2"      # fresh info, cached nodes
    assert cc.stale is True and cc.stale_version == "v1"                 # and the stale copy's version is reported


def test_R_35_nodes_never_cached_for_those_ids_cannot_be_faked(tmp_path):
    cache, inner, _ = _warm(tmp_path)
    inner.error = FigmaUnavailable("down", 503)
    cc = CachingFigmaClient(inner, cache)
    cc.get_file_info("FILEKEY")
    with pytest.raises(FigmaUnavailable):
        cc.get_nodes("FILEKEY", ["9:9"])


def test_R_35_corrupt_latest_entries_are_treated_as_missing(tmp_path):
    cache, inner, _ = _warm(tmp_path)
    for f in tmp_path.rglob("*.json"):
        f.write_text('"garbage"')
    inner.error = FigmaUnavailable("down", 503)
    with pytest.raises(FigmaUnavailable):
        scan_with(inner, cache)


def test_R_35_offline_mode_never_contacts_figma(tmp_path):
    cache, inner, first = _warm(tmp_path)
    before = dict(inner.calls)
    cc = CachingFigmaClient(inner, cache, offline=True)
    assert Scout(cc).scan("FILEKEY") == first
    assert inner.calls == before and cc.offline is True and cc.stale is True and cc.stale_version == "v1"


def test_R_35_offline_mode_without_a_cached_copy_says_what_to_do(tmp_path):
    inner = _client()
    cc = CachingFigmaClient(inner, DiskCache(tmp_path), offline=True)
    with pytest.raises(FigmaError, match="offline"):
        Scout(cc).scan("FILEKEY")
    assert inner.calls == {"get_file_info": 0, "get_nodes": 0}


def test_R_35_a_healthy_run_is_not_stale(tmp_path):
    _, cc = scan_with(_client(), DiskCache(tmp_path))
    assert cc.stale is False and cc.stale_version is None


# ---- R-42: node-first scan through the cache ----

def _blocked_info():
    inner = _client()
    inner.info_error = FigmaUnavailable("Figma rate limit (file info): server asked to retry after 357392s", 429)
    return inner


def scan_node(inner, cache, **kw):
    cc = CachingFigmaClient(inner, cache, **kw)
    return Scout(cc).scan("FILEKEY", "0:1"), cc


def test_R_42_node_scan_works_while_the_file_info_endpoint_is_blocked_and_is_not_stale(tmp_path):
    inner = _blocked_info()
    result, cc = scan_node(inner, DiskCache(tmp_path))
    assert [s.id for s in result.screens] == ["1:1"] and result.version == "v1"
    assert inner.calls == {"get_file_info": 0, "get_nodes": 1}
    assert cc.stale is False and (cc.hits, cc.misses) == (0, 1)


def test_R_42_node_scan_outage_serves_the_last_cached_copy_and_flags_it_stale(tmp_path):
    cache, inner = DiskCache(tmp_path), _client()
    first, _ = scan_node(inner, cache)
    inner.error = FigmaUnavailable("down", 503)
    again, cc = scan_node(inner, cache)
    assert again == first and cc.stale is True and cc.stale_version == "v1"


def test_R_42_node_scan_outage_with_nothing_cached_raises_the_original_error(tmp_path):
    inner = _client()
    inner.error = FigmaUnavailable("down", 503)
    with pytest.raises(FigmaUnavailable, match="down"):
        scan_node(inner, DiskCache(tmp_path))


def test_R_42_node_scan_never_masks_permanent_errors_with_the_cache(tmp_path):
    cache, inner = DiskCache(tmp_path), _client()
    scan_node(inner, cache)
    inner.error = FigmaError("Figma token has expired (HTTP 403)", 403)
    with pytest.raises(FigmaError, match="expired"):
        scan_node(inner, cache)


def test_R_42_offline_node_scan_uses_only_the_cached_copy(tmp_path):
    cache, inner = DiskCache(tmp_path), _client()
    first, _ = scan_node(inner, cache)
    before = dict(inner.calls)
    again, cc = scan_node(inner, cache, offline=True)
    assert again == first and inner.calls == before and cc.offline and cc.stale and cc.stale_version == "v1"


def test_R_42_offline_node_scan_without_a_cached_copy_says_what_to_do(tmp_path):
    inner = _client()
    with pytest.raises(FigmaError, match="offline"):
        scan_node(inner, DiskCache(tmp_path), offline=True)
    assert inner.calls == {"get_file_info": 0, "get_nodes": 0}


def test_R_42_a_changed_node_is_refetched_and_the_new_version_wins(tmp_path):
    cache, inner = DiskCache(tmp_path), _client()
    scan_node(inner, cache)
    inner.version = "v2"
    inner.nodes["0:1"] = canvas("0:1", "P", [frame("1:1", "S", [text("t", "changed")])])
    result, cc = scan_node(inner, cache)
    assert result.version == "v2" and result.screens[0].texts == ["changed"] and cc.stale is False
