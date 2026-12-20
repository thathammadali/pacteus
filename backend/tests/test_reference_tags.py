"""Reply tags such as `Rule > X` must point at something that really exists this turn."""
from app.agent.runtime.orchestrator import _prune_reference_tags

REFS = ["`Core > Health` score=+0.10 state=ok — fine", "`Rule > No Doomscrolling` block"]


def test_invented_trailing_tag_is_dropped():
    txt = "Are there areas you want to improve? Perhaps I can suggest resources. `Rule > No Music`"
    assert _prune_reference_tags(txt, REFS) == "Are there areas you want to improve? Perhaps I can suggest resources."


def test_invented_tag_mid_sentence_becomes_plain_text():
    assert _prune_reference_tags("Your `Rule > No Music` helps.", REFS) == "Your No Music helps."


def test_real_tags_are_kept_case_insensitively():
    assert _prune_reference_tags("Sleep affects `Core > health` today.", REFS) == "Sleep affects `Core > health` today."


def test_stray_real_tag_after_the_last_sentence_is_dropped():
    assert _prune_reference_tags("You did well today. `Core > Health`", REFS) == "You did well today."


def test_references_off_means_no_tags_at_all():
    assert _prune_reference_tags("Keep going `Rule > No Music`", []) == "Keep going"
