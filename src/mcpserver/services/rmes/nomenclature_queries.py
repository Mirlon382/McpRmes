"""The fixed-shape queries behind the catalog tools, and the readers that turn answers into records.

Pure: query text in, records out. No client, no state, no I/O -- the service owns the transport, so
everything here can be checked without reaching RMES.

Each builder assumes its interpolated values are already safe. The graph URIs and the scheme name are
`pattern`-checked against the IRI grammar in `models/rmes.py`; the free-text term is escaped by
`escape_literal`, which is the only place a caller's text enters a query.
"""

import re
from typing import Any, Literal

from ...models.rmes import (
    ConceptMatch,
    HierarchyNode,
    ReportAttribute,
    SchemeInfo,
    SchemeLevel,
    SearchConceptsOutput,
)

# Every query in this module shares one prologue, so a builder never has to remember which prefixes
# the store expects. Declared as a constant rather than repeated: a missing prefix is a syntax error
# the caller would see as our bug.
PREFIXES = (
    "PREFIX skos: <http://www.w3.org/2004/02/skos/core#>\n"
    "PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>\n"
    "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n"
    "PREFIX dcterms: <http://purl.org/dc/terms/>\n"
    "PREFIX dce: <http://purl.org/dc/elements/1.1/>\n"
    "PREFIX xkos: <http://rdf-vocabulary.ddialliance.org/xkos#>\n"
    "PREFIX sdmx-mm: <http://www.w3.org/ns/sdmx-mm#>\n"
)

RDF_FIRST = "http://www.w3.org/1999/02/22-rdf-syntax-ns#first"
RDF_REST = "http://www.w3.org/1999/02/22-rdf-syntax-ns#rest"
RDF_NIL = "http://www.w3.org/1999/02/22-rdf-syntax-ns#nil"

QUALITY_REPORT_GRAPH_PREFIX = "http://rdf.insee.fr/graphes/qualite/rapport/"
SIMS_REFERENCE_GRAPH = "http://rdf.insee.fr/graphes/qualite/simsv2fr"
OPERATIONS_GRAPH = "http://rdf.insee.fr/graphes/operations"

# `id.insee.fr/qualite/attribut/2278/S.3.1` -> `id.insee.fr/qualite/simsv2fr/attribut/S.3.1`: the
# label of a per-report attribute lives on the shared attribute, one path segment up.
REPORT_ATTRIBUTE_PATTERN = re.compile(r"^https?://[^/]+/qualite/attribut/[^/]+/(.+)$")

# How many candidates one search fetches before ranking. Ten times the requested page, capped by the
# catalog budget: enough to promote an exact match found deep in the answer, cheap enough to send.
SEARCH_OVERSCAN = 10


# French accents, folded in the query as well as in the term: a model asked about "chomage" must find
# "chômage", and the store has no normalised label to match against. The endpoint has no TRIM() and no
# unaccent function, so the fold is a REPLACE chain -- sixteen of them, which is why the search is
# slower than a plain CONTAINS (0.6s -> 3.4s on 43 graphs).
ACCENT_FOLDS: tuple[tuple[str, str], ...] = (
    ("é", "e"),
    ("è", "e"),
    ("ê", "e"),
    ("ë", "e"),
    ("à", "a"),
    ("â", "a"),
    ("ä", "a"),
    ("ù", "u"),
    ("û", "u"),
    ("ü", "u"),
    ("ô", "o"),
    ("ö", "o"),
    ("î", "i"),
    ("ï", "i"),
    ("ç", "c"),
    ("œ", "oe"),
    ("æ", "ae"),
)


def fold_expression(variable: str) -> str:
    """A SPARQL expression that lower-cases and strips the accents from `variable`."""
    expression = f"LCASE(STR({variable}))"
    for accented, plain in ACCENT_FOLDS:
        expression = f'REPLACE({expression}, "{accented}", "{plain}")'
    return expression


def fold_term(text: str) -> str:
    """The term as `fold_expression` would leave it, so both sides of CONTAINS are comparable."""
    folded = text.lower()
    for accented, plain in ACCENT_FOLDS:
        folded = folded.replace(accented, plain)
    return folded


def escape_literal(text: str) -> str:
    """Escape a value for inside a double-quoted SPARQL string.

    Backslashes first: escaping them after the quotes would double the backslash that escapes a quote
    and leave the string unterminated.
    """
    return text.replace("\\", "\\\\").replace('"', '\\"')


# The year-series (eap2017..eap2025, emb2018..emb2026) republish the same concepts yearly: the same
# code and label in five editions is one result a caller wants to see once.
YEAR_SUFFIX_PATTERN = re.compile(r"(?<=\D)\d{4}$")


def family_of(scheme_name: str) -> str:
    """`eap2024` -> `eap`; `naf2025` -> `naf`. Used only to collapse year-series duplicates."""
    return YEAR_SUFFIX_PATTERN.sub("", scheme_name)


def short_graph_name(graph_uri: str) -> str:
    """`.../graphes/codes/naf2025` -> `naf2025`: what a caller calls the nomenclature."""
    return graph_uri.rstrip("/").rsplit("/", 1)[-1]


def level_of(concept_uri: str) -> str | None:
    """Read the level name off a concept URI.

    Codes sit at `<scheme>/<level>/<code>`, so the segment before the code names the level. The level
    nodes themselves live at `/concepts/<scheme>/<level>` and carry the label; when a concept URI has
    that shape the last segment is the level.
    """
    parts = concept_uri.rstrip("/").split("/")
    if "/concepts/" in concept_uri:
        return parts[-1] if len(parts) > 1 else None
    return parts[-2] if len(parts) >= 3 else None


# ----------------------------------------------------------------------------------------------------------------------
# search_concepts
# ----------------------------------------------------------------------------------------------------------------------


def build_concept_search_query(graph_uris: list[str], term: str, lang: str, fetch_limit: int) -> str:
    """Search prefLabels and altLabels for a case-insensitive fragment, across the given graphs.

    No edition filter here: the query cannot know which schemes are current, so it fetches by label
    length (a cheap, deterministic order) and `parse_concept_matches` ranks afterwards, with the
    issue dates read once for the whole store.
    """
    values = " ".join(f"<{graph_uri}>" for graph_uri in graph_uris)
    needle = escape_literal(fold_term(term))
    return (
        PREFIXES
        + f"""
SELECT ?g ?c ?label ?code ?kind WHERE {{
  VALUES ?g {{ {values} }}
  GRAPH ?g {{
    ?c a skos:Concept .
    {{
      ?c skos:prefLabel ?label .
      FILTER(lang(?label) = "{lang}")
      BIND("prefLabel" AS ?kind)
    }} UNION {{
      ?c skos:altLabel ?label .
      FILTER(lang(?label) = "{lang}")
      BIND("altLabel" AS ?kind)
    }}
    OPTIONAL {{ ?c skos:notation ?code }}
    FILTER(CONTAINS({fold_expression("?label")}, "{needle}"))
  }}
}}
ORDER BY STRLEN(STR(?label)) ?label
LIMIT {fetch_limit}
"""
    )


def score_match(label: str, term: str) -> int:
    """3 for an exact label, 2 for a label that starts with the term, 1 for one that contains it."""
    normalised_label = label.strip().lower()
    needle = term.strip().lower()
    if normalised_label == needle:
        return 3
    if normalised_label.startswith(needle):
        return 2
    return 1


def build_scheme_issued_query() -> str:
    """The issue date of every scheme, per graph: one small answer that ranks editions by currency.

    Read once and cached, because it is a property of the store rather than of a query. `xkos:after`
    would be the structural way to know which edition is current, but its chain has gaps (CPF rev. 1
    has no successor link), while every scheme carries `dcterms:issued`.
    """
    return (
        PREFIXES
        + """
SELECT ?g ?issued WHERE {
  GRAPH ?g { ?s a skos:ConceptScheme ; dcterms:issued ?issued }
}
"""
    )


def parse_scheme_issued(bindings: list[dict[str, Any]]) -> dict[str, str]:
    """Graph URI -> the newest issue date among the schemes it publishes."""
    issued: dict[str, str] = {}
    for binding in bindings:
        graph = binding["g"]["value"]
        value = binding["issued"]["value"]
        if value > issued.get(graph, ""):
            issued[graph] = value
    return issued


def issued_rank(issued: str | None) -> int:
    """`2027-01-01T00:00:00` -> 20270101, so an edition date can be compared as a number.

    A missing date ranks below every real one, which is what "undated scheme, show it last" means.
    """
    digits = "".join(char for char in (issued or "")[:10] if char.isdigit())
    return int(digits) if len(digits) >= 8 else 0


def parse_concept_matches(
    bindings: list[dict[str, Any]],
    term: str,
    lang: Literal["fr", "en"],
    limit: int,
    issued_by_graph: dict[str, str] | None = None,
) -> SearchConceptsOutput:
    """Rank the answer by score, then by label length, then by scheme, and cut it to the page size.

    Within one score, the newest edition comes first, then the shortest label. "Houille" is an exact
    label in CPF rev.1, rev.2 and 2025 alike; without the issue date a page of five would be filled
    by whichever edition the store returned first.
    """
    matches: list[ConceptMatch] = []
    seen: set[tuple[str, str]] = set()

    for binding in bindings:
        graph_uri = binding["g"]["value"]
        concept_uri = binding["c"]["value"]
        # The same concept can appear twice: a prefLabel and an altLabel both matching. Keep the
        # better-scoring row, which means dropping the altLabel one.
        key = (graph_uri, concept_uri)
        label = binding["label"]["value"]
        match = ConceptMatch(
            scheme=short_graph_name(graph_uri),
            graph=graph_uri,
            uri=concept_uri,
            code=binding.get("code", {}).get("value"),
            label=label,
            level=level_of(concept_uri),
            matched_on=binding["kind"]["value"],
            scheme_issued=(issued_by_graph or {}).get(graph_uri),
            score=score_match(label, term),
        )
        if key in seen:
            existing = next(item for item in matches if (item.graph, item.uri) == key)
            if match.score > existing.score:
                matches[matches.index(existing)] = match
            continue
        seen.add(key)
        matches.append(match)

    matches.sort(
        key=lambda item: (
            -item.score,
            -issued_rank(item.scheme_issued),
            len(item.label),
            item.scheme,
            item.label,
        )
    )

    # Collapse the year-series: `eap2017`..`eap2025` hold the same code with the same label, and a
    # page of five would otherwise be five editions of one product and no other classification.
    # The newest edition survives, because the sort already put it first.
    collapsed: list[ConceptMatch] = []
    seen_family_codes: set[tuple[str, str, str]] = set()
    for match in matches:
        key = (
            family_of(match.scheme),
            match.code or match.uri,
            match.label.strip().lower(),
        )
        if key in seen_family_codes:
            continue
        seen_family_codes.add(key)
        collapsed.append(match)

    truncated = len(collapsed) > limit
    return SearchConceptsOutput(
        query=term,
        lang=lang,
        count=min(len(collapsed), limit),
        truncated=truncated,
        matches=collapsed[:limit],
    )


# ----------------------------------------------------------------------------------------------------------------------
# describe_scheme
# ----------------------------------------------------------------------------------------------------------------------


def build_scheme_properties_query(graph_uri: str) -> str:
    """Every triple of every ConceptScheme in one graph."""
    return (
        PREFIXES
        + f"""
SELECT ?s ?p ?o WHERE {{
  GRAPH <{graph_uri}> {{
    ?s a skos:ConceptScheme .
    ?s ?p ?o .
  }}
}}
"""
    )


def build_scheme_counts_query(graph_uri: str) -> str:
    """How many concepts each scheme in the graph holds, by `skos:inScheme`."""
    return (
        PREFIXES
        + f"""
SELECT ?s (COUNT(DISTINCT ?c) AS ?n) WHERE {{
  GRAPH <{graph_uri}> {{
    ?s a skos:ConceptScheme .
    OPTIONAL {{ ?c skos:inScheme ?s }}
  }}
}}
GROUP BY ?s
"""
    )


def build_levels_query(graph_uri: str) -> str:
    """Every rdf:List edge in the graph, with the item's label when it has one.

    The whole list structure comes back rather than the answer for one scheme, because walking it
    needs `rdf:first`/`rdf:rest` and a bounded single query is simpler to reason about than a
    property path this endpoint may or may not optimise.
    """
    return (
        PREFIXES
        + f"""
SELECT ?node ?rest ?item ?itemLabel WHERE {{
  GRAPH <{graph_uri}> {{
    ?node rdf:rest ?rest .
    OPTIONAL {{
      ?node rdf:first ?item .
      OPTIONAL {{
        ?item skos:prefLabel ?itemLabel .
        FILTER(lang(?itemLabel) = "fr")
      }}
    }}
  }}
}}
"""
    )


def walk_level_list(
    start: str,
    edges: dict[str, tuple[str | None, str | None]],
    labels: dict[str, str],
) -> list[SchemeLevel]:
    """Turn the rdf:List starting at `start` into an ordered, bounded list of levels.

    A malformed list (a cycle, or a node that disappears) stops the walk rather than raising: the
    scheme is then reported with the levels that could be read, which is more useful than an error.
    """
    levels: list[SchemeLevel] = []
    node: str | None = start
    visited: set[str] = set()
    while node and node != RDF_NIL and node not in visited and len(levels) < 16:
        visited.add(node)
        item, rest = edges.get(node, (None, None))
        if item:
            levels.append(
                SchemeLevel(
                    position=len(levels) + 1,
                    label=labels.get(item),
                    uri=item,
                )
            )
        node = rest
    return levels


def parse_schemes(
    property_bindings: list[dict[str, Any]],
    count_bindings: list[dict[str, Any]],
    level_bindings: list[dict[str, Any]],
    lang_labels: tuple[str, str] = ("fr", "en"),
) -> list[SchemeInfo]:
    """Fold the three answers into one record per scheme."""
    counts = {binding["s"]["value"]: int(binding["n"]["value"]) for binding in count_bindings}

    edges: dict[str, tuple[str | None, str | None]] = {}
    item_labels: dict[str, str] = {}
    for binding in level_bindings:
        node = binding["node"]["value"]
        rest = binding.get("rest", {}).get("value")
        item = binding.get("item", {}).get("value")
        edges[node] = (item, rest)
        if item and binding.get("itemLabel", {}).get("value"):
            item_labels[item] = binding["itemLabel"]["value"]

    by_scheme: dict[str, dict[str, Any]] = {}
    for binding in property_bindings:
        scheme_uri = binding["s"]["value"]
        entry = by_scheme.setdefault(
            scheme_uri,
            {
                "alt_labels": [],
                "top_concepts": 0,
                "levels_start": None,
            },
        )
        predicate = binding["p"]["value"]
        value = binding["o"]["value"]
        literal_lang = binding["o"].get("xml:lang")

        if predicate.endswith("#prefLabel"):
            if literal_lang == lang_labels[0]:
                entry["label_fr"] = value
            elif literal_lang == lang_labels[1]:
                entry["label_en"] = value
        elif predicate.endswith("#altLabel"):
            entry["alt_labels"].append(value)
        elif predicate == "http://purl.org/dc/elements/1.1/description":
            if literal_lang == lang_labels[0]:
                entry["description_fr"] = value
            elif literal_lang == lang_labels[1]:
                entry["description_en"] = value
        elif predicate == "http://purl.org/dc/terms/issued":
            entry["issued"] = value
        elif predicate == "http://purl.org/pav/lastRefreshedOn":
            entry["last_refreshed"] = value
        elif predicate.endswith("#disseminationStatus"):
            entry["dissemination_status"] = value.rsplit("/", 1)[-1]
        elif predicate == "http://rdf-vocabulary.ddialliance.org/xkos#after":
            entry["after"] = value
        elif predicate == "http://rdf-vocabulary.ddialliance.org/xkos#belongsTo":
            entry["belongs_to"] = value
        elif predicate == "http://rdf-vocabulary.ddialliance.org/xkos#levels":
            entry["levels_start"] = value
        elif predicate.endswith("#changeNote"):
            entry["change_note_uri"] = value
        elif predicate.endswith("#scopeNote"):
            entry["scope_note_uri"] = value
        elif predicate.endswith("#hasTopConcept"):
            entry["top_concepts"] += 1

    schemes: list[SchemeInfo] = []
    for scheme_uri, entry in by_scheme.items():
        levels = walk_level_list(entry["levels_start"], edges, item_labels) if entry["levels_start"] else []
        schemes.append(
            SchemeInfo(
                uri=scheme_uri,
                label_fr=entry.get("label_fr"),
                label_en=entry.get("label_en"),
                alt_labels=sorted(set(entry["alt_labels"])),
                # The store publishes these as HTML fragments (`<p>...</p>`): an LLM reads prose.
                description_fr=(strip_html(entry["description_fr"]) if entry.get("description_fr") else None),
                description_en=(strip_html(entry["description_en"]) if entry.get("description_en") else None),
                issued=entry.get("issued"),
                last_refreshed=entry.get("last_refreshed"),
                dissemination_status=entry.get("dissemination_status"),
                after=entry.get("after"),
                belongs_to=entry.get("belongs_to"),
                change_note_uri=entry.get("change_note_uri"),
                scope_note_uri=entry.get("scope_note_uri"),
                concept_count=counts.get(scheme_uri, 0),
                top_concept_count=entry["top_concepts"],
                levels=levels,
            )
        )
    # The scheme that holds the codes comes first: `typesPostes`-style helper schemes are typed
    # ConceptScheme too, and a caller reading the first entry should get the nomenclature.
    schemes.sort(key=lambda scheme: (-scheme.concept_count, scheme.uri))
    return schemes


# ----------------------------------------------------------------------------------------------------------------------
# get_quality_report
# ----------------------------------------------------------------------------------------------------------------------


def report_lookup_filters(target: str) -> list[str]:
    """SPARQL FILTER terms that match a report by identifier, by operation id, or by URI.

    A caller may say `2278` (the report), `s2277` (the operation), `2277` (same, without the prefix)
    or a full URI of either. Each form becomes its own term; the caller gets the report whichever
    one it used.
    """
    if target.startswith("http://") or target.startswith("https://"):
        return [f'STR(?r) = "{escape_literal(target)}"', f'STR(?target) = "{escape_literal(target)}"']

    bare = target.strip()
    with_prefix = bare if bare.startswith("s") else f"s{bare}"
    return [
        f'STR(?identifier) = "{escape_literal(bare)}"',
        f'STRENDS(STR(?target), "/{escape_literal(bare)}")',
        f'STRENDS(STR(?target), "/{escape_literal(with_prefix)}")',
    ]


def build_report_lookup_query(target: str) -> str:
    """Find the report graph and the target it documents."""
    filters = " || ".join(report_lookup_filters(target))
    return (
        PREFIXES
        + f"""
SELECT ?g ?r ?identifier ?target WHERE {{
  GRAPH ?g {{
    ?r a sdmx-mm:MetadataReport ;
       sdmx-mm:target ?target .
    OPTIONAL {{ ?r sdmx-mm:identifier ?id }}
    OPTIONAL {{ ?r <http://www.w3.org/ns/adms#identifier> ?admsId }}
    BIND(COALESCE(?id, ?admsId) AS ?identifier)
    FILTER({filters})
  }}
  FILTER(STRSTARTS(STR(?g), "{QUALITY_REPORT_GRAPH_PREFIX}"))
}}
LIMIT 5
"""
    )


def build_report_metadata_query(report_graph: str, report_uri: str) -> str:
    """The report's own triples: labels, dates, identifier, target."""
    return (
        PREFIXES
        + f"""
SELECT ?p ?o WHERE {{
  GRAPH <{report_graph}> {{
    <{report_uri}> ?p ?o .
  }}
}}
"""
    )


def build_report_attributes_query(report_graph: str) -> str:
    """Every attribute of the report, whether its value is a literal or a text node.

    The store uses two shapes. Eurostat SIMS attributes put the text straight on the attribute, with
    the attribute's own URI as the predicate. INSEE's SIMS-FR attributes point at a `dcmitype:Text`
    node holding `rdf:value` and a language. Both are normalised to (attribute, code, text, language)
    here, so a caller never sees the difference.
    """
    return (
        PREFIXES
        + f"""
SELECT ?a ?pred ?value ?langUri WHERE {{
  GRAPH <{report_graph}> {{
    ?a a sdmx-mm:ReportedAttribute ;
       sdmx-mm:metadataReport ?report .
    ?a ?pred ?o .
    FILTER(?pred NOT IN (<http://www.w3.org/ns/sdmx-mm#metadataReport>, rdf:type, rdfs:label))
    OPTIONAL {{
      ?o rdf:value ?inner .
      OPTIONAL {{ ?o dcterms:language ?langUri }}
    }}
    BIND(COALESCE(?inner, ?o) AS ?value)
    FILTER(isLiteral(?value))
  }}
}}
"""
    )


def build_attribute_labels_query(attribute_uris: list[str]) -> str:
    """Labels for the attribute codes, from the shared SIMS-FR reference graph."""
    values = " ".join(f"<{uri}>" for uri in attribute_uris)
    return (
        PREFIXES
        + f"""
SELECT ?a ?label WHERE {{
  GRAPH <{SIMS_REFERENCE_GRAPH}> {{
    VALUES ?a {{ {values} }}
    ?a rdfs:label ?label .
  }}
}}
"""
    )


def build_target_label_query(target_uri: str) -> str:
    """The human name of an operation or indicator a report points at."""
    return (
        PREFIXES
        + f"""
SELECT ?label WHERE {{ GRAPH <{OPERATIONS_GRAPH}> {{ <{target_uri}> skos:prefLabel ?label }} }}
LIMIT 5
"""
    )


def canonical_attribute_uri(attribute_uri: str) -> str:
    """The shared attribute URI a per-report SIMS-FR attribute borrows its label from."""
    match = REPORT_ATTRIBUTE_PATTERN.match(attribute_uri)
    if not match:
        return attribute_uri
    prefix = attribute_uri.split("/qualite/attribut/", 1)[0]
    return f"{prefix}/qualite/simsv2fr/attribut/{match.group(1)}"


def normalise_language(language: str | None) -> str:
    """`http://id.insee.fr/codes/langue/fr` and `fr` both mean `fr`."""
    if not language:
        return "und"
    return language.rsplit("/", 1)[-1].lower()


def clamp_text(text: str, limit: int) -> tuple[str, bool]:
    """Cut a value to the published budget, reporting whether anything was lost."""
    if len(text) <= limit:
        return text, False
    return text[: limit - 1].rstrip() + "\u2026", True


def strip_html(text: str) -> str:
    """Turn a SIMS HTML fragment into readable text, keeping paragraph and list breaks."""
    without_tags = re.sub(r"(?i)</(p|li|tr|h[1-6]|div)>", "\n", text)
    without_tags = re.sub(r"(?i)<br\s*/?>", "\n", without_tags)
    without_tags = re.sub(r"<[^>]+>", "", without_tags)
    without_tags = (
        without_tags.replace("&nbsp;", " ")
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&#39;", "'")
    )
    # Collapse the blank lines the tag stripping leaves behind, without touching single breaks.
    return re.sub(r"\n{3,}", "\n\n", without_tags).strip()


def parse_report_attributes(
    bindings: list[dict[str, Any]],
    labels: dict[str, str],
    text_format: str,
    max_chars: int,
) -> list[ReportAttribute]:
    """Merge the rows into one record per attribute code, with one value per language."""
    by_code: dict[str, ReportAttribute] = {}
    for binding in bindings:
        predicate = binding["pred"]["value"]
        # The code is the predicate's local name: the attribute's own URI in SIMS, the SIMS-FR
        # attribute in the INSEE shape.
        code = predicate.rstrip("/").rsplit("/", 1)[-1]
        language = normalise_language(binding.get("langUri", {}).get("value") or binding["value"].get("xml:lang"))
        raw = binding["value"]["value"]
        text = raw if text_format == "html" else strip_html(raw)
        text, truncated = clamp_text(text, max_chars)

        attribute = by_code.get(code)
        if attribute is None:
            attribute = ReportAttribute(
                code=code,
                label=labels.get(canonical_attribute_uri(predicate)),
                values={},
            )
            by_code[code] = attribute
        # Two rows for the same code and language happen when a value repeats; keep the longest,
        # which is the one that was not cut by the store.
        previous = attribute.values.get(language)
        if previous is None or len(text) > len(previous):
            attribute.values[language] = text
        attribute.truncated = attribute.truncated or truncated

    return sorted(by_code.values(), key=lambda attribute: _attribute_sort_key(attribute.code))


def _attribute_sort_key(code: str) -> tuple:
    """Order S.3.8 before S.3.10: split the parts and compare digits as numbers."""
    return tuple(int(part) if part.isdigit() else part for part in re.split(r"\.", code))


# ----------------------------------------------------------------------------------------------------------------------
# walk_hierarchy
# ----------------------------------------------------------------------------------------------------------------------


def build_code_lookup_query(graph_uri: str, code: str, lang: str = "fr") -> str:
    """Resolve a notation (or a full URI) to the concept(s) that carry it."""
    if code.startswith("http://") or code.startswith("https://"):
        selector = f"BIND(<{code}> AS ?c)"
    else:
        selector = f'?c skos:notation "{escape_literal(code)}"'
    return (
        PREFIXES
        + f"""
SELECT DISTINCT ?c ?code ?label WHERE {{
  GRAPH <{graph_uri}> {{
    {selector}
    OPTIONAL {{ ?c skos:notation ?code }}
    OPTIONAL {{
      ?c skos:prefLabel ?label .
      FILTER(lang(?label) = "{lang}")
    }}
  }}
}}
LIMIT 20
"""
    )


def build_children_query(graph_uri: str, parents: list[str], direction: str, lang: str = "fr") -> str:
    """One step of the walk: the children (`down`) or the parents (`up`) of the given nodes."""
    values = " ".join(f"<{uri}>" for uri in parents)
    edge = "?p skos:narrower ?c" if direction == "down" else "?p skos:broader ?c"
    return (
        PREFIXES
        + f"""
SELECT DISTINCT ?p ?c ?code ?label WHERE {{
  GRAPH <{graph_uri}> {{
    VALUES ?p {{ {values} }}
    {edge} .
    OPTIONAL {{ ?c skos:notation ?code }}
    OPTIONAL {{
      ?c skos:prefLabel ?label .
      FILTER(lang(?label) = "{lang}")
    }}
  }}
}}
"""
    )


def parse_nodes(bindings: list[dict[str, Any]], uri_key: str) -> dict[str, HierarchyNode]:
    """One node per URI found in the answer, with the code and label when the store had them."""
    nodes: dict[str, HierarchyNode] = {}
    for binding in bindings:
        uri = binding[uri_key]["value"]
        nodes[uri] = HierarchyNode(
            uri=uri,
            code=binding.get("code", {}).get("value"),
            label=binding.get("label", {}).get("value"),
            level=level_of(uri),
        )
    return nodes
