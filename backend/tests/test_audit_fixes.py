"""Regression tests for defects found in the platform audit (fast, no sleeps)."""

from __future__ import annotations

import io
import re
import zipfile

import pytest
import regex

from argus.cache.store import Cache, MemoryBackend
from argus.knowledge.text import STOPWORDS, tokenize
from argus.skills.package import SkillError, load_zip, parse_skill_md
from argus.tools.code import _scan


def test_skill_frontmatter_refuses_alias_bombs():
    bomb = (
        "---\nname: x\n"
        'a: &a ["lol","lol","lol","lol","lol","lol","lol","lol","lol"]\n'
        "b: &b [*a,*a,*a,*a,*a,*a,*a,*a,*a]\n"
        "c: &c [*b,*b,*b,*b,*b,*b,*b,*b,*b]\n"
        "description: *c\n---\nbody"
    )
    with pytest.raises(SkillError, match="anchors and aliases"):
        parse_skill_md(bomb)


def test_skill_frontmatter_scalars_must_be_text():
    with pytest.raises(SkillError, match="description must be text"):
        parse_skill_md("---\nname: ok\ndescription: [a, b]\n---\nbody")
    with pytest.raises(SkillError, match="metadata is too large"):
        parse_skill_md("---\nname: ok\ndescription: d\nmetadata:\n  k: " + "x" * 20_000 + "\n---\nbody")
    assert parse_skill_md("---\nname: ok\ndescription: d\nversion: 2\n---\nbody").version == "2"


def test_skill_zip_with_only_macos_metadata_is_a_clean_error():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("__MACOSX/SKILL.md", "binary junk")
    with pytest.raises(SkillError, match=r"must contain SKILL\.md"):
        load_zip(buf.getvalue())


def test_tokenizer_handles_every_script_and_keeps_ascii_identical():
    assert tokenize("Café in Москва") == ["café", "caf", "москва"]
    assert tokenize("東京大学") == ["東京", "京大", "大学"]
    legacy = re.compile(r"[a-z0-9]+")
    for text in ("foo_bar Baz-9 a I x", "The QUICK brown fox, 42 jumps!", "e.g. v1.2.3"):
        old = [t for t in legacy.findall(text.lower()) if t not in STOPWORDS and (len(t) > 1 or t.isdigit())]
        assert tokenize(text) == old


def test_fs_search_scan_gives_up_on_catastrophic_patterns():
    # A spent budget stops the scan before any regex work, so no wall-clock waiting is involved.
    with pytest.raises(TimeoutError):
        _scan(regex.compile("a"), {"x.txt": "a"}, 10, 0.0)
    hits, more = _scan(regex.compile("needle"), {"x.txt": "hay\nneedle\nneedle"}, 1, 1.0)
    assert hits == ["x.txt:2: needle"] and more


async def test_take_is_single_use():
    cache = Cache(MemoryBackend())
    await cache.set("k", {"v": 1})
    assert await cache.take("k") == {"v": 1}
    assert await cache.take("k") is None
