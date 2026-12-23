"""Publication-type resolution for OMEGA-PSIR articles.

The source hierarchy mirrors the requested rules:

1. A WoS ``Meeting Abstract`` overrides every other source and is written as
   ``Abstract``.
2. An existing OMEGA ``Abstract`` confirmed by a WoS ``Abstract`` is left
   unchanged; no further source is checked.
3. PubMed ``PublicationType`` values are authoritative.
4. Otherwise a consolidated WoS / Scopus document type is used.
5. Otherwise a specific OpenAlex work type is used.
6. Otherwise a valid existing OMEGA classification is preserved.
7. Title, abstract and keyword cues are used only when no existing type is
   available.
8. With no evidence the classification is left blank: there is no default.

Generic OpenAlex ``article`` is ignored, so ambiguous works are not forced
into ``Original article``.  An unknown/unsupported existing classification
is likewise left untouched.

The OMEGA term itself is rewritten by :func:`_apply_publication_type` in
``core.py``; this module only decides which canonical ``systemName`` is right.
"""
from __future__ import annotations

import re

from .core import PUBLICATION_TYPES


# Canonical systemNames grouped from most to least specific.  When a source
# supplies several classifications (for example ``Journal Article`` and
# ``Review``) the more specific one wins.
_PRIORITY = [
    "clinical",
    "errata",
    "letter",
    "editorial",
    "review_publication",
    "paper",
    "abstractExtended",
    "original",
]

_SOURCE_SENTINELS = {
    "pubmed/medline",
    "pubmed",
    "medline",
    "web of science",
    "wos",
    "scopus",
}


def _norm_types(values) -> list:
    """Normalize a scalar/list of source document types to trimmed strings."""
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    out = []
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if not text:
            continue
        out.append(text)
    return out


def _parts(value: str) -> list:
    """Split semicolon/comma-joined WoS values, dropping source sentinels."""
    parts = []
    for part in re.split(r"[;,]", value):
        part = part.strip()
        if part and part.lower() not in _SOURCE_SENTINELS:
            parts.append(part)
    return parts


def _mapped(types, aliases) -> str | None:
    found = []
    for raw in _norm_types(types):
        for part in _parts(raw):
            key = aliases.get(part.lower())
            if key:
                found.append(key)
    if not found:
        return None
    return min(found, key=_PRIORITY.index)


# PubMed PublicationType values.  Generic ``Journal Article`` is retained so
# that it can be overridden by any more specific co-occurring value.
_PUBMED_ALIASES = {
    "case reports": "clinical",
    "case report": "clinical",
    "clinical case": "clinical",
    "review": "review_publication",
    "review article": "review_publication",
    "systematic review": "review_publication",
    "meta-analysis": "review_publication",
    "published erratum": "errata",
    "erratum": "errata",
    "correction": "errata",
    "letter": "letter",
    "comment": "letter",
    "editorial": "editorial",
    "abstract": "abstractExtended",
    "meeting abstract": "abstractExtended",
    "proceedings paper": "paper",
    "congress": "paper",
    "journal article": "original",
    "clinical trial": "original",
    "randomized controlled trial": "original",
    "controlled clinical trial": "original",
    "multicenter study": "original",
    "observational study": "original",
    "comparative study": "original",
    "evaluation study": "original",
    "validation study": "original",
}


# WoS normalized document types (Starter and Expanded).
_WOS_ALIASES = {
    "article": "original",
    "original article": "original",
    "review": "review_publication",
    "review article": "review_publication",
    "proceedings paper": "paper",
    "proceedings": "paper",
    "conference paper": "paper",
    "meeting abstract": "abstractExtended",
    "abstract": "abstractExtended",
    "editorial material": "editorial",
    "editorial": "editorial",
    "letter": "letter",
    "correction": "errata",
    "erratum": "errata",
    "case reports": "clinical",
    "case report": "clinical",
    "clinical case": "clinical",
}


# Scopus subtype descriptions / document types.
_SCOPUS_ALIASES = {
    "article": "original",
    "article in press": "original",
    "review": "review_publication",
    "short survey": "review_publication",
    "conference paper": "paper",
    "conference review": "review_publication",
    "conference abstract": "abstractExtended",
    "abstract report": "abstractExtended",
    "editorial": "editorial",
    "letter": "letter",
    "erratum": "errata",
    "case report": "clinical",
}


# OpenAlex top-level work types.  Generic ``article`` (and related generic
# shapes) are intentionally absent: they say nothing about whether the work
# is a clinical case, review, editorial, etc.
_OPENALEX_ALIASES = {
    "review": "review_publication",
    "conference-paper": "paper",
    "proceedings-article": "paper",
    "conference-abstract": "abstractExtended",
    "editorial": "editorial",
    "letter": "letter",
    "erratum": "errata",
}


def is_wos_meeting_abstract(types) -> bool:
    """Return True when WoS explicitly supplies a Meeting Abstract type."""
    for raw in _norm_types(types):
        for part in _parts(raw):
            if part.casefold() == "meeting abstract":
                return True
    return False


def _existing_publication_type_is_abstract(state) -> bool:
    """Identify an existing OMEGA Abstract, including a non-canonical term."""
    if not getattr(state, "existing_publication_type_present", False):
        return False
    system_name = getattr(state, "existing_publication_type", None)
    if system_name == "abstractExtended":
        return True
    if system_name in PUBLICATION_TYPES:
        return False
    name_en = getattr(state, "existing_publication_type_name_en", None) or ""
    return name_en.strip().casefold() == "abstract"


def publication_type_decided_by_wos(state) -> bool:
    """Return True when WoS alone settles the type without further checks.

    A WoS ``Meeting Abstract`` overrides every other source.  Separately, an
    existing OMEGA ``Abstract`` that WoS also classifies as ``Abstract`` is
    confirmed as-is, so no other publication-type lookup is needed.
    """
    if is_wos_meeting_abstract(getattr(state, "wos_types", None)):
        return True
    return bool(
        _existing_publication_type_is_abstract(state)
        and map_wos_types(getattr(state, "wos_types", None)) == "abstractExtended"
    )


def map_pubmed_types(types) -> str | None:
    return _mapped(types, _PUBMED_ALIASES)


def map_wos_types(types) -> str | None:
    if is_wos_meeting_abstract(types):
        return "abstractExtended"
    return _mapped(types, _WOS_ALIASES)


def map_scopus_types(types) -> str | None:
    return _mapped(types, _SCOPUS_ALIASES)


def map_openalex_types(types) -> str | None:
    return _mapped(types, _OPENALEX_ALIASES)


def consolidate_wos_scopus(wos_types, scopus_types) -> tuple[str | None, str | None]:
    """Combine WoS and Scopus evidence into one type and an audit source."""
    # A WoS Meeting Abstract overrides co-occurring WoS and Scopus types.
    if is_wos_meeting_abstract(wos_types):
        return "abstractExtended", "wos"
    wos = map_wos_types(wos_types)
    scopus = map_scopus_types(scopus_types)
    if wos and scopus:
        if wos == scopus:
            chosen = wos
        elif wos == "original":
            chosen = scopus
        elif scopus == "original":
            chosen = wos
        else:
            chosen = min((wos, scopus), key=_PRIORITY.index)
        return chosen, "wos+scopus"
    if wos:
        return wos, "wos"
    if scopus:
        return scopus, "scopus"
    return None, None


# Explicit non-study publication forms.  They are checked source-first, as
# before, so a more specific form in the abstract is not displaced by a title
# or keyword.
_SPECIAL_TEXT_RULES = [
    ("errata", [
        r"\berratum\b",
        r"\bcorrigendum\b",
        r"\bcorrection to\b",
        r"\bthis correction\b",
    ]),
    ("letter", [
        r"\bletter to the editor\b",
        r"\bwe read with (?:great )?interest\b",
        r"\bcorrespondence\b",
        r"(?:^|[;,|])\s*letters?\s*(?:$|[;,|])",
    ]),
    ("editorial", [
        r"^\s*editorial\b(?!\s+notes?\b)",
        r"\bthis editorial\b(?!\s+notes?\b)",
        r"\bfrom the editor(?:'s)? (?:desk|perspective)\b",
        r"(?:^|[;,|])\s*editorials?\s*(?:$|[;,|])",
    ]),
]

# These are publication forms rather than study designs.  Unlike the explicit
# forms above they lose to study cues in the same text, preserving the previous
# order in which a case report or review outranked a proceedings/meeting label.
_LOW_PRIORITY_TEXT_RULES = [
    ("paper", [
        r"^\s*proceedings\b",
        r"\bconference\s+paper\b",
        r"\bconference\s+proceedings\b",
        r"\bpaper presented at\b",
        r"\bpresented at the .{0,80}?(?:conference|meeting|congress|symposium)\b",
        r"\bproceedings of\b",
    ]),
    ("abstractExtended", [
        r"\bmeeting\s+abstracts?\b",
        r"\bconference\s+abstracts?\b",
        r"\babstract book\b",
        r"\bbook\s+of\s+abstracts\b",
    ]),
]

# Short form labels are expected in titles and keyword lists.  Applying the
# token rule to the abstract field would misread an abstract that happens to
# start with the heading "Abstract:".  These rules are therefore tested only
# on title/keyword sources after the study classifiers.
_ABSTRACT_FORM_PATTERNS = [
    r"^\s*abstracts?\s*(?:$|[:;])",
    r"^\s*abstracts\s+of\b",
    r"(?:^|[;,|])\s*abstracts?\s*(?:$|[;,|])",
]
_ABSTRACT_FORM_RULES = [("abstractExtended", _ABSTRACT_FORM_PATTERNS)]

# A protocol that has not produced results is not an original study (nor a
# finished review).  Strong title/abstract context identifies a protocol paper;
# a bare reference to "the protocol" is not enough, because completed trials
# routinely describe protocol approval.
_PROTOCOL_TITLE_PATTERNS = [
    r"^\s*protocol\s*(?::|-\s|$)",
    r"^\s*protocol\s+(?:for|of|to)\b",
    r"^\s*(?:a\s+|an\s+)?(?:study|trial|review|systematic\s+review|"
    r"scoping\s+review|meta[- ]?analysis)\s+protocol\b"
    r"(?!\s+(?:adherence|compliance|violations?|deviations?|breaches?|"
    r"used|employed|followed|was|were|is|are|that\b|and\s+"
    r"(?:the\s+|its\s+|our\s+)?(?:results|findings|outcomes|"
    r"(?:initial|preliminary|early)\s+(?:results|findings|data))))",
    r"\b(?:study|trial|review|systematic\s+review|scoping\s+review|"
    r"meta[- ]?analysis)\s+protocol\b"
    r"(?!\s+(?:adherence|compliance|violations?|deviations?|breaches?|"
    r"used|employed|followed|was|were|is|are|that\b|and\s+"
    r"(?:the\s+|its\s+|our\s+)?(?:results|findings|outcomes|"
    r"(?:initial|preliminary|early)\s+(?:results|findings|data))))",
    r"\bprotocol\s+(?:for|of)\s+(?:a|an|the)\b",
    r"\b(?:our|this)\s+(?:study\s+)?protocol\b",
]

_PROTOCOL_ABSTRACT_PATTERNS = [
    r"^\s*protocol\s*(?::|-\s|$)",
    r"^\s*protocol\s+(?:for|of|to)\b",
    r"^\s*(?:a\s+|an\s+)?(?:study|trial|review|systematic\s+review|"
    r"scoping\s+review|meta[- ]?analysis)\s+protocol\b"
    r"(?!\s+(?:adherence|compliance|violations?|deviations?|breaches?|"
    r"used|employed|followed|was|were|is|are|that\b|and\s+"
    r"(?:the\s+|its\s+|our\s+)?(?:results|findings|outcomes|"
    r"(?:initial|preliminary|early)\s+(?:results|findings|data))))",
    r"^\s*(?:this|the\s+present|our)\s+(?:study|trial|review|"
    r"systematic\s+review|scoping\s+review|meta[- ]?analysis)?\s*"
    r"protocol\s+(?:describes|presents|reports|outlines|details|aims|will)\b",
    r"\b(?:this|our|the\s+present)\s+(?:study|trial|review|systematic\s+review|"
    r"scoping\s+review|meta[- ]?analysis)\s+protocol\b"
    r"(?!\s+(?:adherence|compliance|violations?|deviations?|breaches?|"
    r"used|employed|followed|was|were|is|are|that\b|and\s+"
    r"(?:the\s+|its\s+|our\s+)?(?:results|findings|outcomes|"
    r"(?:initial|preliminary|early)\s+(?:results|findings|data))))",
    r"\b(?:this|our)\s+protocol\s+(?:describes|presents|reports|outlines|"
    r"details|aims|will)\b",
    r"\b(?:this\s+(?:article|paper|study)|we)\s+(?:presents?|describes?|"
    r"reports?|outlines?|details?)\s+(?:on\s+)?(?:a\s+|an\s+|the\s+|our\s+)?"
    r"(?:study|trial|review|systematic\s+review|scoping\s+review|"
    r"meta[- ]?analysis)?\s*protocol\b"
    r"(?!\s+(?:adherence|compliance|violations?|deviations?|breaches?|"
    r"used|employed|followed|was|were|is|are|that\b|and\s+"
    r"(?:the\s+|its\s+|our\s+)?(?:results|findings|outcomes|"
    r"(?:initial|preliminary|early)\s+(?:results|findings|data))))",
]

# References to a protocol as an object of study (for example an adherence
# study or an analysis of protocol deviations) are not themselves protocol
# publications.  These contexts are excluded before the title/abstract
# protocol-paper patterns are applied.
_PROTOCOL_REFERENCE_PATTERNS = [
    r"\b(?:adherence|compliance|concordance)\s+(?:to|with)\s+"
    r"(?:the\s+|a\s+|an\s+)?(?:[A-Za-z][\w-]*\s+){0,3}"
    r"(?:study\s+|trial\s+|treatment\s+)?protocol\b",
    r"\b(?:study|trial|treatment|surgical|management|eras)\s+protocols?\s+"
    r"(?:adherence|compliance|violations?|deviations?|breaches?)\b",
    r"\bprotocols?\s+"
    r"(?:adherence|compliance|violations?|deviations?|breaches?)\b",
]

_PLANNED_FUTURE_PATTERNS = [
    r"\bwe\s+(?:will|plan\s+to|intend\s+to|aim\s+to|expect\s+to)\s+"
    r"(?:conduct|perform|run|recruit|enrol|enroll|randomi[sz]e|collect|"
    r"search|synthesi[sz]e|analyse|analyze|review|publish|report|present|"
    r"develop|initiate|start|complete)\b",
    r"\b(?:patients|participants|subjects|sites|centres|centers)\s+will\s+be\s+"
    r"(?:recruited|enrolled|enroled|randomi[sz]ed|assessed|followed)\b",
    r"\b(?:results|findings|data)\s+(?:will|are\s+expected\s+to)\s+"
    r"(?:be\s+)?(?:reported|published|available|presented|collected|"
    r"analy[sz]ed)\b",
    r"\bno\s+(?:results|data|findings)\s+(?:are\s+)?(?:yet\s+)?available\b",
    r"\b(?:study|trial|review)\s+(?:is|will\s+be)\s+"
    r"(?:planned|ongoing|underway|in\s+preparation|being\s+conducted|"
    r"conducted|started|initiated)\b",
    r"\b(?:planned|proposed|future)\s+(?:study|trial|review)\b",
    r"\b(?:recruitment|enrolment|enrollment)\s+(?:will|is\s+planned|"
    r"has\s+not\s+started)\b",
]

# Study signals.  More specific labels/designs are evaluated before generic
# methods, and direct case reports before weaker case-method evidence.
_CASE_DIRECT_PATTERNS = [
    r"^\s*case reports?\b",
    r"^\s*clinical cases?\b",
    r"\bcase reports?\b",
    r"\bcase series\b",
    r"\bclinical cases?\b",
    r"\bthis case report\b",
    r"\b(?:we|the authors?)\s+(?:report|present|describe|document)\s+"
    r"(?:on\s+)?(?:(?:a|an|the|this|two|three|four|five|\d+)\s+)?"
    r"(?:(?:rare|unusual|unique|novel|new|interesting|challenging|complex|"
    r"first|second|third|fourth|fifth|\d{1,3}[- ]year[- ]old)\s+)?"
    r"(?:case(?![- ]control)\b|patient|cases|patients|series|man|woman|"
    r"boy|girl|child|infant)\b",
    r"\b(?:a|an|the|this)\s+\d{1,3}[- ]year[- ]old\s+"
    r"(?:man|woman|male|female|boy|girl|patient)\b"
    r"(?!\s+(?:s|patients|subjects|participants)\b)",
    r"\b\d{1,3}[- ]year[- ]old\s+"
    r"(?:man|woman|male|female|boy|girl|patient)\b"
    r"(?!\s+(?:s|patients|subjects|participants)\b)",
    r"(?:^|[;,|])\s*(?:case reports?|clinical cases?)\s*(?:$|[;,|])",
]

_CASE_METHOD_PATTERNS = [
    r"^\s*(?:a|an)\s+case\s+of\b(?!(?:\s+(?:a|an|the)\s+)?"
    r"(?:case[- ]control|cohort|series|study|trial)\b)",
    r"\bsingle\s+(?:patient|case)\b",
    r"\bone\s+(?:patient|case)\b",
    r"\b(?:two|three|four|five|six|seven|eight|nine|ten)\s+"
    r"(?:patients|cases)\b",
    r"\bseries\s+of\s+(?:\d+\s+)?(?:patients|cases)\b",
    r"\bsmall\s+(?:group|series|number)\s+of\s+(?:patients|cases|individuals)\b",
    r"\b(?:rare|unusual|atypical|unique)\s+"
    r"(?:presentation|manifestation|case|occurrence)\b",
    r"\bcase[- ]based\b",
    r"\b(?:the|this)\s+patient(?:'s|s')?\s+"
    r"(?:history|presentation|symptoms?|diagnosis|treatment|course|"
    r"follow[- ]up|management|outcome)\b",
    r"\b(?:patient|case)\s+"
    r"(?:history|presentation|symptoms?|diagnosis|treatment|course|"
    r"follow[- ]up|management)\b",
    r"\b(?:the|this)\s+patient\s+"
    r"(?:was|were|presented|admitted|underwent|developed|experienced|"
    r"received|recovered|died)\b",
    r"\bwas\s+(?:admitted|diagnosed|treated|managed)\s+(?:with|for|at|in)\b",
    r"\b(?:complete|partial)\s+(?:remission|recovery)\b",
]

_REVIEW_STRONG_PATTERNS = [
    r"\bsystematic\s+(?:literature\s+)?reviews?\b",
    r"\bscoping\s+(?:literature\s+)?reviews?\b",
    r"\bumbrella\s+(?:literature\s+)?reviews?\b",
    r"\bbibliometric\s+(?:analys(?:is|es)|stud(?:y|ies)|reviews?)\b",
    r"\bcochrane\s+reviews?\b",
    r"\breview\s+protocols?\b",
    r"\bmeta[- ]synthes(?:is|es)\b",
    # A narrative review may take case reports as its subject matter.  Without
    # this guard the direct case-report cue would win over the review label.
    r"\breviews?\s+of\s+(?:(?:the|all|published|reported|available|existing|"
    r"previous|literature\s+of)\s+){0,4}case reports?\b",
    r"\b(?:we|this\s+(?:article|paper|review|study))\s+reviews?\s+"
    r"(?:(?:the|all|published|reported|available|existing|previous)\s+){0,4}"
    r"case reports?\b",
]

_META_ANALYSIS_PATTERNS = [
    r"\bmeta[- ]?analys(?:is|es)\b",
]

_REVIEW_LABEL_PATTERNS = [
    r"^\s*(?:a\s+|an\s+)?reviews?\b"
    r"(?!\s+of\s+(?:\d+|our|the\s+(?:\d+|following))\b"
    r"[^:.]{0,40}\b(?:cases?|patients?|records?|charts?)\b)",
    r"\bthe\s+(?:present|current)\s+review\b",
    r"\bthis\s+review\b",
    r"\b(?:this|the)\s+(?:article|paper)\s+is\s+(?:a|an)\s+"
    r"(?:review|overview)\b",
    r"\bthis\s+(?:article|paper)\s+reviews?\b",
    r"\b(?:this|the)\s+(?:article|paper)\s+"
    r"(?:presents?|provides?|offers?|gives?)\s+(?:a\s+|an\s+)?"
    r"(?:comprehensive\s+|detailed\s+|exhaustive\s+|concise\s+|brief\s+|"
    r"focused\s+|targeted\s+|updated\s+|recent\s+|systematic\s+|"
    r"narrative\s+|scoping\s+|integrative\s+|critical\s+|mapping\s+|"
    r"rapid\s+|mini\s+|literature\s+)?"
    r"(?:review|overview)\b",
    r"\bwe\s+review\b",
    r"\breview\s+of\s+(?:the\s+)?literature\b",
    r"\banalysis\s+of\s+(?:the\s+)?literature\b",
    r"\bsurvey\s+of\s+(?:the\s+)?literature\b",
    r"\bwe\s+surveyed\s+(?:the\s+)?(?:literature|evidence|field)\b",
    r"\bwe\s+(?:analy[sz]ed|examined|assessed)\s+(?:the\s+)?literature\b",
    r"\boverview\s+of\s+(?:the\s+)?(?:literature|evidence|field|topic)\b",
    r"\breview\s+of\s+reviews\b",
    r"\breview\s+articles?\b",
    r"\b(?:literature|narrative|integrative|critical|mapping|rapid|mini|"
    r"comprehensive|detailed|exhaustive)\s+reviews?\b",
    r"\bstate[- ]of[- ]the[- ]art\s+reviews?\b",
    r"\breviewed\s+the\s+literature\b",
    r"\bwe\s+(?:provide|present|offer|give|report)\s+(?:a\s+|an\s+)?"
    r"(?:comprehensive\s+|detailed\s+|exhaustive\s+|systematic\s+|"
    r"narrative\s+|scoping\s+|integrative\s+|critical\s+|mapping\s+|"
    r"rapid\s+|mini\s+|literature\s+)?"
    r"(?:review|overview)\b",
    r"\bwe\s+(?:conduct|conducted|carry\s+out|carried\s+out|perform|"
    r"performed)\s+(?:a\s+|an\s+)?"
    r"(?:systematic\s+|narrative\s+|scoping\s+|integrative\s+|"
    r"critical\s+|mapping\s+|rapid\s+|mini\s+|literature\s+)?"
    r"(?:review|analysis)\b",
    r"(?:^|[;,|])\s*reviews?\s*(?:$|[;,|])",
]

_REVIEW_METHOD_PATTERNS = [
    r"\bPRISMA\b",
    r"\bPROSPERO\b",
    r"\b(?:literature|database|structured|systematic|comprehensive|"
    r"electronic)\s+search(?:es)?\b",
    r"\bsearch(?:es)?\s+of\s+(?:the\s+)?"
    r"(?:literature|databases?|PubMed|MEDLINE|Scopus|Web\s+of\s+Science|"
    r"Embase|Cochrane(?:\s+Library)?|Google\s+Scholar)\b",
    r"\b(?:searched|searching)\s+"
    r"(?:the\s+)?(?:literature|databases?|PubMed|MEDLINE|Scopus|"
    r"Web\s+of\s+Science|Embase|Cochrane|Google\s+Scholar)\b",
    r"\b(?:PubMed|MEDLINE|Scopus|Web\s+of\s+Science|Embase|Cochrane(?:\s+Library)?|"
    r"Google\s+Scholar|PsycINFO|CINAHL)\b[^.]{0,140}?"
    r"\b(?:were\s+searched|was\s+searched|searched)\b",
    r"\bwe\s+searched\s+(?:the\s+)?(?:literature|databases?|electronic\s+databases?|"
    r"bibliographic\s+databases?|PubMed|MEDLINE|Scopus|Web\s+of\s+Science|"
    r"Embase|Cochrane(?:\s+Library)?|Google\s+Scholar)\b",
    r"\b(?:records|studies|articles|papers|trials|citations)\s+were\s+"
    r"(?:screened|included|excluded|retrieved)\b",
    r"\bwe\s+(?:screened|included|excluded)\s+"
    r"(?:the\s+)?(?:\d+\s+)?(?:titles|abstracts|records|articles|studies|"
    r"papers|trials|citations)\b",
    r"\bwe\s+(?:extracted|charted)\s+(?:the\s+)?(?:data|information)\b",
    r"\bwe\s+(?:synthesi[sz]e|synthesi[sz]ed|pooled)\s+(?:the\s+)?"
    r"(?:data|evidence|findings|literature|results)\b",
    r"\bwe\s+(?:summari[sz]e|summari[sz]ed)\s+(?:the\s+)?"
    r"(?:literature|evidence)\b",
    r"\bdata\s+(?:were|was)\s+"
    r"(?:extracted|synthesi[sz]ed|pooled|charted|tabulated|summari[sz]ed)\b",
    r"\b(?:data\s+extraction|study\s+selection|evidence\s+synthesis|"
    r"literature\s+synthesis)\b",
    r"\b(?:literature|evidence)\s+(?:synthesis|summary|summarization)\b",
    r"\b(?:narrative|thematic)\s+synthesis\b",
    r"\b(?:inclusion|exclusion|eligibility)\s+criteria\b[^.]{0,80}"
    r"\b(?:studies|articles|papers|records|trials|citations)\b",
    r"\b(?:studies|articles|papers|records|trials|citations)\b[^.]{0,80}"
    r"\b(?:inclusion|exclusion|eligibility)\s+criteria\b",
]

_ORIGINAL_DESIGN_PATTERNS = [
    r"^\s*(?:a\s+|an\s+)?(?:original|research)\s+"
    r"(?:articles?|research|stud(?:y|ies)|papers?)\b",
    r"(?:^|[;,|])\s*(?:original\s+(?:article|research|paper)|"
    r"research\s+(?:article|paper))\s*(?:$|[;,|])",
    r"\brandomi[sz]ed\b[^.]{0,80}\btrials?\b",
    r"\bclinical\s+trials?\b",
    r"\bprospective\s+(?:cohort\s+)?stud(?:y|ies)\b",
    r"\bretrospective\s+(?:cohort\s+)?stud(?:y|ies)\b",
    r"\bretrospective\s+(?:chart|record|medical\s+record)\s+review\b",
    r"\blongitudinal\s+(?:stud(?:y|ies)|cohort)\b",
    r"\bcross[- ]sectional\s+(?:stud(?:y|ies)|survey)\b",
    r"\bcase[- ]control\s+stud(?:y|ies)\b",
    r"\bcohort\s+stud(?:y|ies)\b",
    r"\bobservational\s+stud(?:y|ies)\b",
    r"\bmulticent(?:er|re)\s+stud(?:y|ies)\b",
    r"\bmulti[- ]centric\s+stud(?:y|ies)\b",
    r"\bpopulation[- ]based\s+(?:stud(?:y|ies)|cohort)\b",
    r"\bpilot\s+(?:stud(?:y|ies)|trials?)\b",
    r"\bvalidation\s+stud(?:y|ies)\b",
    r"\bsurvey\s+(?:stud(?:y|ies)|research|analysis)\b",
    r"\b(?:in\s+vivo|in\s+vitro|ex\s+vivo)\b",
    r"\bexperimental\s+(?:stud(?:y|ies)|design|setup)\b",
    r"\bsimulation\s+stud(?:y|ies)\b",
    r"\b(?:experiments?|simulations?)\b",
    r"\b(?:theoretical|mathematical|computational)\s+"
    r"model(?:s|ling|ing)?\b",
    r"\b(?:novel|new)\s+(?:algorithm|method|model|framework|approach)\b",
    r"\b(?:machine[- ]learning|deep[- ]learning|neural\s+network|"
    r"artificial\s+intelligence)\s+"
    r"(?:model|models|algorithm|algorithms|classifier|classifiers|"
    r"approach|framework|method|methods|network|networks)\b",
    r"\bwe\s+conducted\s+(?:a\s+|an\s+)?survey\b",
]

_CASE_CONTROL_PATTERNS = [
    r"\bcase[- ]control\b",
]

_ORIGINAL_METHOD_PATTERNS = [
    r"\bn\s*=\s*\d+\b",
    r"\b(?:sample|cohort|study|group|series)\s+size\b",
    r"\bsample\s+of\s+\d+\b",
    r"\b\d+\s+(?:patients|participants|subjects|animals|specimens|samples)\s+"
    r"(?:were|was)\s+(?:enrolled|enroled|recruited|randomi[sz]ed|included|"
    r"analy[sz]ed|tested|assessed|evaluated|followed|monitored)\b",
    r"\b(?:patients|participants|subjects|animals)\s+were\s+"
    r"(?:enrolled|enroled|recruited|randomi[sz]ed|included|analy[sz]ed|"
    r"tested|assessed|evaluated|followed|monitored)\b",
    r"\bdata\s+(?:were|was)\s+"
    r"(?:collected|obtained|measured|analy[sz]ed|generated)\b",
    r"\bwe\s+(?:investigated|measured|collected|obtained|recruited|"
    r"enrolled|included|excluded|analy[sz]ed|assessed|evaluated|"
    r"followed|monitored|randomi[sz]ed|tested|validated|developed|"
    r"designed|proposed|simulated|modeled|modelled|generated|"
    r"trained|fitted)\b",
    r"\bwe\s+surveyed\s+(?:\d+\s+)?(?:participants|respondents|patients|"
    r"physicians|clinicians|nurses|students|residents|surgeons|"
    r"caregivers|professionals|specialists)\b",
    r"\bwe\s+administered\s+(?:a\s+|an\s+|the\s+)?"
    r"(?:survey|questionnaire)\b",
    r"\b(?:participants|respondents|patients|physicians|clinicians|"
    r"nurses|students)\s+completed\s+(?:a\s+|an\s+|the\s+)?"
    r"(?:survey|questionnaire)\b",
    r"\bwe\s+(?:conducted|performed|ran)\s+(?:an?\s+)?experiments?\b",
    r"\b(?:simulations?|experiments?)\s+were\s+"
    r"(?:run|performed|conducted|carried\s+out)\b",
    r"\bstatistical\s+analys(?:is|es)\b",
    r"\btests?\s+of\s+significance\b",
    r"\bp\s*[<>=]\s*0?\.\d+\b",
    r"\b(?:training|validation|test)\s+(?:cohort|set|dataset|data\s+set)\b",
    r"\b(?:validation|training)\s+sets?\b",
    r"\b(?:primary|empirical|experimental)\s+data\b",
    r"\bempirical\s+stud(?:y|ies)\b",
    r"\b(?:models?|algorithms?|classifiers?)\s+(?:were|was)\s+"
    r"(?:trained|validated|tested|fitted)\b",
    r"\b(?:survey|questionnaire)\s+(?:was|were)\s+"
    r"(?:administered|completed)\b",
]

_SIGNAL_PATTERNS = [
    ("meta", _META_ANALYSIS_PATTERNS),
    ("strong_review", _REVIEW_STRONG_PATTERNS),
    ("case_control", _CASE_CONTROL_PATTERNS),
    ("direct_case", _CASE_DIRECT_PATTERNS),
    ("review_label", _REVIEW_LABEL_PATTERNS),
    ("review_method", _REVIEW_METHOD_PATTERNS),
    ("original_design", _ORIGINAL_DESIGN_PATTERNS),
    ("case_method", _CASE_METHOD_PATTERNS),
    ("original_method", _ORIGINAL_METHOD_PATTERNS),
]


def _matches_any(text: str, patterns: list[str]) -> bool:
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in patterns)


def _coerce_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple, set)):
        return "; ".join(str(item) for item in value if item)
    return str(value)


def _text_sources(abstract, title, keywords):
    for source, value in (
        ("abstract", abstract),
        ("title", title),
        ("keywords", keywords),
    ):
        text = _coerce_text(value)
        if text.strip():
            yield source, text


def _first_rule_match(sources, rules):
    for source, text in sources:
        for system_name, patterns in rules:
            if _matches_any(text, patterns):
                return system_name, source
    return None, None


def _strip_protocol_references(text: str) -> str:
    """Remove phrases where a protocol is merely the object of study."""
    for pattern in _PROTOCOL_REFERENCE_PATTERNS:
        text = re.sub(pattern, " ", text, flags=re.IGNORECASE)
    return text


def _is_protocol(abstract: str, title: str) -> bool:
    title_text = _strip_protocol_references(title) if title else ""
    abstract_text = _strip_protocol_references(abstract) if abstract else ""
    if title_text and _matches_any(title_text, _PROTOCOL_TITLE_PATTERNS):
        return True
    if abstract_text:
        if _matches_any(abstract_text, _PROTOCOL_ABSTRACT_PATTERNS):
            return True
        if re.search(r"\bprotocol\b", abstract_text, re.IGNORECASE) and _matches_any(
            abstract_text, _PLANNED_FUTURE_PATTERNS
        ):
            return True
    return False


def _guess_study_type(sources) -> tuple[str | None, str | None]:
    found: dict[str, str | None] = {name: None for name, _ in _SIGNAL_PATTERNS}
    for source, text in sources:
        for name, patterns in _SIGNAL_PATTERNS:
            if found[name] is None and _matches_any(text, patterns):
                found[name] = source

    direct_case = found["direct_case"]
    # A direct case report with an accompanying review label/method is still a
    # clinical case ("Case report and review of the literature").  A systematic
    # review of case reports, by contrast, has stronger review evidence above.
    if found["meta"]:
        return "review_publication", found["meta"]
    if found["strong_review"]:
        return "review_publication", found["strong_review"]
    if found["case_control"]:
        return "original", found["case_control"]
    if direct_case and (found["review_label"] or found["review_method"]):
        return "clinical", direct_case
    if direct_case:
        return "clinical", direct_case
    if found["review_label"]:
        return "review_publication", found["review_label"]
    if found["review_method"]:
        return "review_publication", found["review_method"]
    if found["original_design"]:
        return "original", found["original_design"]
    if found["case_method"]:
        return "clinical", found["case_method"]
    if found["original_method"]:
        return "original", found["original_method"]
    return None, None


def guess_from_text(
    abstract: str | None,
    title: str | None,
    keywords: str | None = None,
) -> tuple[str | None, str | None]:
    """Return ``(systemName, source)`` from abstract, title and keywords.

    Keywords are accepted as a semicolon-separated string or any iterable of
    strings.  The source is the field that supplied the deciding evidence;
    abstract is checked before title, then keywords.
    """
    sources = list(_text_sources(abstract, title, keywords))
    if not sources:
        return None, None

    # Errata, letters and editorials remain explicit forms checked source-first.
    system_name, source = _first_rule_match(sources, _SPECIAL_TEXT_RULES)
    if system_name:
        return system_name, source

    abstract_text = _coerce_text(abstract)
    title_text = _coerce_text(title)
    if _is_protocol(abstract_text, title_text):
        return None, None

    system_name, source = _guess_study_type(sources)
    if system_name:
        return system_name, source

    # Short "Abstract" labels are valid in titles and keyword lists, but the
    # abstract field itself often starts with that heading and is not evidence
    # of an abstract-type publication.
    form_sources = [(name, text) for name, text in sources if name != "abstract"]
    system_name, source = _first_rule_match(form_sources, _ABSTRACT_FORM_RULES)
    if system_name:
        return system_name, source

    # Proceedings/meeting labels are used only when no study signal was found.
    return _first_rule_match(sources, _LOW_PRIORITY_TEXT_RULES)


def resolve_publication_type(state) -> None:
    """Resolve and record the target publication type on ``state``.

    Sets ``publication_type_source`` unconditionally and sets
    ``new_publication_type`` only when the XML needs an insert or rewrite.
    """
    target = None
    source = None

    # 1. WoS may settle the type before any lookup: Meeting Abstract overrides
    #    everything, and an existing Abstract confirmed as Abstract is a no-op.
    if publication_type_decided_by_wos(state):
        target, source = "abstractExtended", "wos"
    else:
        # 2. PubMed is authoritative whenever it supplies a recognized type.
        target = map_pubmed_types(state.pubmed_types)
        if target:
            source = "pubmed"
        else:
            # 3. Consolidated WoS / Scopus document type.
            target, source = consolidate_wos_scopus(
                state.wos_types, state.scopus_types
            )
            if not target:
                # 4. Specific OpenAlex work type (generic ``article`` ignored).
                target = map_openalex_types(state.openalex_types)
                if target:
                    source = "openalex"
            if not target:
                # 5. Preserve what PSIR already carries.  A recognized or
                #    unsupported existing type is stronger evidence than a
                #    heuristic guess; only authoritative source lookups above
                #    may replace it.  This also protects an existing Abstract
                #    when the WoS document type was not fetched (for example,
                #    because paid tiers were skipped for an enriched record).
                if state.existing_publication_type in PUBLICATION_TYPES:
                    target = state.existing_publication_type
                    source = "existing"
                elif state.existing_publication_type_present:
                    # Unknown/unsupported existing type: leave it untouched
                    # rather than silently replacing a manual choice.
                    state.publication_type_source = "existing"
                    return
                else:
                    # 6. Abstract/title/keyword cues fill only an absent type.
                    abstract = state.new_abstractEN or state.existing_abstractEN or ""
                    keywords_parts = []
                    keyword_text = state.new_keywordsEN or state.existing_keywordsEN
                    if keyword_text:
                        keywords_parts.append(keyword_text)
                    if state.new_keywords_plus:
                        keywords_parts.append("; ".join(state.new_keywords_plus))
                    keywords = "; ".join(keywords_parts)
                    target, source = guess_from_text(
                        abstract, state.title, keywords
                    )

    if not target:
        # 7. No evidence and nothing present: leave blank.  An absent
        #    classification is preferable to an incorrect default.
        state.publication_type_source = "unresolved"
        return

    state.publication_type_source = source

    same_system = state.existing_publication_type == target
    if same_system and state.existing_publication_type_correct:
        state.actions.append(f"pubtype_keep:{target}")
        return

    if same_system:
        state.actions.append("pubtype_canonicalize")
    elif not state.existing_publication_type_present:
        state.actions.append(f"pubtype_insert:{source}")
    else:
        state.actions.append(f"pubtype_replace:{source}")

    state.new_publication_type = target


__all__ = [
    "map_pubmed_types",
    "map_wos_types",
    "map_scopus_types",
    "map_openalex_types",
    "consolidate_wos_scopus",
    "is_wos_meeting_abstract",
    "publication_type_decided_by_wos",
    "guess_from_text",
    "resolve_publication_type",
]
