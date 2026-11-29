"""Dil düzeltimi: anlam koruması, lint, sözlük, copyedit aşaması, rol yetkileri."""

import asyncio
import json

import pytest

from makale import checks, orchestrator, tools
from makale.db import connect, set_meta, tx
from makale.server import build_server

TEXT = ("Uyku süresi ile akademik başarı arasında pozitif bir ilişki bulunmuştur [N-0001]. "
        "Katılımcıların %34'ünde iyileşme gözlenmiştir [N-0002]. "
        "Bu bulgu, uykunun önemli olabileceğine işaret etmektedir.")


@pytest.fixture
def con(tmp_path):
    c = connect(tmp_path / "t.db")
    tools.bind(c, "admin")
    tools.set_outline([{"id": "1", "title": "Giriş"}, {"id": "2", "title": "Bulgular"}])
    tools.write_section("1", TEXT, expected_version=0)
    tools.bind(c, "copyeditor")
    return c


def patch(old, new, v=1, sid="1"):
    return tools.copyedit_patch(sid, [{"old": old, "new": new}], expected_version=v)


# ───────────── Korumalı yama ─────────────

def test_pure_language_edit_is_applied(con):
    out = patch("arasında pozitif bir ilişki bulunmuştur", "arasında olumlu yönde bir ilişki saptanmıştır")
    assert out == "ok v2: 1 yama"
    assert "olumlu yönde" in json.loads(tools.get_section("1"))["text"]


@pytest.mark.parametrize("old,new,what", [
    ("bulunmuştur [N-0001].", "bulunmuştur [N-0003].", "atıflar"),
    ("bulunmuştur [N-0001].", "bulunmuştur.", "atıflar"),
    ("%34'ünde", "%43'ünde", "sayılar"),
    ("%34'ünde", "üçte birinde", "sayılar"),
])
def test_protected_elements_cannot_change(con, old, new, what):
    with pytest.raises(ValueError, match=what):
        patch(old, new)
    assert json.loads(tools.get_section("1"))["version"] == 1  # hiçbir şey uygulanmadı


def test_decimal_and_percent_style_changes_are_allowed(con):
    tools.bind(con, "admin")
    tools.write_section("2", "Etki büyüklüğü 0.42 ve oran 12% idi [N-0001].", expected_version=0)
    tools.bind(con, "copyeditor")
    assert patch("0.42 ve oran 12%", "0,42 ve oran %12", sid="2").startswith("ok")


def test_quote_and_needs_source_are_protected(con):
    tools.bind(con, "admin")
    tools.write_section("2", "Yazarlar “belirgin bir artış” bildirir [N-0001]. Alan büyüyor [KAYNAK GEREKLİ].",
                        expected_version=0)
    tools.bind(con, "copyeditor")
    with pytest.raises(ValueError, match="alıntılar"):
        patch("“belirgin bir artış”", "“kayda değer bir artış”", sid="2")
    with pytest.raises(ValueError, match="KAYNAK GEREKLİ"):
        patch("Alan büyüyor [KAYNAK GEREKLİ].", "Alan büyüyor.", sid="2")


def test_one_bad_patch_blocks_all(con):
    with pytest.raises(ValueError, match="Yama 1"):
        tools.copyedit_patch("1", [
            {"old": "pozitif bir ilişki", "new": "olumlu bir ilişki"},
            {"old": "%34'ünde", "new": "%35'inde"},
        ], expected_version=1)
    assert "pozitif bir ilişki" in json.loads(tools.get_section("1"))["text"]


def test_meaning_change_is_applied_but_flagged_for_human(con):
    out = patch("uykunun önemli olabileceğine işaret etmektedir", "uykunun önemli olduğunu kanıtlamaktadır")
    assert "anlam riski kaydı: C-1" in out
    issues = tools.list_issues("anlam_riski")
    assert "C-1 [1]" in issues and "kesinlik 0→1" in issues and "temkin" in issues
    # Anlam riski yazara revizyon görevi olarak GİTMEZ (insan kontrol eder)
    assert orchestrator.plan_stage(con, "revise") == []


def test_causal_upgrade_is_flagged():
    assert any(c.startswith("nedensellik") for c in checks.meaning_changes(
        "uyku ile başarı ilişkilidir", "uyku başarıya neden olur"))


# ───────────── Lint ve sözlük ─────────────

def test_glossary_variant_with_turkish_suffix(con):
    tools.bind(con, "admin")
    tools.set_glossary_term("örneklem", ["örnek grub"], "APA Türkçe karşılığı")
    tools.write_section("2", "Örnek grubunda 120 kişi vardı [N-0001].", expected_version=0)
    assert "örneklem ← örnek grub  (APA Türkçe karşılığı)" in tools.get_glossary()
    out = tools.lint_section("2")
    assert "terim" in out and "'örnek grub' 1 kez" in out and "'örneklem'" in out


def test_abbreviation_must_be_defined_on_first_use_across_sections(con):
    tools.bind(con, "admin")
    tools.write_section("1", "Beden Kitle İndeksi (BKİ) ölçülmüştür [N-0001].", expected_version=1)
    tools.write_section("2", "BKİ ile uyku ilişkilidir [N-0001]. DSÖ önerileri incelenmiştir [N-0002].",
                        expected_version=0)
    out = tools.lint_section()
    assert "'BKİ'" not in out          # 1. bölümde tanımlandı
    assert "[2] warning/kısaltma: 'DSÖ'" in out


def test_mixed_number_formats_and_spacing(con):
    tools.bind(con, "admin")
    tools.write_section("2", "Oran %12,5 idi [N-0001]. Diğer oran 13.5% idi  [N-0002] .", expected_version=0)
    out = tools.lint_section()
    assert "ondalık ayırıcı karışık" in out and "yüzde biçimi karışık" in out
    assert "çift boşluk: 1" in out and "noktalama öncesi boşluk: 1" in out


# ───────────── Aşama ve roller ─────────────

def test_copyedit_stage_requires_acceptance(con):
    tools.bind(con, "admin")
    msg = orchestrator.run_stage(con, "copyedit", dry_run=True)
    assert "kabul" in msg[0] and "--force" in msg[0]
    assert orchestrator.run_stage(con, "copyedit", dry_run=True, force=True)[0].startswith("[dry-run] copyeditor")
    tools.bind(con, "editor")
    tools.submit_decision("kabul", "Dil düzeltimine geçilebilir.")
    jobs = orchestrator.plan_stage(con, "copyedit")
    assert orchestrator.copyedit_allowed(con) and [j.payload for j in jobs] == ["1"]  # boş bölüm ve olmayan özet atlanır
    with tx(con):
        set_meta(con, "abstract", "Özet metni.")
    assert [j.payload for j in orchestrator.plan_stage(con, "copyedit")] == ["1", "abstract"]


def test_copyeditor_cannot_rewrite_or_touch_sources(tmp_path):
    server = build_server("copyeditor", str(tmp_path / "r.db"))
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert "copyedit_patch" in names and "lint_section" in names
    assert not names & {"write_section", "apply_patch", "add_note", "search_notes", "get_reviews"}


def test_language_edit_keeps_abstract_highlights_and_cover_current(con):
    from makale.db import set_meta, tx
    with tx(con):  # özet, öne çıkanlar ve kapak mektubu gövdenin bu hâlinden yazılmış olsun
        for k in ("abstract", "highlights", "cover_letter"):
            set_meta(con, k, '["x"]' if k == "highlights" else "x")
        for k in ("abstract_basis", "highlights_basis", "cover_letter_basis"):
            set_meta(con, k, tools._body_hash())
    patch("arasında pozitif bir ilişki bulunmuştur", "arasında olumlu yönde bir ilişki saptanmıştır")
    assert tools.abstract_status() == "güncel"
    assert tools.highlights_status() == "güncel"
    from makale.db import get_meta
    assert get_meta(con, "cover_letter_basis") == tools._body_hash()
