"""The pure half of the catalog tools: the queries that are sent, and how their answers are read.

No network and no service here. Every failure a caller can see from these four tools -- a bad rank, a
lost language, an attribute merged with another -- is decided by the functions below, so they are
tested on their own.
"""

from mcpserver.models.rmes import MAX_REPORT_VALUE_CHARS
from mcpserver.services.rmes.nomenclature_queries import (
    RDF_NIL,
    build_concept_search_query,
    build_report_attributes_query,
    canonical_attribute_uri,
    escape_literal,
    level_of,
    normalise_language,
    parse_concept_matches,
    parse_report_attributes,
    parse_schemes,
    report_lookup_filters,
    score_match,
    short_graph_name,
    strip_html,
    walk_level_list,
)

# ----------------------------------------------------------------------------------------------------------------------
# search_concepts
# ----------------------------------------------------------------------------------------------------------------------


def test_a_term_is_escaped_before_it_enters_a_query() -> None:
    assert escape_literal('a"b') == 'a\\"b'
    # The backslash is escaped first: doing it after the quote would leave `\"` as `\\"`.
    assert escape_literal("a\\b") == "a\\\\b"
    assert escape_literal('he said "hi"') == 'he said \\"hi\\"'


def test_the_search_query_names_its_graphs_and_bounds_itself() -> None:
    query = build_concept_search_query(
        ["http://rdf.insee.fr/graphes/codes/naf2025", "http://rdf.insee.fr/graphes/codes/cpfr21"],
        term="Houille",
        lang="fr",
        fetch_limit=200,
    )

    assert "VALUES ?g { <http://rdf.insee.fr/graphes/codes/naf2025>" in query
    # The term is folded once, in Python, to match the fold applied to every label in the query.
    assert '"houille"' in query
    assert "REPLACE(" in query
    assert 'FILTER(lang(?label) = "fr")' in query
    assert "LIMIT 200" in query
    # altLabels are searched as well as prefLabels, and the row says which one matched.
    assert 'BIND("altLabel" AS ?kind)' in query


def test_ranking_prefers_exact_then_prefix_then_contains() -> None:
    assert score_match("Houille", "houille") == 3
    assert score_match("Houille et lignite", "houille") == 2
    assert score_match("Extraction de houille", "houille") == 1
    assert score_match("  Houlle  ", "houille") == 1  # surrounding space does not create a match


def test_matches_come_back_ranked_and_deduplicated() -> None:
    bindings = [
        {
            "g": {"value": "http://rdf.insee.fr/graphes/codes/naf2025"},
            "c": {"value": "http://id.insee.fr/codes/naf2025/division/05"},
            "label": {"value": "Extraction de houille et de lignite", "xml:lang": "fr"},
            "code": {"value": "05"},
            "kind": {"value": "prefLabel"},
        },
        {
            "g": {"value": "http://rdf.insee.fr/graphes/codes/cpf2025"},
            "c": {"value": "http://id.insee.fr/codes/cpf2025/groupe/05.1"},
            "label": {"value": "Houille et lignite", "xml:lang": "fr"},
            "code": {"value": "05.1"},
            "kind": {"value": "prefLabel"},
        },
        {
            "g": {"value": "http://rdf.insee.fr/graphes/codes/naf2025"},
            "c": {"value": "http://id.insee.fr/codes/naf2025/sousClasse/05.10Z"},
            "label": {"value": "Houille", "xml:lang": "fr"},
            "code": {"value": "05.10Z"},
            "kind": {"value": "altLabel"},
        },
        # Same concept as the first row, matching on its altLabel: the better row must win.
        {
            "g": {"value": "http://rdf.insee.fr/graphes/codes/naf2025"},
            "c": {"value": "http://id.insee.fr/codes/naf2025/division/05"},
            "label": {"value": "Houille", "xml:lang": "fr"},
            "code": {"value": "05"},
            "kind": {"value": "altLabel"},
        },
    ]

    answer = parse_concept_matches(bindings, term="houille", lang="fr", limit=10)

    # Two concepts have "Houille" as an exact label -- one through its prefLabel, the other
    # through its altLabel -- so both score 3; the prefix match comes next and the "contains" one
    # has been replaced by its own better row.
    assert [match.score for match in answer.matches] == [3, 3, 2]
    assert answer.matches[0].label == "Houille"
    division = next(match for match in answer.matches if match.uri.endswith("/division/05"))
    assert division.label == "Houille"
    assert division.matched_on == "altLabel"
    # One row per concept, not one per matching label.
    assert len({(match.graph, match.uri) for match in answer.matches}) == len(answer.matches)
    assert answer.count == 3
    assert answer.truncated is False


def test_a_page_shorter_than_the_answer_is_flagged_not_silently_cut() -> None:
    bindings = [
        {
            "g": {"value": "http://rdf.insee.fr/graphes/codes/naf2025"},
            "c": {"value": f"http://id.insee.fr/codes/naf2025/division/{index:02d}"},
            "label": {"value": f"Houille {index}", "xml:lang": "fr"},
            "kind": {"value": "prefLabel"},
        }
        for index in range(5)
    ]

    answer = parse_concept_matches(bindings, term="houille", lang="fr", limit=2)

    assert answer.count == 2
    assert len(answer.matches) == 2
    assert answer.truncated is True


def test_level_and_scheme_are_read_off_the_uri() -> None:
    assert short_graph_name("http://rdf.insee.fr/graphes/codes/naf2025") == "naf2025"
    assert level_of("http://id.insee.fr/codes/naf2025/division/05") == "division"
    assert level_of("http://id.insee.fr/codes/cpf2025/sousCategorie/09.10.01") == "sousCategorie"
    # Level nodes point at the level itself, not at a code under it.
    assert level_of("http://id.insee.fr/concepts/naf2025/section") == "section"


# ----------------------------------------------------------------------------------------------------------------------
# describe_scheme
# ----------------------------------------------------------------------------------------------------------------------


def scheme_bindings() -> list[dict]:
    scheme = "http://id.insee.fr/codes/naf2025/naf"

    def triple(predicate: str, value: str, lang: str | None = None) -> dict:
        node = {"value": value}
        if lang:
            node["xml:lang"] = lang
        return {"s": {"value": scheme}, "p": {"value": predicate}, "o": node}

    return [
        triple("http://www.w3.org/2004/02/skos/core#prefLabel", "NAF edition 2025", "fr"),
        triple("http://www.w3.org/2004/02/skos/core#prefLabel", "NAF 2025", "en"),
        triple("http://www.w3.org/2004/02/skos/core#altLabel", "NAF 2025, 2027"),
        triple("http://purl.org/dc/elements/1.1/description", "Les nomenclatures d'activites...", "fr"),
        triple("http://purl.org/dc/terms/issued", "2027-01-01T00:00:00"),
        triple("http://purl.org/pav/lastRefreshedOn", "2026-11-01T00:00:00"),
        triple(
            "http://rdf.insee.fr/def/base#disseminationStatus",
            "http://id.insee.fr/codes/base/statutDiffusion/PublicGenerique",
        ),
        triple("http://rdf-vocabulary.ddialliance.org/xkos#after", "http://id.insee.fr/codes/nafr2/naf"),
        triple("http://rdf-vocabulary.ddialliance.org/xkos#levels", "http://example.org/list/1"),
        triple("http://www.w3.org/2004/02/skos/core#hasTopConcept", "http://id.insee.fr/codes/naf2025/section/A"),
        triple("http://www.w3.org/2004/02/skos/core#hasTopConcept", "http://id.insee.fr/codes/naf2025/section/B"),
    ]


def level_bindings() -> list[dict]:
    return [
        {
            "node": {"value": "http://example.org/list/1"},
            "rest": {"value": "http://example.org/list/2"},
            "item": {"value": "http://id.insee.fr/concepts/naf2025/section"},
            "itemLabel": {"value": "Section NAF", "xml:lang": "fr"},
        },
        {
            "node": {"value": "http://example.org/list/2"},
            "rest": {"value": RDF_NIL},
            "item": {"value": "http://id.insee.fr/concepts/naf2025/division"},
            "itemLabel": {"value": "Division NAF", "xml:lang": "fr"},
        },
    ]


def test_a_scheme_carries_its_prose_dates_and_edition_chain() -> None:
    (scheme,) = parse_schemes(
        scheme_bindings(),
        [{"s": {"value": "http://id.insee.fr/codes/naf2025/naf"}, "n": {"value": "1799"}}],
        level_bindings(),
    )

    assert scheme.label_fr == "NAF edition 2025"
    assert scheme.label_en == "NAF 2025"
    assert scheme.alt_labels == ["NAF 2025, 2027"]
    assert scheme.issued == "2027-01-01T00:00:00"
    assert scheme.dissemination_status == "PublicGenerique"
    assert scheme.after == "http://id.insee.fr/codes/nafr2/naf"
    assert scheme.concept_count == 1799
    assert scheme.top_concept_count == 2


def test_the_levels_list_is_walked_in_order() -> None:
    (scheme,) = parse_schemes(scheme_bindings(), [], level_bindings())

    assert [level.label for level in scheme.levels] == ["Section NAF", "Division NAF"]
    assert [level.position for level in scheme.levels] == [1, 2]


def test_a_cyclic_levels_list_stops_instead_of_looping() -> None:
    edges = {"a": ("item-1", "b"), "b": ("item-2", "a")}

    levels = walk_level_list("a", edges, {})

    assert [level.uri for level in levels] == ["item-1", "item-2"]


# ----------------------------------------------------------------------------------------------------------------------
# get_quality_report
# ----------------------------------------------------------------------------------------------------------------------


def test_a_report_target_is_matched_in_every_form_a_caller_might_use() -> None:
    filters = report_lookup_filters("2278")
    # The store publishes the identifier under adms:, so the query coalesces it with sdmx-mm:.
    assert 'STR(?identifier) = "2278"' in filters
    assert any('STRENDS(STR(?target), "/2278")' in term for term in filters)

    # An operation id is matched with and without its `s` prefix: INSEE uses `s2277`.
    assert any("/s2277" in term for term in report_lookup_filters("2277"))
    assert any("/s2277" in term for term in report_lookup_filters("s2277"))

    # A full URI is matched against the report and against its target.
    uri = "http://id.insee.fr/operations/operation/s2277"
    assert f'STR(?target) = "{uri}"' in report_lookup_filters(uri)


def test_a_per_report_attribute_borrows_its_label_from_the_shared_one() -> None:
    assert (
        canonical_attribute_uri("http://id.insee.fr/qualite/attribut/2278/S.3.1")
        == "http://id.insee.fr/qualite/simsv2fr/attribut/S.3.1"
    )
    # A Eurostat SIMS attribute is already canonical.
    assert (
        canonical_attribute_uri("http://ec.europa.eu/eurostat/simsv2/attribute/S.3.8")
        == "http://ec.europa.eu/eurostat/simsv2/attribute/S.3.8"
    )


def test_both_store_shapes_are_normalised_into_one_attribute() -> None:
    rows = [
        # Eurostat shape: the text is a literal on the attribute, with the attribute URI as predicate.
        {
            "a": {"value": "http://ec.europa.eu/eurostat/simsv2/attribute/S.3.8"},
            "pred": {"value": "http://ec.europa.eu/eurostat/simsv2/attribute/S.3.8"},
            "value": {"value": "<p>SRCV est mise en oeuvre chaque annee.</p>", "xml:lang": "fr"},
        },
        {
            "a": {"value": "http://ec.europa.eu/eurostat/simsv2/attribute/S.3.8"},
            "pred": {"value": "http://ec.europa.eu/eurostat/simsv2/attribute/S.3.8"},
            "value": {"value": "<p>Implemented every year.</p>", "xml:lang": "en"},
        },
        # INSEE shape: a per-report attribute pointing at a text node with a language URI.
        {
            "a": {"value": "http://id.insee.fr/qualite/attribut/2278/S.3.1"},
            "pred": {"value": "http://id.insee.fr/qualite/simsv2fr/attribut/S.3.1"},
            "value": {"value": "Reponse rate : 82 %", "xml:lang": "fr"},
            "langUri": {"value": "http://id.insee.fr/codes/langue/fr"},
        },
    ]

    attributes = parse_report_attributes(
        rows,
        labels={"http://id.insee.fr/qualite/simsv2fr/attribut/S.3.1": "Taux de reponse"},
        text_format="text",
        max_chars=MAX_REPORT_VALUE_CHARS,
    )

    by_code = {attribute.code: attribute for attribute in attributes}
    assert set(by_code) == {"S.3.8", "S.3.1"}
    assert by_code["S.3.8"].values["fr"] == "SRCV est mise en oeuvre chaque annee."
    assert by_code["S.3.8"].values["en"] == "Implemented every year."
    assert by_code["S.3.1"].label == "Taux de reponse"
    assert by_code["S.3.1"].values["fr"] == "Reponse rate : 82 %"


def test_a_long_value_is_clipped_and_says_so() -> None:
    rows = [
        {
            "a": {"value": "http://ec.europa.eu/eurostat/simsv2/attribute/S.1.1"},
            "pred": {"value": "http://ec.europa.eu/eurostat/simsv2/attribute/S.1.1"},
            "value": {"value": "x" * 50, "xml:lang": "fr"},
        }
    ]

    (attribute,) = parse_report_attributes(rows, labels={}, text_format="text", max_chars=20)

    assert attribute.truncated is True
    assert len(attribute.values["fr"]) == 20


def test_languages_are_normalised_to_their_tag() -> None:
    assert normalise_language("http://id.insee.fr/codes/langue/fr") == "fr"
    assert normalise_language("EN") == "en"
    assert normalise_language(None) == "und"


def test_html_is_stripped_unless_asked_for() -> None:
    assert strip_html("<p>Un</p><p>Deux</p>") == "Un\nDeux"
    assert strip_html("a<br/>b") == "a\nb"
    assert strip_html("Q&nbsp;: 82 &amp; plus") == "Q : 82 & plus"

    query = build_report_attributes_query("http://rdf.insee.fr/graphes/qualite/rapport/2278")
    assert "GRAPH <http://rdf.insee.fr/graphes/qualite/rapport/2278>" in query
    assert "sdmx-mm:ReportedAttribute" in query
    # The text node's rdf:value is what a caller reads, not the node itself.
    assert "BIND(COALESCE(?inner, ?o) AS ?value)" in query
