"""Figma reference parsing (R-33). Written before the implementation."""
import pytest

from d2b.refs import RefError, parse_figma_ref

KEY = "zfkISUpUXWJ0c0BGwW6owZ"


def test_R_33_raw_key_is_accepted():
    assert parse_figma_ref(KEY) == (KEY, None)
    assert parse_figma_ref(f"  {KEY}\n") == (KEY, None)


@pytest.mark.parametrize("url,node", [
    (f"https://www.figma.com/design/{KEY}/Untitled?node-id=2-2&p=f&t=abc", "2:2"),
    (f"https://www.figma.com/design/{KEY}/Untitled?node-id=2%3A2", "2:2"),
    (f"https://figma.com/design/{KEY}/Untitled?node-id=12-345", "12:345"),
    (f"https://www.figma.com/file/{KEY}/Old-style", None),
    (f"https://www.figma.com/design/{KEY}", None),
    (f"https://www.figma.com/design/{KEY}/?m=auto", None),
])
def test_R_33_design_urls_yield_key_and_normalized_node(url, node):
    assert parse_figma_ref(url) == (KEY, node)


def test_R_33_branch_urls_use_the_branch_key():
    assert parse_figma_ref(f"https://www.figma.com/design/{KEY}/branch/BRANCHKEY123/Name") == ("BRANCHKEY123", None)


@pytest.mark.parametrize("url,hint", [
    (f"https://www.figma.com/make/{KEY}/Collections-App?p=f", "Make"),
    (f"https://www.figma.com/board/{KEY}/Jam", "FigJam"),
    (f"https://www.figma.com/slides/{KEY}/Deck", "Slides"),
])
def test_R_33_unsupported_file_types_say_what_to_do(url, hint):
    with pytest.raises(RefError, match=hint):
        parse_figma_ref(url)


@pytest.mark.parametrize("bad", [
    "", "   ", "short", "has space in it", "a/b/c/d/e/f/g/h", "../../etc/passwd", "k" * 200,
    f"http://www.figma.com/design/{KEY}",                       # not https
    f"https://figma.com.evil.example/design/{KEY}",             # look-alike host
    f"https://evil.example/design/{KEY}",
    f"https://www.figma.com@evil.example/design/{KEY}",         # userinfo trick
    f"https://user:pw@www.figma.com/design/{KEY}",
    f"https://www.figma.com:8443/design/{KEY}",
    f"javascript:alert('{KEY}')",
    f"ftp://www.figma.com/design/{KEY}",
    f"https://www.figma.com/design/",
    f"https://www.figma.com/community/file/{KEY}",
    f"https://www.figma.com/design/{KEY}/x?node-id=../../etc",
    f"https://www.figma.com/design/{KEY}/x?node-id=2-2%26depth%3D9",
    f"https://www.figma.com/design/bad$key/x",
])
def test_R_33_everything_else_is_rejected(bad):
    with pytest.raises(RefError):
        parse_figma_ref(bad)


def test_R_33_non_string_input_is_rejected():
    for bad in (None, 5, ["x"]):
        with pytest.raises(RefError):
            parse_figma_ref(bad)
