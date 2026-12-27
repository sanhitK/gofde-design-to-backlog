"""Config loading and secret redaction (R-32, R-17). Written before the implementation."""
import os

import pytest

from d2b.config import ConfigError, Settings, load_settings, parse_env_text, permission_warning, redact

FIGMA = "figd_SUPER_SECRET_FIGMA_TOKEN_123456"
GITHUB = "github_pat_11AAAAAAA0abcdefghijklmnopqrstuvwxyz0123456789"


def write_env(tmp_path, text, mode=0o600):
    p = tmp_path / ".env"
    p.write_text(text)
    os.chmod(p, mode)
    return p


FULL = f"figma_pat = {FIGMA}\ngithub_pat = {GITHUB}\nrepo_name = my-repo\n"


# ---- parsing ----

def test_R_32_parses_spaces_quotes_comments_blanks_and_crlf():
    text = f'# comment\r\n\r\nfigma_pat = "{FIGMA}"\r\ngithub_pat={GITHUB}\r\n  repo_name  =  \'my-repo\'  \r\n'
    assert parse_env_text(text) == {"figma_pat": FIGMA, "github_pat": GITHUB, "repo_name": "my-repo"}


def test_R_32_value_containing_equals_is_preserved_and_garbage_lines_are_ignored():
    got = parse_env_text("token = a=b==c\nnot a pair\n= nokey\n#x=1\n")
    assert got == {"token": "a=b==c"}


def test_R_32_bom_is_tolerated():
    assert parse_env_text("﻿figma_pat = abc\n") == {"figma_pat": "abc"}


# ---- loading ----

def test_R_32_loads_all_three_values(tmp_path):
    s = load_settings(write_env(tmp_path, FULL), {})
    assert (s.figma_pat, s.github_pat, s.repo_name) == (FIGMA, GITHUB, "my-repo")
    assert set(s.secrets()) == {FIGMA, GITHUB}


def test_R_32_environment_overrides_the_file_in_either_case(tmp_path):
    p = write_env(tmp_path, FULL)
    assert load_settings(p, {"FIGMA_PAT": "from-env-upper"}).figma_pat == "from-env-upper"
    assert load_settings(p, {"github_pat": "from-env-lower"}).github_pat == "from-env-lower"


def test_R_32_works_with_environment_only_and_no_file(tmp_path):
    env = {"FIGMA_PAT": "f" * 12, "GITHUB_PAT": "g" * 12, "REPO_NAME": "r"}
    assert load_settings(tmp_path / "missing.env", env).repo_name == "r"


def test_R_32_missing_keys_are_named_but_values_never_shown(tmp_path):
    p = write_env(tmp_path, f"figma_pat = {FIGMA}\n")
    with pytest.raises(ConfigError) as exc:
        load_settings(p, {})
    msg = str(exc.value)
    assert "github_pat" in msg and "repo_name" in msg and FIGMA not in msg


def test_R_32_empty_values_count_as_missing(tmp_path):
    with pytest.raises(ConfigError, match="repo_name"):
        load_settings(write_env(tmp_path, f"figma_pat = {FIGMA}\ngithub_pat = {GITHUB}\nrepo_name =\n"), {})


def test_R_32_settings_repr_and_str_hide_secrets():
    s = Settings(FIGMA, GITHUB, "my-repo")
    for text in (repr(s), str(s), f"{s}", f"{s!r}"):
        assert FIGMA not in text and GITHUB not in text and "my-repo" in text


def test_R_32_permissive_env_file_produces_a_warning_and_strict_one_does_not(tmp_path):
    assert "readable" in permission_warning(write_env(tmp_path, FULL, 0o644))
    assert permission_warning(write_env(tmp_path, FULL, 0o600)) is None
    assert permission_warning(tmp_path / "nope.env") is None


# ---- redaction (R-17) ----

def test_R_17_known_secrets_are_replaced_everywhere_they_occur():
    out = redact(f"a {FIGMA} b {FIGMA} c {GITHUB}", [FIGMA, GITHUB])
    assert FIGMA not in out and GITHUB not in out and out.count("<hidden>") == 3


@pytest.mark.parametrize("unknown", [
    "ghp_" + "A" * 36, "github_pat_" + "B" * 40, "gho_" + "C" * 36, "figd_" + "D" * 30,
])
def test_R_17_token_shaped_strings_are_removed_even_when_unknown(unknown):
    assert unknown not in redact(f"error with {unknown} in it", [])


def test_R_17_short_or_empty_secrets_do_not_wreck_the_text():
    assert redact("hello world", ["", "ab", None]) == "hello world"


def test_R_17_redact_leaves_ordinary_text_alone():
    s = "GitHub returned HTTP 502 on a write; rerun to resume"
    assert redact(s, [FIGMA]) == s
