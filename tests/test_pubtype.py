"""Tests for OMEGA publication-type resolution and XML term writing.

The eight ``type-*.xml`` files at the repository root are the fixtures that
define the canonical OMEGA terms.  They are read from the root because that is
where they were supplied; the smaller synthetic documents below cover the
client and resolver paths that the fixtures do not exercise.
"""

from pathlib import Path
from textwrap import dedent
from unittest.mock import MagicMock, patch

import pytest
from lxml import etree

from psir_enrich import (
    ArticleState,
    PUBLICATION_TYPES,
    OpenAlexClient,
    PubMedClient,
    WosStarterClient,
    consolidate_wos_scopus,
    guess_from_text,
    is_wos_meeting_abstract,
    map_pubmed_types,
    map_openalex_types,
    map_scopus_types,
    map_wos_types,
    publication_type_decided_by_wos,
    publication_type_is_canonical,
    resolve_publication_type,
    run_enrichment,
    survey_article,
)
from psir_enrich.enrich import (
    _capture_doc_types,
    _fetch_openalex_publication_types,
    _fetch_pubmed_publication_types,
    _has_pre_openalex_type,
)
from psir_enrich.core import NS_URI, _apply_publication_type
from psir_enrich.scopus_client import ScopusClient
from psir_enrich.wos_client import _flatten_doc_types


FIXTURE_DIR = Path(__file__).resolve().parent.parent

# fixture stem, OMEGA systemName, canonical English name, fixture already canonical?
FIXTURES = [
    ("type-abstract", "abstractExtended", "Abstract", True),
    ("type-article", "original", "Original article", False),  # trailing space
    ("type-case", "clinical", "Clinical case", True),
    ("type-editorial", "editorial", "Editorial", True),
    ("type-erratum", "errata", "Erratum", True),
    ("type-letter", "letter", "Letter", False),  # trailing space
    ("type-proceedings", "paper", "Proceedings Paper", True),
    ("type-review", "review_publication", "Review", True),
]


def _load_fixture(stem):
    tree = etree.parse(str(FIXTURE_DIR / f"{stem}.xml"))
    article = tree.getroot().find(f".//{{{NS_URI}}}article")
    assert article is not None
    return tree, article


def _signature(element, *, strip=False):
    """Structural signature ignoring formatting whitespace and element tails."""
    if element is None:
        return None
    text = element.text
    if text is not None:
        if not text.strip():
            text = None
        elif strip:
            text = text.strip()
    return (
        element.tag,
        tuple(sorted(element.attrib.items())),
        text,
        tuple(_signature(child, strip=strip) for child in element),
    )


# ---------------------------------------------------------------------------
# Canonical fixture terms and writer
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("stem,system_name,name_en,is_canonical", FIXTURES)
def test_fixture_publication_type_uses_canonical_term(
    stem, system_name, name_en, is_canonical
):
    _, article = _load_fixture(stem)
    pt = article.find("publicationType")
    assert pt is not None
    assert pt.findtext("systemName") == system_name
    # The diagnostic fixtures retain trailing spaces in two raw nameEN values.
    assert pt.findtext("nameEN").strip() == name_en
    assert publication_type_is_canonical(pt, system_name) is is_canonical


@pytest.mark.parametrize("stem,system_name,name_en,is_canonical", FIXTURES)
def test_builder_reproduces_fixture_term(stem, system_name, name_en, is_canonical):
    _, article = _load_fixture(stem)
    fixture_pt = article.find("publicationType")
    built = _build_publication_type_for_test(system_name)

    assert built.findtext("systemName") == system_name
    assert built.findtext("nameEN") == name_en
    assert built.findtext("nameEN") == built.findtext("nameEN").strip()
    # Compare with leaf names trimmed: the two fixture files deliberately keep
    # the raw PSIR spellings ("Original article " and "Letter ").
    assert _signature(built) == _signature(fixture_pt, strip=True)


def _build_publication_type_for_test(system_name):
    from psir_enrich.core import _build_publication_type

    return _build_publication_type(system_name)


def test_builder_term_shape_and_namespaces():
    built = _build_publication_type_for_test("original")

    assert built.tag == "publicationType"
    assert built.get("type") == "term"
    assert built.find("type") is None
    termtype = built.find(f"{{{NS_URI}}}termtype")
    assert termtype is not None
    assert built.find("termtype") is None
    assert termtype.get("type") == "termtype"
    assert termtype.findtext("code") == "publication_type"
    assert termtype.findtext("name") == "Rodzaj publikacji"
    assert termtype.findtext("nonRepeatableByDefault") == "false"
    assert built.findtext("id") == PUBLICATION_TYPES["original"]["id"]
    assert built.findtext("owner") == PUBLICATION_TYPES["original"]["owner"]
    assert built.findtext("affiliationowner") == PUBLICATION_TYPES["original"]["affiliationowner"]
    assert built.findtext("additionalCategory") == "not4Evaluation"
    assert built.findtext("notActive") == "false"


@pytest.mark.parametrize("system_name", list(PUBLICATION_TYPES))
def test_builder_output_is_canonical(system_name):
    assert publication_type_is_canonical(
        _build_publication_type_for_test(system_name), system_name
    )


def test_review_has_no_additional_category():
    built = _build_publication_type_for_test("review_publication")
    assert built.find("additionalCategory") is None


@pytest.mark.parametrize("stem,system_name,name_en,is_canonical", FIXTURES)
def test_survey_reads_fixture_publication_type(stem, system_name, name_en, is_canonical):
    _, article = _load_fixture(stem)
    state = survey_article(article)

    assert state.existing_publication_type_present is True
    assert state.existing_publication_type == system_name
    assert state.existing_publication_type_name_en == name_en
    assert state.existing_publication_type_correct is is_canonical


def test_writer_replaces_in_place_and_preserves_tail():
    _, article = _load_fixture("type-article")
    old = article.find("publicationType")
    old_tail = old.tail
    old_index = article.index(old)

    state = ArticleState(new_publication_type="letter")
    _apply_publication_type(article, state)

    new = article.find("publicationType")
    assert new is not old
    assert old.getparent() is None
    assert article.index(new) == old_index
    assert new.tail == old_tail
    assert new.findtext("systemName") == "letter"
    assert new.findtext("nameEN") == "Letter"
    assert len(article.findall("publicationType")) == 1


def test_writer_inserts_before_in_press_at_native_position():
    _, article = _load_fixture("type-article")
    old = article.find("publicationType")
    removed_index = article.index(old)
    article.remove(old)

    state = ArticleState(new_publication_type="original")
    _apply_publication_type(article, state)

    new = article.find("publicationType")
    in_press = article.find("inPress")
    assert new is not None
    assert in_press is not None
    assert article.index(new) == removed_index
    assert article.index(in_press) == removed_index + 1
    assert article.index(new.getnext()) == article.index(in_press)
    assert new.findtext("systemName") == "original"
    assert len(article.findall("publicationType")) == 1


def test_writer_does_nothing_without_a_new_target():
    _, article = _load_fixture("type-article")
    before = etree.tostring(article)
    state = ArticleState()
    _apply_publication_type(article, state)
    assert etree.tostring(article) == before


# ---------------------------------------------------------------------------
# Mapping and consolidation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        (["Journal Article"], "original"),
        (["Case Reports"], "clinical"),
        (["Clinical Case"], "clinical"),
        (["Review"], "review_publication"),
        (["Systematic Review"], "review_publication"),
        (["Meta-Analysis"], "review_publication"),
        (["Published Erratum"], "errata"),
        (["Correction"], "errata"),
        (["Letter"], "letter"),
        (["Comment"], "letter"),
        (["Editorial"], "editorial"),
        (["Meeting Abstract"], "abstractExtended"),
        (["Proceedings Paper"], "paper"),
        (["Journal Article", "Review"], "review_publication"),
        (["Journal Article", "Case Reports"], "clinical"),
        (["PubMed/MEDLINE"], None),
        ([], None),
    ],
)
def test_map_pubmed_types(raw, expected):
    assert map_pubmed_types(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        (["Article"], "original"),
        (["Review"], "review_publication"),
        (["Proceedings Paper"], "paper"),
        (["Meeting Abstract"], "abstractExtended"),
        (["Review", "Meeting Abstract"], "abstractExtended"),
        ("Meeting Abstract; Review", "abstractExtended"),
        (["Editorial Material"], "editorial"),
        (["Letter"], "letter"),
        (["Correction"], "errata"),
        (["Case Reports"], "clinical"),
        (["PubMed/MEDLINE", "Article"], "original"),
        (["Unknown"], None),
        ([], None),
    ],
)
def test_map_wos_types(raw, expected):
    assert map_wos_types(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        (["Article"], "original"),
        (["Article in Press"], "original"),
        (["Review"], "review_publication"),
        (["Short Survey"], "review_publication"),
        (["Conference Paper"], "paper"),
        (["Conference Review"], "review_publication"),
        (["Conference Abstract"], "abstractExtended"),
        (["Editorial"], "editorial"),
        (["Letter"], "letter"),
        (["Erratum"], "errata"),
        (["Case Report"], "clinical"),
        (["12"], None),
        (["Book Chapter"], None),
        ([], None),
    ],
)
def test_map_scopus_types(raw, expected):
    assert map_scopus_types(raw) == expected


@pytest.mark.parametrize(
    "wos,scopus,expected,source",
    [
        (["Article"], ["Review"], "review_publication", "wos+scopus"),
        (["Review"], ["Article"], "review_publication", "wos+scopus"),
        (["Article"], ["Article"], "original", "wos+scopus"),
        (["Review"], ["Review"], "review_publication", "wos+scopus"),
        (["Editorial Material"], ["Letter"], "letter", "wos+scopus"),
        (["Meeting Abstract"], ["Review"], "abstractExtended", "wos"),
        (["Review", "Meeting Abstract"], ["Review"], "abstractExtended", "wos"),
        ([], ["Letter"], "letter", "scopus"),
        (["Editorial Material"], [], "editorial", "wos"),
        (["Unknown"], ["Book Chapter"], None, None),
        ([], [], None, None),
    ],
)
def test_consolidate_wos_scopus(wos, scopus, expected, source):
    assert consolidate_wos_scopus(wos, scopus) == (expected, source)


# ---------------------------------------------------------------------------
# Text heuristics
# ---------------------------------------------------------------------------


def test_guess_prefers_abstract_over_title():
    assert guess_from_text(
        "This systematic review summarizes the evidence.",
        "A case report of an unusual presentation",
    ) == ("review_publication", "abstract")


def test_guess_uses_title_when_abstract_has_no_cue():
    assert guess_from_text("No classification cue here.", "A case report of an unusual presentation") == (
        "clinical",
        "title",
    )


def test_guess_does_not_misclassify_case_control_study():
    assert guess_from_text(
        "A case-control study of risk factors.",
        "Case-control study of risk factors",
    ) == ("original", "abstract")


def test_guess_empty_inputs():
    assert guess_from_text(None, None) == (None, None)
    assert guess_from_text("   ", "") == (None, None)


def test_guess_recognizes_leading_review_title():
    assert guess_from_text(
        "Immune checkpoint inhibitors have transformed cancer treatment.",
        "A review of cancer immunotherapy: immune checkpoint inhibitors",
    ) == ("review_publication", "title")


def test_guess_does_not_match_reviewer_or_verb_forms():
    assert guess_from_text(
        "Reviewing the evidence, we designed a prospective study.",
        "Reviewing outcomes in a prospective cohort",
    ) == ("original", "abstract")


@pytest.mark.parametrize(
    "abstract,title,keywords,expected",
    [
        (
            "Several quantities were examined.",
            "A study of measurement methods",
            "systematic review; meta-analysis",
            ("review_publication", "keywords"),
        ),
        (
            "Several quantities were examined.",
            "A study of measurement methods",
            ["case report", "rare disease"],
            ("clinical", "keywords"),
        ),
        (
            "Several quantities were examined.",
            "A study of measurement methods",
            "original article",
            ("original", "keywords"),
        ),
        (
            "Several quantities were examined.",
            "A study of measurement methods",
            "conference paper",
            ("paper", "keywords"),
        ),
        (
            "Several quantities were examined.",
            "A study of measurement methods",
            "Abstract",
            ("abstractExtended", "keywords"),
        ),
        (
            "Abstract: Several quantities were examined.",
            "A study of measurement methods",
            None,
            (None, None),
        ),
    ],
)
def test_guess_uses_keywords_without_misreading_abstract_heading(
    abstract, title, keywords, expected
):
    assert guess_from_text(abstract, title, keywords) == expected


@pytest.mark.parametrize(
    "abstract,title,expected",
    [
        # A narrative review whose subject is case reports is still a review.
        (
            "We review published case reports of the condition.",
            "A narrative review of published case reports",
            ("review_publication", "abstract"),
        ),
        (
            "No cue in the abstract.",
            "A narrative review of published case reports",
            ("review_publication", "title"),
        ),
        # A case report that includes a literature review remains a case report.
        (
            "We describe a rare case.",
            "A case report and review of the literature",
            ("clinical", "abstract"),
        ),
        # Unsupported "Editorial note" must not be inferred from wording.
        (
            "Editorial note.",
            "Editorial note",
            (None, None),
        ),
        (
            "No cue in the abstract.",
            "A case of an unusual presentation",
            ("clinical", "title"),
        ),
        (
            "No cue in the abstract.",
            "A case of a case-control study",
            ("original", "title"),
        ),
        # An N-of-cases review label alone remains deliberately ambiguous.
        (
            "No cue in the abstract.",
            "A review of 50 cases",
            (None, None),
        ),
    ],
)
def test_guess_handles_review_and_case_edges(abstract, title, expected):
    assert guess_from_text(abstract, title) == expected


@pytest.mark.parametrize(
    "abstract,title,expected",
    [
        (
            "Our study protocol was approved. We enrolled 50 patients.",
            "A randomized controlled trial of treatment X",
            ("original", "title"),
        ),
        (
            "This paper describes the trial protocol and results.",
            "Trial of treatment X",
            (None, None),
        ),
        (
            "This paper presents a study protocol.",
            "Protocol of treatment X",
            (None, None),
        ),
        (
            "Adherence to the study protocol in a randomized trial.",
            "A randomized controlled trial of treatment X",
            ("original", "abstract"),
        ),
        (
            "Study protocol for a randomized controlled trial.",
            None,
            (None, None),
        ),
        (
            "Trial protocol for a randomized controlled trial.",
            None,
            (None, None),
        ),
        (
            "The study protocol was approved. We enrolled 50 patients.",
            "A prospective cohort study of treatment X",
            ("original", "title"),
        ),
        (
            "Protocol deviations and outcomes in a cohort.",
            "A prospective cohort study of treatment X",
            ("original", "title"),
        ),
        (
            "Adherence to the study protocol.",
            "Study protocol adherence",
            (None, None),
        ),
    ],
)
def test_guess_handles_protocol_publications_and_references(
    abstract, title, expected
):
    assert guess_from_text(abstract, title) == expected


@pytest.mark.parametrize(
    "abstract,expected",
    [
        (
            "This paper provides a comprehensive review of treatment X.",
            ("review_publication", "abstract"),
        ),
        (
            "We surveyed the literature on treatment X.",
            ("review_publication", "abstract"),
        ),
        (
            "We summarize the literature on treatment X.",
            ("review_publication", "abstract"),
        ),
        (
            "We conducted a detailed review of treatment X.",
            ("review_publication", "abstract"),
        ),
        (
            "Experiments were performed with the new material.",
            ("original", "abstract"),
        ),
        (
            "Numerical simulations were conducted.",
            ("original", "abstract"),
        ),
        (
            "We included 120 patients and analyzed the outcomes.",
            ("original", "abstract"),
        ),
        (
            "Participants completed a survey.",
            ("original", "abstract"),
        ),
    ],
)
def test_guess_recognizes_additional_review_and_original_methods(
    abstract, expected
):
    assert guess_from_text(abstract, None) == expected


# ---------------------------------------------------------------------------
# Resolver precedence
# ---------------------------------------------------------------------------


def test_pubmed_is_authoritative_over_wos_scopus_and_text():
    state = ArticleState(
        title="A case report of an unusual presentation",
        new_abstractEN="This systematic review summarizes the evidence.",
        pubmed_types=["Journal Article", "Review"],
        wos_types=["Article"],
        scopus_types=["Letter"],
    )
    resolve_publication_type(state)

    assert state.publication_type_source == "pubmed"
    assert state.new_publication_type == "review_publication"
    assert state.actions == ["pubtype_insert:pubmed"]


def test_pubmed_case_report_beats_other_evidence():
    state = ArticleState(
        title="This systematic review is not the final word",
        pubmed_types=["Case Reports"],
        wos_types=["Review"],
        scopus_types=["Review"],
    )
    resolve_publication_type(state)

    assert state.new_publication_type == "clinical"
    assert state.publication_type_source == "pubmed"


def test_pubmed_journal_article_maps_to_original_and_remains_authoritative():
    state = ArticleState(
        pubmed_types=["Journal Article"],
        wos_types=["Review"],
        scopus_types=["Review"],
    )
    resolve_publication_type(state)

    assert state.new_publication_type == "original"
    assert state.publication_type_source == "pubmed"


def test_empty_pubmed_types_fall_through_to_wos_scopus():
    state = ArticleState(pubmed_types=[], wos_types=["Article"], scopus_types=["Review"])
    resolve_publication_type(state)

    assert state.new_publication_type == "review_publication"
    assert state.publication_type_source == "wos+scopus"


def test_wos_meeting_abstract_overrides_pubmed_scopus_and_existing():
    state = ArticleState(
        pubmed_types=["Journal Article", "Review"],
        wos_types=["Meeting Abstract", "Review"],
        scopus_types=["Case Report"],
        existing_publication_type="review_publication",
        existing_publication_type_name_en="Review",
        existing_publication_type_present=True,
        existing_publication_type_correct=True,
    )
    resolve_publication_type(state)

    assert state.publication_type_source == "wos"
    assert state.new_publication_type == "abstractExtended"
    assert state.actions == ["pubtype_replace:wos"]


def test_existing_abstract_confirmed_by_wos_needs_no_further_check():
    state = ArticleState(
        title="A case report of an unusual presentation",
        new_abstractEN="This systematic review summarizes the evidence.",
        pubmed_types=["Case Reports"],
        wos_types=["Abstract"],
        scopus_types=["Review"],
        existing_publication_type="abstractExtended",
        existing_publication_type_name_en="Abstract",
        existing_publication_type_present=True,
        existing_publication_type_correct=True,
    )
    resolve_publication_type(state)

    assert state.publication_type_source == "wos"
    assert state.new_publication_type is None
    assert state.actions == ["pubtype_keep:abstractExtended"]


def test_existing_abstract_does_not_short_circuit_wos_review():
    state = ArticleState(
        pubmed_types=["Case Reports"],
        wos_types=["Review"],
        existing_publication_type="abstractExtended",
        existing_publication_type_present=True,
        existing_publication_type_correct=True,
    )
    resolve_publication_type(state)

    assert state.publication_type_source == "pubmed"
    assert state.new_publication_type == "clinical"
    assert state.actions == ["pubtype_replace:pubmed"]


def test_publication_type_decided_by_wos_only_for_meeting_or_confirmed_abstract():
    meeting = ArticleState(wos_types=["Meeting Abstract"])
    confirmed = ArticleState(
        wos_types=["Abstract"],
        existing_publication_type="abstractExtended",
        existing_publication_type_present=True,
        existing_publication_type_correct=True,
    )
    other = ArticleState(
        wos_types=["Review"],
        existing_publication_type="abstractExtended",
        existing_publication_type_present=True,
        existing_publication_type_correct=True,
    )

    assert is_wos_meeting_abstract(["Review", "Meeting Abstract"])
    assert not is_wos_meeting_abstract(["Review"])
    assert publication_type_decided_by_wos(meeting)
    assert publication_type_decided_by_wos(confirmed)
    assert not publication_type_decided_by_wos(other)


def test_wos_scopus_used_before_text():
    state = ArticleState(
        title="A case report of an unusual presentation",
        wos_types=["Article"],
        scopus_types=["Review"],
    )
    resolve_publication_type(state)

    assert state.new_publication_type == "review_publication"
    assert state.publication_type_source == "wos+scopus"


def test_existing_type_is_preserved_before_text_guess():
    state = ArticleState(
        title="A case report of an unusual presentation",
        new_abstractEN="This systematic review summarizes the evidence.",
        existing_publication_type="original",
        existing_publication_type_name_en="Original article",
        existing_publication_type_present=True,
        existing_publication_type_correct=True,
    )
    resolve_publication_type(state)

    assert state.new_publication_type is None
    assert state.publication_type_source == "existing"
    assert state.actions == ["pubtype_keep:original"]


def test_existing_abstract_is_not_overwritten_by_text_without_wos_type():
    # Regression: an already-enriched record may not have a WoS document type
    # in state because paid tiers are skipped.  Its existing Abstract must
    # still win over a heuristic "original study" reading of the abstract.
    state = ArticleState(
        title=(
            "Acute Adrenal Insufficiency Related Adverse Events In Children "
            "With Congenital Adrenal Hyperplasia (CAH): Changes During The "
            "Period 2019-2022 In I-CAH"
        ),
        new_abstractEN=(
            "Methods: Data were collected from the I-CAH registry and analysed "
            "with multivariable models."
        ),
        existing_wos="WOS:001091262800218",
        existing_publication_type="abstractExtended",
        existing_publication_type_name_en="Abstract",
        existing_publication_type_present=True,
        existing_publication_type_correct=True,
        already_enriched=True,
    )
    resolve_publication_type(state)

    assert state.new_publication_type is None
    assert state.publication_type_source == "existing"
    assert state.actions == ["pubtype_keep:abstractExtended"]


def test_unknown_existing_type_is_not_replaced_by_text_evidence():
    state = ArticleState(
        title="A case report of an unusual presentation",
        new_abstractEN="This systematic review summarizes the evidence.",
        existing_publication_type="editorialNote",
        existing_publication_type_name_en="Editorial note",
        existing_publication_type_present=True,
        existing_publication_type_correct=False,
    )
    resolve_publication_type(state)

    assert state.new_publication_type is None
    assert state.publication_type_source == "existing"
    assert not any(action.startswith("pubtype_") for action in state.actions)


def test_title_guess_when_abstract_is_empty():
    state = ArticleState(title="A case report of an unusual presentation")
    resolve_publication_type(state)

    assert state.new_publication_type == "clinical"
    assert state.publication_type_source == "title"


def test_canonical_existing_type_is_preserved_without_evidence():
    state = ArticleState(
        title="A study of something",
        existing_publication_type="review_publication",
        existing_publication_type_name_en="Review",
        existing_publication_type_present=True,
        existing_publication_type_correct=True,
    )
    resolve_publication_type(state)

    assert state.publication_type_source == "existing"
    assert state.new_publication_type is None
    assert state.actions == ["pubtype_keep:review_publication"]


def test_noncanonical_existing_type_is_canonicalized():
    state = ArticleState(
        title="A study of something",
        existing_publication_type="original",
        existing_publication_type_name_en="Original article ",
        existing_publication_type_present=True,
        existing_publication_type_correct=False,
    )
    resolve_publication_type(state)

    assert state.publication_type_source == "existing"
    assert state.new_publication_type == "original"
    assert state.actions == ["pubtype_canonicalize"]


def test_unknown_existing_type_is_preserved_without_evidence():
    state = ArticleState(
        title="A study of something",
        existing_publication_type="editorialNote",
        existing_publication_type_name_en="Editorial note",
        existing_publication_type_present=True,
        existing_publication_type_correct=False,
    )
    resolve_publication_type(state)

    assert state.publication_type_source == "existing"
    assert state.new_publication_type is None
    # Editorial note is intentionally unsupported: no fixture and no mapping.
    assert not any(action.startswith("pubtype_") for action in state.actions)


def test_absent_type_is_left_blank_instead_of_defaulting():
    state = ArticleState(title="A study of something")
    resolve_publication_type(state)

    assert state.publication_type_source == "unresolved"
    assert state.new_publication_type is None
    assert state.actions == []


def test_ambiguous_record_with_generic_openalex_article_stays_blank():
    state = ArticleState(
        title="Abfraction: myth or reality",
        existing_openalex="W4390554566",
        openalex_types=["article"],
    )
    resolve_publication_type(state)

    assert state.publication_type_source == "unresolved"
    assert state.new_publication_type is None
    assert state.actions == []


def test_specific_openalex_type_is_used_before_text():
    state = ArticleState(
        title="A review of cancer immunotherapy: immune checkpoint inhibitors",
        openalex_types=["review"],
        wos_types=[],
        scopus_types=[],
    )
    resolve_publication_type(state)

    assert state.publication_type_source == "openalex"
    assert state.new_publication_type == "review_publication"
    assert state.actions == ["pubtype_insert:openalex"]


def test_openalex_specific_type_loses_to_pubmed_and_wos_scopus():
    pubmed_state = ArticleState(
        pubmed_types=["Journal Article"],
        openalex_types=["review"],
    )
    resolve_publication_type(pubmed_state)
    assert pubmed_state.new_publication_type == "original"
    assert pubmed_state.publication_type_source == "pubmed"

    consolidated_state = ArticleState(
        pubmed_types=[],
        wos_types=["Article"],
        scopus_types=["Review"],
        openalex_types=["letter"],
    )
    resolve_publication_type(consolidated_state)
    assert consolidated_state.new_publication_type == "review_publication"
    assert consolidated_state.publication_type_source == "wos+scopus"


def test_openalex_supported_types_map_to_canonical_types():
    assert map_openalex_types(["review"]) == "review_publication"
    assert map_openalex_types(["conference-paper"]) == "paper"
    assert map_openalex_types(["conference-abstract"]) == "abstractExtended"
    assert map_openalex_types(["editorial"]) == "editorial"
    assert map_openalex_types(["letter"]) == "letter"
    assert map_openalex_types(["erratum"]) == "errata"
    assert map_openalex_types(["article"]) is None
    assert map_openalex_types(["book-chapter", "dataset"]) is None


# ---------------------------------------------------------------------------
# Capturing document types and fetching PubMed types
# ---------------------------------------------------------------------------


def test_capture_doc_types_merges_and_deduplicates_case_insensitively():
    state = ArticleState(wos_types=["Review"])
    _capture_doc_types(
        state,
        "wos_types",
        {"doc_types": ["Article", "review", "PubMed/MEDLINE", "", "Article"]},
    )

    assert state.wos_types == ["Review", "Article"]


def test_capture_doc_types_accepts_string_and_doc_type_fallback():
    state = ArticleState()
    _capture_doc_types(state, "scopus_types", {"doc_types": "Review"})
    assert state.scopus_types == ["Review"]

    state2 = ArticleState()
    _capture_doc_types(state2, "wos_types", {"doc_type": "Article"})
    assert state2.wos_types == ["Article"]

    state3 = ArticleState()
    _capture_doc_types(state3, "wos_types", {"doc_type": "PubMed/MEDLINE"})
    assert state3.wos_types == []


def test_capture_doc_types_ignores_other_shapes():
    state = ArticleState()
    _capture_doc_types(state, "wos_types", None)
    _capture_doc_types(state, "wos_types", {"doc_types": None, "doc_type": ""})
    assert state.wos_types is None


def test_fetch_pubmed_types_uses_pmid_before_doi():
    state = ArticleState(existing_pmid="42588388", doi="10.3390/healthcare14152419")
    client = MagicMock()
    client.lookup_by_pmid.return_value = {"pub_types": ["Review"]}

    _fetch_pubmed_publication_types(state, client)

    client.lookup_by_pmid.assert_called_once_with("42588388")
    client.lookup_by_doi.assert_not_called()
    assert state.pubmed_types == ["Review"]


def test_fetch_pubmed_types_uses_new_pmid_and_doi_fallback():
    state = ArticleState(new_pmid="12345")
    client = MagicMock()
    client.lookup_by_pmid.return_value = {"pub_types": ["Journal Article"]}

    _fetch_pubmed_publication_types(state, client)

    client.lookup_by_pmid.assert_called_once_with("12345")
    assert state.pubmed_types == ["Journal Article"]

    state2 = ArticleState(doi="10.1000/test")
    client2 = MagicMock()
    client2.lookup_by_doi.return_value = {"pub_types": ["Case Reports"]}

    _fetch_pubmed_publication_types(state2, client2)

    client2.lookup_by_pmid.assert_not_called()
    client2.lookup_by_doi.assert_called_once_with("10.1000/test")
    assert state2.pubmed_types == ["Case Reports"]


def test_fetch_pubmed_types_records_error_and_allows_fallback():
    state = ArticleState(existing_pmid="123", doi="10.1000/test")
    client = MagicMock()
    client.lookup_by_pmid.return_value = {"_error": "PubMed HTTP 503: unavailable"}

    _fetch_pubmed_publication_types(state, client)

    assert state.pubmed_types is None
    assert state.notes == ["PubMed publication type: PubMed HTTP 503: unavailable"]


def test_fetch_pubmed_types_skips_when_cached_or_no_identifier():
    state = ArticleState(existing_pmid="123", pubmed_types=[])
    client = MagicMock()
    _fetch_pubmed_publication_types(state, client)
    client.lookup_by_pmid.assert_not_called()

    state2 = ArticleState()
    client2 = MagicMock()
    _fetch_pubmed_publication_types(state2, client2)
    client2.lookup_by_pmid.assert_not_called()
    client2.lookup_by_doi.assert_not_called()


# ---------------------------------------------------------------------------
# Client document-type extraction
# ---------------------------------------------------------------------------


def test_flatten_doc_types_handles_common_shapes():
    assert _flatten_doc_types("Article") == ["Article"]
    assert _flatten_doc_types(["Article", "Review", "article"]) == ["Article", "Review"]
    assert _flatten_doc_types({"displayName": "Article"}) == ["Article"]
    assert _flatten_doc_types({"type": "Review"}) == ["Review"]
    assert _flatten_doc_types(None) == []
    assert _flatten_doc_types(["", None, "   "]) == []


def test_wos_starter_ids_from_doc_collects_all_types():
    out = WosStarterClient._ids_from_doc(
        {
            "UID": "WOS:001846857100001",
            "identifiers": {
                "doi": "https://doi.org/10.3390/HEALTHCARE14152419",
                "pmid": "42588388",
            },
            "types": [
                {"displayName": "Article"},
                {"name": "Review"},
                "Article",
            ],
        }
    )

    assert out["uid"] == "WOS:001846857100001"
    assert out["doi"] == "10.3390/healthcare14152419"
    assert out["pmid"] == "42588388"
    assert out["doc_types"] == ["Article", "Review"]
    assert out["doc_type"] == "Article"


def test_wos_starter_ids_from_doc_omits_type_keys_when_absent():
    out = WosStarterClient._ids_from_doc({"UID": "WOS:001846857100001"})
    assert out == {"uid": "WOS:001846857100001"}


def test_scopus_entry_doc_types_prefers_human_readable_and_drops_numeric_subtype():
    entry = {
        "subtype": "12",
        "subtypeDescription": "Review",
        "documentType": "Article",
        "docType": "review",
    }
    assert ScopusClient._entry_doc_types(entry) == ["Review", "Article"]


def test_scopus_candidate_carries_doc_types():
    client = ScopusClient(api_key="dummy", min_interval=0.0)
    candidate = client._entry_to_candidate(
        {
            "eid": "2-s2.0-105047257658",
            "dc:title": "A title",
            "prism:coverDate": "2025-01-01",
            "subtypeDescription": "Review",
        }
    )
    assert candidate["doc_types"] == ["Review"]


def _pubmed_fetch_xml():
    return dedent(
        """
        <PubmedArticleSet>
          <PubmedArticle>
            <MedlineCitation>
              <PMID>42588388</PMID>
              <Article>
                <ELocationID EIdType="doi">10.3390/healthcare14152419</ELocationID>
                <PublicationTypeList>
                  <PublicationType>Journal Article</PublicationType>
                  <PublicationType>Review</PublicationType>
                </PublicationTypeList>
              </Article>
            </MedlineCitation>
            <PubmedData>
              <ArticleIdList>
                <ArticleId IdType="doi">10.3390/healthcare14152419</ArticleId>
              </ArticleIdList>
            </PubmedData>
          </PubmedArticle>
          <PubmedBookArticle>
            <BookDocument>
              <PMID>999</PMID>
              <PublicationTypeList>
                <PublicationType>Book</PublicationType>
              </PublicationTypeList>
            </BookDocument>
          </PubmedBookArticle>
        </PubmedArticleSet>
        """
    ).encode()


def test_pubmed_parse_fetch_xml_reads_articles_and_books():
    client = PubMedClient(email="test@example.com", min_interval=0.0)
    records = client._parse_fetch_xml(_pubmed_fetch_xml())

    assert records == [
        {
            "pmid": "42588388",
            "doi": "10.3390/healthcare14152419",
            "pub_types": ["Journal Article", "Review"],
        },
        {
            "pmid": "999",
            "doi": None,
            "pub_types": ["Book"],
        },
    ]


def test_pubmed_parse_fetch_xml_skips_records_without_pmid():
    content = dedent(
        """
        <PubmedArticleSet>
          <PubmedArticle>
            <MedlineCitation>
              <Article>
                <PublicationTypeList>
                  <PublicationType>Journal Article</PublicationType>
                </PublicationTypeList>
              </Article>
            </MedlineCitation>
          </PubmedArticle>
          <PubmedBookArticle>
            <BookDocument/>
          </PubmedBookArticle>
        </PubmedArticleSet>
        """
    ).encode()
    assert PubMedClient(email="test@example.com", min_interval=0.0)._parse_fetch_xml(content) == []


@pytest.mark.parametrize("content", [b"", b"   ", b"not xml", b"<PubmedArticleSet/>"])
def test_pubmed_parse_fetch_xml_handles_empty_or_invalid(content):
    client = PubMedClient(email="test@example.com", min_interval=0.0)
    assert client._parse_fetch_xml(content) == []


def test_pubmed_lookup_by_doi_esearch_then_efetch():
    client = PubMedClient(email="test@example.com", min_interval=0.0)
    search_response = MagicMock(status_code=200)
    search_response.json.return_value = {
        "esearchresult": {"idlist": ["42588388"]}
    }
    fetch_response = MagicMock(status_code=200)
    fetch_response.content = _pubmed_fetch_xml()

    with patch(
        "psir_enrich.pubmed_client.requests.get",
        side_effect=[search_response, fetch_response],
    ) as get:
        result = client.lookup_by_doi("https://doi.org/10.3390/HEALTHCARE14152419")

    assert result == {
        "pmid": "42588388",
        "doi": "10.3390/healthcare14152419",
        "pub_types": ["Journal Article", "Review"],
        "source_db": "NCBI_PUBMED",
    }
    assert client.daily_count == 2
    assert client.errors == 0
    assert get.call_count == 2
    search_call, fetch_call = get.call_args_list
    assert search_call.args[0] == "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
    assert search_call.kwargs["params"]["term"] == "10.3390/healthcare14152419[AID]"
    assert search_call.kwargs["params"]["retmode"] == "json"
    assert search_call.kwargs["params"]["email"] == "test@example.com"
    assert fetch_call.args[0] == "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
    assert fetch_call.kwargs["params"]["id"] == "42588388"
    assert fetch_call.kwargs["params"]["retmode"] == "xml"


def test_pubmed_lookup_by_pmid_fetches_once():
    client = PubMedClient(email="test@example.com", min_interval=0.0)
    fetch_response = MagicMock(status_code=200)
    fetch_response.content = _pubmed_fetch_xml()

    with patch(
        "psir_enrich.pubmed_client.requests.get", return_value=fetch_response
    ) as get:
        result = client.lookup_by_pmid("42588388")

    assert result["pmid"] == "42588388"
    assert result["pub_types"] == ["Journal Article", "Review"]
    assert get.call_count == 1
    assert get.call_args.kwargs["params"]["id"] == "42588388"
    assert client.daily_count == 1


def test_pubmed_lookup_by_doi_no_hits_stops_after_esearch():
    client = PubMedClient(email="test@example.com", min_interval=0.0)
    search_response = MagicMock(status_code=200)
    search_response.json.return_value = {"esearchresult": {"idlist": []}}

    with patch(
        "psir_enrich.pubmed_client.requests.get", return_value=search_response
    ) as get:
        result = client.lookup_by_doi("10.1000/test")

    assert result == {"_error": "PubMed: no hits for DOI"}
    assert get.call_count == 1
    assert client.daily_count == 1


def test_pubmed_invalid_identifiers_make_no_network_calls():
    client = PubMedClient(email="test@example.com", min_interval=0.0)
    with patch("psir_enrich.pubmed_client.requests.get") as get:
        assert client.lookup_by_pmid("not-a-pmid") == {"_error": "PubMed: invalid PMID"}
        assert client.lookup_by_doi("not-a-doi") == {"_error": "PubMed: invalid DOI"}
        get.assert_not_called()


# ---------------------------------------------------------------------------
# OpenAlex supplemental lookup
# ---------------------------------------------------------------------------


def _openalex_response(payload, status_code=200, text=""):
    response = MagicMock(status_code=status_code, text=text)
    response.json.return_value = payload
    return response


def test_openalex_lookup_by_id_uses_work_endpoint_and_contact():
    client = OpenAlexClient(email="researcher@uni.edu", min_interval=0.0)
    payload = {
        "id": "https://openalex.org/W4391698951",
        "doi": "https://doi.org/10.14748/ahp.v9i1.9187",
        "type": "review",
    }
    with patch.object(
        client.session,
        "get",
        return_value=_openalex_response(payload),
    ) as get:
        result = client.lookup_by_openalex_id("https://openalex.org/W4391698951")

    assert result == {
        "openalex_id": "W4391698951",
        "doi": "10.14748/ahp.v9i1.9187",
        "types": ["review"],
    }
    assert get.call_count == 1
    assert get.call_args.args[0] == "https://api.openalex.org/works/W4391698951"
    assert get.call_args.kwargs["params"] == {"mailto": "researcher@uni.edu"}
    assert client.daily_count == 1
    assert client.errors == 0


def test_openalex_lookup_by_doi_uses_doi_endpoint():
    client = OpenAlexClient(email="researcher@uni.edu", min_interval=0.0)
    payload = {
        "id": "https://openalex.org/W4390554566",
        "doi": "https://doi.org/10.14748/vmf.v12i2.9144",
        "type": "article",
    }
    with patch.object(
        client.session,
        "get",
        return_value=_openalex_response(payload),
    ) as get:
        result = client.lookup_by_doi("10.14748/VMF.v12i2.9144")

    assert result["openalex_id"] == "W4390554566"
    assert result["types"] == ["article"]
    assert get.call_args.args[0] == (
        "https://api.openalex.org/works/doi:10.14748/vmf.v12i2.9144"
    )


def test_openalex_invalid_identifiers_make_no_network_calls():
    client = OpenAlexClient(email="researcher@uni.edu", min_interval=0.0)
    with patch.object(client.session, "get") as get:
        assert client.lookup_by_openalex_id("A5020599781") == {
            "_error": "OpenAlex: invalid work ID"
        }
        assert client.lookup_by_doi("not-a-doi") == {
            "_error": "OpenAlex: invalid DOI"
        }
        get.assert_not_called()


def test_openalex_404_is_an_error_without_incrementing_error_count():
    client = OpenAlexClient(email="researcher@uni.edu", min_interval=0.0)
    with patch.object(
        client.session,
        "get",
        return_value=_openalex_response({}, status_code=404),
    ):
        result = client.lookup_by_openalex_id("W4390554566")

    assert result == {"_error": "OpenAlex: 404 Not found"}
    assert client.daily_count == 1
    assert client.errors == 0


@pytest.mark.parametrize(
    "payload,status_code,message",
    [
        ({"id": "https://openalex.org/W4390554566", "type": None}, 200, None),
        (None, 429, "OpenAlex: 429"),
        (None, 503, "OpenAlex HTTP 503"),
    ],
)
def test_openalex_responses_without_types_or_with_errors(payload, status_code, message):
    client = OpenAlexClient(email="researcher@uni.edu", min_interval=0.0)
    response = _openalex_response(payload or {}, status_code=status_code, text="down")
    with patch.object(client.session, "get", return_value=response):
        result = client.lookup_by_openalex_id("W4390554566")

    if message:
        assert message in result["_error"]
    else:
        assert result["types"] == []
        assert result["openalex_id"] == "W4390554566"


def test_fetch_openalex_prefers_existing_work_id_over_doi():
    client = MagicMock()
    client.lookup_by_openalex_id.return_value = {
        "openalex_id": "W4391698951",
        "types": ["review"],
    }
    state = ArticleState(
        existing_openalex="W4391698951",
        doi="10.14748/ahp.v9i1.9187",
    )

    _fetch_openalex_publication_types(state, client)

    client.lookup_by_openalex_id.assert_called_once_with("W4391698951")
    client.lookup_by_doi.assert_not_called()
    assert state.openalex_types == ["review"]


def test_fetch_openalex_uses_doi_without_existing_work_id():
    client = MagicMock()
    client.lookup_by_doi.return_value = {
        "openalex_id": "W4390554566",
        "types": ["article"],
    }
    state = ArticleState(doi="10.14748/vmf.v12i2.9144")

    _fetch_openalex_publication_types(state, client)

    client.lookup_by_doi.assert_called_once_with("10.14748/vmf.v12i2.9144")
    client.lookup_by_openalex_id.assert_not_called()
    assert state.openalex_types == ["article"]


def test_fetch_openalex_without_identifier_makes_no_request():
    client = MagicMock()
    state = ArticleState(title="No identifier")

    _fetch_openalex_publication_types(state, client)

    client.lookup_by_openalex_id.assert_not_called()
    client.lookup_by_doi.assert_not_called()
    assert state.openalex_types is None


def test_fetch_openalex_error_is_noted_and_leaves_types_empty():
    client = MagicMock()
    client.lookup_by_doi.return_value = {"_error": "OpenAlex: 404 Not found"}
    state = ArticleState(doi="10.1000/missing")

    _fetch_openalex_publication_types(state, client)

    assert state.openalex_types is None
    assert "OpenAlex publication type: OpenAlex: 404 Not found" in state.notes


def test_openalex_skip_uses_higher_precedence_sources_only():
    state = ArticleState()
    assert _has_pre_openalex_type(state) is False

    state.existing_publication_type = "review_publication"
    assert _has_pre_openalex_type(state) is False

    state.pubmed_types = ["Journal Article"]
    assert _has_pre_openalex_type(state) is True

    state.pubmed_types = []
    state.scopus_types = ["Article"]
    assert _has_pre_openalex_type(state) is True


# ---------------------------------------------------------------------------
# Tier P integration
# ---------------------------------------------------------------------------


def test_run_enrichment_wos_meeting_abstract_skips_pubmed_and_openalex():
    pub_client = MagicMock()
    pub_client.daily_count = 0
    pub_client.errors = 0
    oa_client = MagicMock()
    oa_client.daily_count = 0
    oa_client.errors = 0
    original_survey = survey_article

    def survey_with_wos(article):
        state = original_survey(article)
        state.wos_types = ["Meeting Abstract"]
        return state

    with patch("psir_enrich.enrich.survey_article", side_effect=survey_with_wos), \
            patch("psir_enrich.enrich.PubMedClient", return_value=pub_client), \
            patch("psir_enrich.enrich.OpenAlexClient", return_value=oa_client):
        result = run_enrichment(
            FIXTURE_DIR / "type-article.xml",
            pubmed_email="researcher@uni.edu",
        )

    pub_client.lookup_by_pmid.assert_not_called()
    pub_client.lookup_by_doi.assert_not_called()
    oa_client.lookup_by_openalex_id.assert_not_called()
    oa_client.lookup_by_doi.assert_not_called()

    row = result.audit_df.iloc[0]
    assert row["wos_types"] == "Meeting Abstract"
    assert row["new_publication_type"] == "abstractExtended"
    assert row["publication_type_source"] == "wos"
    assert result.n_pubmed_calls == 0
    assert result.n_openalex_calls == 0


def test_run_enrichment_pubmed_type_rewrites_article_fixture():
    # type-article.xml is an original article in PSIR, but PubMed classifies
    # this PMID as Journal Article + Review.  PubMed is authoritative.
    pub_client = MagicMock()
    pub_client.lookup_by_pmid.return_value = {
        "pub_types": ["Journal Article", "Review"]
    }
    pub_client.daily_count = 1
    pub_client.errors = 0
    oa_client = MagicMock()
    oa_client.lookup_by_openalex_id.return_value = {
        "openalex_id": "W7197006696",
        "types": ["article"],
    }
    oa_client.daily_count = 0
    oa_client.errors = 0

    with patch("psir_enrich.enrich.PubMedClient", return_value=pub_client) as pub_cls, \
            patch("psir_enrich.enrich.OpenAlexClient", return_value=oa_client) as oa_cls, \
            patch("psir_enrich.enrich.WosStarterClient") as wos_cls, \
            patch("psir_enrich.enrich.LicenseClient") as license_cls:
        result = run_enrichment(
            FIXTURE_DIR / "type-article.xml",
            pubmed_email="researcher@uni.edu",
        )

    pub_cls.assert_called_once()
    kwargs = pub_cls.call_args.kwargs
    assert kwargs["email"] == "researcher@uni.edu"
    assert kwargs["min_interval"] == pytest.approx(0.34)
    oa_cls.assert_called_once()
    assert oa_cls.call_args.kwargs["email"] == "researcher@uni.edu"
    assert oa_cls.call_args.kwargs["min_interval"] == pytest.approx(0.1)
    oa_client.lookup_by_openalex_id.assert_not_called()
    oa_client.lookup_by_doi.assert_not_called()
    pub_client.lookup_by_pmid.assert_called_once_with("42588388")
    pub_client.lookup_by_doi.assert_not_called()
    wos_cls.assert_not_called()
    license_cls.assert_not_called()

    row = result.audit_df.iloc[0]
    assert row["pubmed_types"] == "Journal Article | Review"
    assert row["openalex_types"] == ""
    assert row["new_publication_type"] == "review_publication"
    assert row["publication_type_source"] == "pubmed"
    assert result.n_pubmed_calls == 1
    assert result.n_openalex_calls == 0
    assert result.n_openalex_errors == 0

    root = etree.fromstring(result.output_xml_bytes)
    article = root.find(f".//{{{NS_URI}}}article")
    pt = article.find("publicationType")
    assert pt.findtext("systemName") == "review_publication"
    assert pt.findtext("nameEN") == "Review"
    assert len(article.findall("publicationType")) == 1


def test_run_enrichment_pubmed_error_preserves_existing_type_without_rewrite():
    pub_client = MagicMock()
    pub_client.lookup_by_pmid.return_value = {
        "_error": "PubMed HTTP 503: unavailable"
    }
    oa_client = MagicMock()
    oa_client.lookup_by_doi.return_value = {"types": ["article"]}

    with patch("psir_enrich.enrich.PubMedClient", return_value=pub_client), \
            patch("psir_enrich.enrich.OpenAlexClient", return_value=oa_client):
        result = run_enrichment(
            FIXTURE_DIR / "type-case.xml",
            pubmed_email="researcher@uni.edu",
        )

    row = result.audit_df.iloc[0]
    assert "PubMed publication type: PubMed HTTP 503: unavailable" in row["notes"]
    assert row["publication_type_source"] == "existing"
    assert result.states[0].pubmed_types is None
    # The fixture already carries a canonical clinical type.  With the source
    # lookup unavailable, the existing classification is kept rather than
    # re-derived from text, so there is no publication-type rewrite.
    assert result.states[0].new_publication_type is None
    assert result.n_enriched == 0


def test_run_enrichment_pubmed_error_falls_back_to_text_when_type_absent(tmp_path):
    tree = etree.parse(str(FIXTURE_DIR / "type-case.xml"))
    for article in tree.findall(f".//{{{NS_URI}}}article"):
        for pt in article.findall("publicationType"):
            article.remove(pt)
    input_path = tmp_path / "case-without-type.xml"
    tree.write(str(input_path), encoding="UTF-8", xml_declaration=True)

    pub_client = MagicMock()
    pub_client.lookup_by_pmid.return_value = {
        "_error": "PubMed HTTP 503: unavailable"
    }
    oa_client = MagicMock()
    oa_client.lookup_by_doi.return_value = {"types": ["article"]}

    with patch("psir_enrich.enrich.PubMedClient", return_value=pub_client), \
            patch("psir_enrich.enrich.OpenAlexClient", return_value=oa_client):
        result = run_enrichment(
            input_path,
            pubmed_email="researcher@uni.edu",
        )

    row = result.audit_df.iloc[0]
    assert "PubMed publication type: PubMed HTTP 503: unavailable" in row["notes"]
    assert row["publication_type_source"] == "abstract"
    assert result.states[0].pubmed_types is None
    assert result.states[0].existing_publication_type_present is False
    # With no existing type and no authoritative source, the abstract's
    # "case report" wording is the fallback.
    assert result.states[0].new_publication_type == "clinical"


def test_run_enrichment_without_pubmed_email_makes_no_pubmed_client():
    with patch("psir_enrich.enrich.PubMedClient") as pub_cls, \
            patch("psir_enrich.enrich.OpenAlexClient") as oa_cls, \
            patch("psir_enrich.enrich.LicenseClient"):
        result = run_enrichment(
            FIXTURE_DIR / "type-case.xml",
            license_email="test@example.com",
        )

    pub_cls.assert_not_called()
    oa_cls.assert_not_called()
    assert "publication_type_source" in result.audit_df.columns


def _fixture_with_ambiguous_text(tmp_path, *, keywords=None):
    """A copy of type-article.xml with its publication type removed."""
    tree = etree.parse(str(FIXTURE_DIR / "type-article.xml"))
    root = tree.getroot()
    article = root.find(f".//{{{NS_URI}}}article")
    for element in article.findall("publicationType"):
        article.remove(element)
    article.find("title").text = "A study of measurement methods"
    article.find("abstractEN").text = (
        "Several quantities were examined. "
        "The results were compared across groups."
    )
    if keywords is not None:
        article.find("keywordsEN").text = keywords
    path = tmp_path / "ambiguous.xml"
    tree.write(str(path), encoding="UTF-8", xml_declaration=True)
    return path


def test_run_enrichment_openalex_specific_type_inserts_term(tmp_path):
    pub_client = MagicMock()
    pub_client.lookup_by_pmid.return_value = {"pub_types": []}
    pub_client.daily_count = 1
    pub_client.errors = 0
    oa_client = MagicMock()
    oa_client.lookup_by_openalex_id.return_value = {
        "openalex_id": "W7197006696",
        "types": ["review"],
    }
    oa_client.daily_count = 1
    oa_client.errors = 0

    with patch("psir_enrich.enrich.PubMedClient", return_value=pub_client), \
            patch("psir_enrich.enrich.OpenAlexClient", return_value=oa_client):
        result = run_enrichment(
            _fixture_with_ambiguous_text(tmp_path),
            pubmed_email="researcher@uni.edu",
        )

    row = result.audit_df.iloc[0]
    assert row["existing_openalex"] == "W7197006696"
    assert row["openalex_types"] == "review"
    assert row["new_publication_type"] == "review_publication"
    assert row["publication_type_source"] == "openalex"
    assert result.n_openalex_calls == 1
    assert result.n_openalex_errors == 0

    root = etree.fromstring(result.output_xml_bytes)
    article = root.find(f".//{{{NS_URI}}}article")
    pt = article.find("publicationType")
    assert pt is not None
    assert pt.findtext("systemName") == "review_publication"
    assert pt.findtext("nameEN") == "Review"


def test_run_enrichment_openalex_generic_article_leaves_type_blank(tmp_path):
    pub_client = MagicMock()
    pub_client.lookup_by_pmid.return_value = {"pub_types": []}
    oa_client = MagicMock()
    oa_client.lookup_by_openalex_id.return_value = {
        "openalex_id": "W7197006696",
        "types": ["article"],
    }

    with patch("psir_enrich.enrich.PubMedClient", return_value=pub_client), \
            patch("psir_enrich.enrich.OpenAlexClient", return_value=oa_client):
        result = run_enrichment(
            _fixture_with_ambiguous_text(tmp_path),
            pubmed_email="researcher@uni.edu",
        )

    row = result.audit_df.iloc[0]
    assert row["openalex_types"] == "article"
    assert row["new_publication_type"] == ""
    assert row["publication_type_source"] == "unresolved"
    assert result.states[0].new_publication_type is None
    assert result.states[0].actions == []

    root = etree.fromstring(result.output_xml_bytes)
    # Nothing changed, so the unresolved record is not emitted as enriched.
    assert root.find(f".//{{{NS_URI}}}article") is None
    assert result.n_enriched == 0


def test_run_enrichment_resolves_type_from_keywords(tmp_path):
    pub_client = MagicMock()
    pub_client.lookup_by_pmid.return_value = {"pub_types": []}
    oa_client = MagicMock()
    oa_client.lookup_by_openalex_id.return_value = {
        "openalex_id": "W7197006696",
        "types": ["article"],
    }

    with patch("psir_enrich.enrich.PubMedClient", return_value=pub_client), \
            patch("psir_enrich.enrich.OpenAlexClient", return_value=oa_client):
        result = run_enrichment(
            _fixture_with_ambiguous_text(tmp_path, keywords="Systematic review"),
            pubmed_email="researcher@uni.edu",
        )

    row = result.audit_df.iloc[0]
    assert bool(row["had_keywords"]) is True
    assert row["new_publication_type"] == "review_publication"
    assert row["publication_type_source"] == "keywords"

    root = etree.fromstring(result.output_xml_bytes)
    article = root.find(f".//{{{NS_URI}}}article")
    pt = article.find("publicationType")
    assert pt is not None
    assert pt.findtext("systemName") == "review_publication"
    assert pt.findtext("nameEN") == "Review"


def test_run_enrichment_invalid_openalex_email_is_noted():
    pub_client = MagicMock()
    pub_client.lookup_by_pmid.return_value = {"pub_types": []}

    with patch("psir_enrich.enrich.PubMedClient", return_value=pub_client):
        result = run_enrichment(
            FIXTURE_DIR / "type-article.xml",
            pubmed_email="test@example.com",
        )

    row = result.audit_df.iloc[0]
    assert "OpenAlex publication type skipped: invalid contact email" in row["notes"]
    assert result.states[0].openalex_types is None
    assert result.n_openalex_calls == 0
