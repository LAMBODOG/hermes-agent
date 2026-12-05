"""SKILL.md body-byte ceiling (skills.skill_md_max_bytes).

The whole-file skill loader truncates SKILL.md past its ceiling and silently drops every rule
after the cut. The fleet curator (and every skill_manage writer) must therefore refuse a body
write that crosses it. Reproduces the 2026-12-05 ar-verify-findings case: a 59,820 B body
patched to 60,226 B, which is over the 60,000 B ceiling. New rules go to references/<topic>.md
with a one-line pointer in the body — that reroute must stay green.
"""

import json

import pytest

from tools.skill_manager_tool import _skill_md_ceiling_error, skill_manage

CEILING = 60_000
BEFORE = 59_820   # ledger run_b75b3e10: ar-verify-findings patched to this size
AFTER = 60_226    # ledger run_54aa9d2c: next patch landed here, over the ceiling
TAIL = "\n\n## Rule tail marker\n"  # makes a unique old_string for patches


@pytest.fixture(autouse=True)
def isolate_skills(tmp_path, monkeypatch):
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    monkeypatch.setattr("tools.skills_tool.SKILLS_DIR", skills_dir)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    # Byte ceiling on its default 60,000 unless a test overrides it. The tool imports the getter
    # by name, so patch it where the tool looks it up.
    monkeypatch.setattr("tools.skill_manager_tool.get_skill_md_max_bytes", lambda: CEILING)
    monkeypatch.setattr("tools.skill_manager_tool.is_skill_md_max_bytes_exempt", lambda name: False)
    return skills_dir


def _frontmatter(name: str = "ar-verify-findings") -> str:
    return f"---\nname: {name}\ndescription: Use when verifying AR findings.\n---\n"


def _body_of_bytes(total: int, name: str = "ar-verify-findings") -> str:
    """Content whose UTF-8 byte length is exactly ``total`` (ASCII filler + TAIL)."""
    fm = _frontmatter(name)
    pad = total - len(fm.encode("utf-8")) - len(TAIL.encode("utf-8"))
    assert pad >= 0, (total, len(fm) + len(TAIL))
    return fm + ("x" * pad) + TAIL


def _seed(name: str, total: int):
    content = _body_of_bytes(total, name)
    result = json.loads(skill_manage(action="create", name=name, content=content))
    assert result["success"] is True, result
    return content


class TestCeilingHelper:
    def test_under_ceiling_ok(self):
        assert _skill_md_ceiling_error("s", "a" * (CEILING - 1)) is None

    def test_at_ceiling_ok(self):
        assert _skill_md_ceiling_error("s", "a" * CEILING) is None

    def test_over_ceiling_refused_and_names_references_and_size(self):
        err = _skill_md_ceiling_error("s", "a" * (CEILING + 1))
        assert err is not None
        assert "references/" in err
        assert f"{CEILING + 1:,}" in err

    def test_bytes_not_chars(self):
        # 30,001 chars of a 3-byte char (U+20AC) = 90,003 UTF-8 bytes: under 100k chars, over the
        # 60k-byte ceiling. A char-based guard would let this through; the ceiling is bytes.
        content = "\u20ac" * 30_001  # 90,003 bytes, 30,001 chars
        assert len(content.encode("utf-8")) > CEILING
        assert len(content) < CEILING
        assert _skill_md_ceiling_error("s", content) is not None


class TestCuratorRepro:
    """The exact 2026-12-05 curator case: 59,820 B -> patch -> 60,226 B."""

    def test_patch_crossing_ceiling_is_refused(self, isolate_skills):
        _seed("ar-verify-findings", BEFORE)
        grew = AFTER - BEFORE  # 406 B of new rules
        result = json.loads(skill_manage(
            action="patch",
            name="ar-verify-findings",
            old_string="## Rule tail marker",
            new_string="## Rule tail marker" + ("y" * grew),
        ))
        assert result["success"] is False
        assert "ceiling" in result["error"].lower()
        assert "references/" in result["error"]
        # The file on disk is untouched: the refused write never landed.
        live = isolate_skills / "ar-verify-findings" / "SKILL.md"
        assert len(live.read_bytes()) == BEFORE

    def test_patch_under_ceiling_still_lands(self, isolate_skills):
        _seed("small-skill", 1000)
        result = json.loads(skill_manage(
            action="patch", name="small-skill",
            old_string="## Rule tail marker", new_string="## Rule tail marker\nmore"))
        assert result["success"] is True


class TestRerouteToReferences:
    """The fix path: overflow goes to references/<topic>.md, body keeps a one-line pointer."""

    def test_overflow_to_reference_and_pointer_patch(self, isolate_skills):
        _seed("ar-verify-findings", BEFORE)
        # 1) the big new rule goes to a reference file (no SKILL.md ceiling there)
        big_rule = "# Curator additions 2026-12-05\n\n" + ("rule\n" * 200)
        ref = json.loads(skill_manage(
            action="write_file", name="ar-verify-findings",
            file_path="references/curator-additions-2026-12-05.md", file_content=big_rule))
        assert ref["success"] is True, ref
        # 2) the body gets a one-line pointer instead of the inline rules
        pointer = "\nFull rule: references/curator-additions-2026-12-05.md."
        patched = json.loads(skill_manage(
            action="patch", name="ar-verify-findings",
            old_string="## Rule tail marker", new_string="## Rule tail marker" + pointer))
        assert patched["success"] is True, patched
        live = (isolate_skills / "ar-verify-findings" / "SKILL.md").read_text()
        assert "references/curator-additions-2026-12-05.md" in live
        assert len(live.encode("utf-8")) <= CEILING


class TestConfigKnobs:
    def test_exempt_skill_bypasses_ceiling(self, isolate_skills, monkeypatch):
        monkeypatch.setattr("tools.skill_manager_tool.is_skill_md_max_bytes_exempt",
                            lambda name: name == "big-class-skill")
        content = _body_of_bytes(CEILING + 500, "big-class-skill")
        result = json.loads(skill_manage(action="create", name="big-class-skill", content=content))
        assert result["success"] is True, result

    def test_zero_disables_ceiling(self, isolate_skills, monkeypatch):
        monkeypatch.setattr("tools.skill_manager_tool.get_skill_md_max_bytes", lambda: 0)
        content = _body_of_bytes(CEILING + 5000, "no-ceiling")
        result = json.loads(skill_manage(action="create", name="no-ceiling", content=content))
        assert result["success"] is True, result


class TestGetSkillMdMaxBytes:
    """skills.skill_md_max_bytes parsing in agent.skill_utils.get_skill_md_max_bytes."""

    def _getter(self, monkeypatch, value):
        from agent import skill_utils
        monkeypatch.setattr(skill_utils, "_skills_cfg_get",
                            lambda key: value if key == "skill_md_max_bytes" else None)
        return skill_utils.get_skill_md_max_bytes

    def test_default_when_unset(self, monkeypatch):
        assert self._getter(monkeypatch, None)() == CEILING

    def test_int_and_digit_string(self, monkeypatch):
        assert self._getter(monkeypatch, 55000)() == 55000
        assert self._getter(monkeypatch, "55000")() == 55000

    def test_zero_and_negative_disable(self, monkeypatch):
        assert self._getter(monkeypatch, 0)() == 0
        assert self._getter(monkeypatch, -5)() == 0
