from apps.insurance_claims.data import load_fixture_data
from apps.insurance_claims.guidance import (
    alternative_guidance,
    build_guidance,
    fill_template,
    match_document_key,
)


def _claim(case_id: str):
    data = load_fixture_data()
    claim = data.repository_for("P9").get_claim(case_id)
    if claim is None:
        claim = data.repository_for("P12").get_claim(case_id)
    assert claim is not None
    return claim


def _guidelines():
    return load_fixture_data().guidelines


def test_document_name_mapping() -> None:
    keys = list(_guidelines().document_guidance)
    assert match_document_key("pathology report", keys) == "original pathology report"
    assert match_document_key("office note", keys) == "treating provider office note"
    assert match_document_key("repair estimate", keys) == "repair estimate"
    assert match_document_key("diagnosis report", keys) is None
    assert match_document_key("office provider note", keys) == "treating provider office note"


def test_word_boundaries_and_caller_words() -> None:
    guidelines = _guidelines()
    claim = _claim("CL-2048")
    more = build_guidance(claim, "Can you give me more information about the denial?", "denial_reason", None, [], guidelines)
    assert "file_format_requirements" not in [snippet.source for snippet in more]
    soon = build_guidance(
        claim,
        "How soon must the documents be submitted?",
        "documents_needed",
        None,
        [],
        guidelines,
        "How soon do I need to send them?",
    )
    assert soon[0].source == "default_guidance" or [snippet.source for snippet in soon][0] in {
        "default_guidance",
        "case_type:healthcare",
        "submission_timing",
    }
    sources = [snippet.source for snippet in soon]
    assert sources.index("submission_timing") < sources.index("processing_time_after_submission") if "processing_time_after_submission" in sources else "submission_timing" in sources
    photo = build_guidance(claim, "Is a photo of the report clear enough?", "documents_needed", None, [], guidelines)
    assert any(snippet.source == "file_format_requirements" for snippet in photo)
    receipt = build_guidance(claim, "How do I know you got it?", "submission_followup", None, [], guidelines)
    assert any(snippet.source == "receipt_confirmation" for snippet in receipt)
    upload = build_guidance(claim, "what's the upload link", "documents_needed", None, [], guidelines)
    assert any(snippet.source == "submission_method" for snippet in upload)


def test_phrase_fills_submission_template() -> None:
    snippets = build_guidance(
        _claim("CL-2048"),
        "How soon do I need to submit?",
        "documents_needed",
        None,
        [],
        _guidelines(),
    )
    texts = [snippet.text for snippet in snippets]
    assert "For claim CL-2048, please submit the pathology report and the office note within a week." in texts
    assert all("{" not in text for text in texts)


def test_topic_from_phrase_collects_every_match() -> None:
    snippets = build_guidance(
        _claim("CL-2048"),
        "How soon do I need to submit, and how long does it take?",
        "submission_followup",
        None,
        [],
        _guidelines(),
    )
    sources = [snippet.source for snippet in snippets]
    assert sources.index("submission_timing") < sources.index("processing_time_after_submission")


def test_requires_documents_skips_to_fallback() -> None:
    snippets = build_guidance(
        _claim("CL-2011"),
        "How long does processing take after I submit?",
        "submission_followup",
        None,
        [],
        _guidelines(),
    )
    sources = [snippet.source for snippet in snippets]
    assert "processing_time_after_submission" not in sources
    assert "claim_followup_fallback" in sources


def test_documents_intent_includes_defaults_and_mapped_docs() -> None:
    snippets = build_guidance(
        _claim("CL-3001"),
        "What should I send?",
        "documents_needed",
        None,
        [],
        _guidelines(),
    )
    blob = "\n".join(snippet.text for snippet in snippets)
    assert "Use the member portal" in blob
    assert "For medical claims" in blob
    assert "pathology report should include" not in blob


def test_followup_topic_hint_used_when_intent_matches() -> None:
    snippets = build_guidance(
        _claim("CL-2048"),
        "Can you help with the paperwork?",
        "documents_needed",
        "submission_method",
        [],
        _guidelines(),
    )
    assert any(snippet.source == "submission_method" for snippet in snippets)


def test_unknown_placeholder_drops_the_snippet() -> None:
    assert fill_template("See {not_a_real_field}.", {"case_id": "CL-2048"}) is None


def test_unavailable_office_note_uses_alternative() -> None:
    snippets = alternative_guidance(["office note"], "I can't get the office note", _guidelines())
    blob = "\n".join(snippet.text for snippet in snippets)
    assert "If you cannot get the full office note" in blob
    assert "human claims representative should review the file for manual options" not in blob


def test_exhausted_alternatives_include_human_review() -> None:
    snippets = alternative_guidance(
        ["office note"],
        "I can't get the office note and I tried everything",
        _guidelines(),
    )
    assert any(snippet.source == "human_review_after_document_alternatives_exhausted" for snippet in snippets)
