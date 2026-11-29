"""The service: one query in, one translated answer out.

The transport is a `httpx.MockTransport`, so every branch above the network is exercised without
calling RMES: the answer shapes, the limits forced on a query, the error codes a caller is told
about, and the graph listing's cache.
"""

from collections.abc import Callable
from urllib.parse import parse_qs

import httpx
import pytest

from mcpserver.errors import AppToolError, ErrorCode
from mcpserver.services.rmes.graph_store_service import (
    GRAPH_LISTING_QUERY,
    RmesGraphStoreService,
)
from mcpserver.services.rmes.nomenclature_queries import parse_concept_matches

ENDPOINT = "https://rdf.insee.fr/sparql"
BASE = "http://rdf.insee.fr/graphes/"


def sent_query(request: httpx.Request) -> str:
    """The query as the endpoint receives it: form-encoded under the `query` field."""
    return parse_qs(request.content.decode())["query"][0]


def build_service(handler: Callable[[httpx.Request], httpx.Response], **overrides) -> RmesGraphStoreService:
    """A service wired to a fake endpoint. Defaults mirror the shipped settings."""
    options = {
        "graph_listing_timeout_seconds": 45.0,
        "graph_listing_max_rows": 1000,
        "graph_cache_ttl_seconds": 3600.0,
        "resource_query_timeout_seconds": 20.0,
        "resource_query_max_rows": 2000,
    }
    options.update(overrides)
    return RmesGraphStoreService(
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        sparql_endpoint_url=ENDPOINT,
        graph_base_uri=BASE,
        **options,
    )


def graph_rows_payload(rows: list[tuple[str, int]]) -> dict:
    """The JSON SPARQL answer for the graph listing query."""
    return {
        "head": {"vars": ["g", "nbTriples"]},
        "results": {
            "bindings": [
                {"g": {"type": "uri", "value": graph}, "nbTriples": {"type": "literal", "value": str(count)}}
                for graph, count in rows
            ]
        },
    }


# ----------------------------------------------------------------------------------------------------------------------
# Answers
# ----------------------------------------------------------------------------------------------------------------------


async def test_select_answer_keeps_variables_and_bindings() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "head": {"vars": ["s", "l"]},
                "results": {
                    "bindings": [{"s": {"type": "uri", "value": "http://x"}, "l": {"type": "literal", "value": "L"}}]
                },
            },
        )

    answer = await build_service(handler).execute("SELECT ?s ?l WHERE { ?s ?p ?l } LIMIT 1", 10.0, 200)

    assert answer.variables == ["s", "l"]
    assert answer.bindings is not None
    assert answer.bindings[0]["l"]["value"] == "L"
    assert answer.limit_added is None
    assert answer.hint is None
    assert answer.turtle is None


async def test_answer_without_limit_reports_the_one_that_was_added() -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(sent_query(request))
        return httpx.Response(200, json={"head": {"vars": []}, "results": {"bindings": []}})

    answer = await build_service(handler).execute("SELECT ?s WHERE { ?s ?p ?o }", 10.0, 42)

    assert answer.limit_added == 42
    assert answer.hint is not None and "42" in answer.hint
    assert "LIMIT 42" in sent[0]


async def test_ask_answer_is_the_boolean_flag() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"head": {}, "boolean": True})

    answer = await build_service(handler).execute("ASK { GRAPH ?g { ?s ?p ?o } }", 10.0, 10)

    assert answer.boolean is True
    assert answer.bindings is None


async def test_construct_answer_comes_back_as_turtle() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["accept"] == "text/turtle"
        return httpx.Response(200, text="<http://x> <http://p> <http://o> .")

    answer = await build_service(handler).execute("CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }", 10.0, 10)

    assert answer.turtle == "<http://x> <http://p> <http://o> ."
    assert answer.bindings is None


# ----------------------------------------------------------------------------------------------------------------------
# Refusals and failures
# ----------------------------------------------------------------------------------------------------------------------


async def test_refused_queries_never_reach_the_endpoint() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - asserted by the call count
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={})

    service = build_service(handler)
    with pytest.raises(AppToolError) as caught:
        await service.execute("DROP GRAPH <http://rdf.insee.fr/graphes/codes>", 10.0, 10)

    assert caught.value.code is ErrorCode.INVALID_QUERY
    assert calls == 0


async def test_undetectable_query_form_is_refused_without_a_call() -> None:
    with pytest.raises(AppToolError) as caught:
        await build_service(lambda request: httpx.Response(200, json={})).execute('{"graphql": true}', 10.0, 10)

    assert caught.value.code is ErrorCode.INVALID_QUERY


async def test_timeout_is_reported_as_a_retryable_backend_failure() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    with pytest.raises(AppToolError) as caught:
        await build_service(handler).execute("SELECT ?s WHERE { ?s ?p ?o }", 5.0, 10)

    assert caught.value.code is ErrorCode.BACKEND_UNAVAILABLE
    assert caught.value.retryable is True
    assert "5.0s" in str(caught.value)


async def test_400_is_a_query_error_not_an_outage() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="MALFORMED QUERY: undefined prefix")

    with pytest.raises(AppToolError) as caught:
        await build_service(handler).execute("SELECT ?s WHERE { skos:x ?p ?o }", 10.0, 10)

    assert caught.value.code is ErrorCode.INVALID_QUERY
    assert caught.value.retryable is False
    assert "undefined prefix" in str(caught.value)


async def test_a_gateway_timeout_says_the_query_is_too_heavy() -> None:
    """502/503/504 is how this endpoint answers a query it cannot finish; that is actionable."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(504, text="<html><title>504 Gateway Time-out</title></html>")

    with pytest.raises(AppToolError) as caught:
        await build_service(handler).execute("SELECT ?s WHERE { ?s ?p ?o }", 10.0, 10)

    assert caught.value.code is ErrorCode.BACKEND_UNAVAILABLE
    assert caught.value.retryable is True
    assert "504" in str(caught.value)
    # The correction, not the gateway's HTML page.
    assert "GRAPH <uri>" in str(caught.value)
    assert "<title>" not in str(caught.value)


async def test_connection_failure_is_a_retryable_backend_failure() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    with pytest.raises(AppToolError) as caught:
        await build_service(handler).execute("SELECT ?s WHERE { ?s ?p ?o }", 10.0, 10)

    assert caught.value.code is ErrorCode.BACKEND_UNAVAILABLE
    assert caught.value.retryable is True


async def test_non_json_answer_is_a_parse_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>proxy error</html>")

    with pytest.raises(AppToolError) as caught:
        await build_service(handler).execute("SELECT ?s WHERE { ?s ?p ?o }", 10.0, 10)

    assert caught.value.code is ErrorCode.PARSE_ERROR


# ----------------------------------------------------------------------------------------------------------------------
# Graph listing and its cache
# ----------------------------------------------------------------------------------------------------------------------


async def test_graph_rows_are_read_from_the_endpoint() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert GRAPH_LISTING_QUERY in sent_query(request)
        return httpx.Response(200, json=graph_rows_payload([(f"{BASE}codes", 10), (f"{BASE}geo/x", 3)]))

    rows = await build_service(handler).fetch_graph_rows()

    assert [(row.graph, row.triples) for row in rows] == [(f"{BASE}codes", 10), (f"{BASE}geo/x", 3)]


async def test_the_listing_is_fetched_once_while_the_cache_is_fresh() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=graph_rows_payload([(f"{BASE}codes", 10)]))

    service = build_service(handler)
    await service.fetch_graph_rows()
    again = await service.fetch_graph_rows()

    assert calls == 1
    assert again[0].graph == f"{BASE}codes"


async def test_an_expired_cache_is_refetched() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=graph_rows_payload([(f"{BASE}codes", calls)]))

    service = build_service(handler, graph_cache_ttl_seconds=0.0)
    await service.fetch_graph_rows()
    refreshed = await service.fetch_graph_rows()

    assert calls == 2
    assert refreshed[0].triples == 2


# ----------------------------------------------------------------------------------------------------------------------
# Resource description
# ----------------------------------------------------------------------------------------------------------------------


async def test_describe_resource_parses_both_directions() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "http://id.insee.fr/codes/naf2025/section/A" in sent_query(request)
        return httpx.Response(
            200,
            json={
                "head": {"vars": ["g", "direction", "p", "o"]},
                "results": {
                    "bindings": [
                        {
                            "g": {"type": "uri", "value": f"{BASE}codes/nafr2"},
                            "direction": {"type": "literal", "value": "outgoing"},
                            "p": {"type": "uri", "value": "http://www.w3.org/2004/02/skos/core#prefLabel"},
                            "o": {"type": "literal", "value": "Agriculture", "xml:lang": "fr"},
                        },
                        {
                            "g": {"type": "uri", "value": f"{BASE}codes/nafr2"},
                            "direction": {"type": "literal", "value": "incoming"},
                            "p": {"type": "uri", "value": "http://www.w3.org/2004/02/skos/core#narrower"},
                            "o": {"type": "uri", "value": "http://id.insee.fr/codes/naf2025/division/01"},
                        },
                    ]
                },
            },
        )

    properties = await build_service(handler).describe_resource("http://id.insee.fr/codes/naf2025/section/A", None)

    assert [p.direction for p in properties] == ["outgoing", "incoming"]
    assert properties[0].lang == "fr"
    assert properties[1].value_type == "uri"


# ----------------------------------------------------------------------------------------------------------------------
# Guards added with the catalog tools
# ----------------------------------------------------------------------------------------------------------------------


async def test_trim_is_refused_with_what_to_write_instead() -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not be called
        raise AssertionError("a query using TRIM() must not reach the endpoint")

    with pytest.raises(AppToolError) as caught:
        await build_service(handler).execute('SELECT ?s WHERE { ?s ?p ?o . FILTER(TRIM(?s) = "x") }', 10.0, 10)

    assert caught.value.code is ErrorCode.INVALID_QUERY
    assert "TRIM" in str(caught.value)
    assert "REPLACE" in str(caught.value)


def test_the_page_a_caller_wrote_is_read_back_as_numbers() -> None:
    from mcpserver.services.rmes.graph_store_service import next_offset_for, parse_page

    assert parse_page("SELECT ?s WHERE { ?s ?p ?o } LIMIT 50 OFFSET 100") == (50, 100)
    assert parse_page("SELECT ?s WHERE { ?s ?p ?o } LIMIT 50") == (50, 0)
    assert parse_page("SELECT ?s WHERE { ?s ?p ?o }") == (None, 0)

    assert next_offset_for(50, 100, 50, None) == 150
    assert next_offset_for(50, 100, 49, None) is None
    # The server appended the LIMIT: the page is `max_rows`, and a full one continues.
    assert next_offset_for(None, 0, 200, 200) == 200
    assert next_offset_for(None, 0, 199, 200) is None


# ----------------------------------------------------------------------------------------------------------------------
# Catalog methods
# ----------------------------------------------------------------------------------------------------------------------


def concept_row(graph: str, uri: str, label: str, code: str | None = None, kind: str = "prefLabel") -> dict:
    binding = {
        "g": {"type": "uri", "value": graph},
        "c": {"type": "uri", "value": uri},
        "label": {"type": "literal", "value": label, "xml:lang": "fr"},
        "kind": {"type": "literal", "value": kind},
    }
    if code:
        binding["code"] = {"type": "literal", "value": code}
    return binding


async def test_search_concepts_overscans_and_ranks_in_python() -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        query = sent_query(request)
        sent.append(query)
        if "skos:ConceptScheme" in query:
            return httpx.Response(
                200,
                json={
                    "head": {"vars": ["g", "issued"]},
                    "results": {
                        "bindings": [
                            {
                                "g": {"value": "http://rdf.insee.fr/graphes/codes/naf2025"},
                                "issued": {"value": "2027-01-01T00:00:00"},
                            }
                        ]
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "head": {"vars": ["g", "c", "label", "code", "kind"]},
                "results": {
                    "bindings": [
                        concept_row(
                            "http://rdf.insee.fr/graphes/codes/naf2025",
                            "http://id.insee.fr/codes/naf2025/division/05",
                            "Extraction de houille",
                            "05",
                        ),
                        concept_row(
                            "http://rdf.insee.fr/graphes/codes/naf2025",
                            "http://id.insee.fr/codes/naf2025/sousClasse/05.10Z",
                            "Houille",
                            "05.10Z",
                        ),
                    ]
                },
            },
        )

    answer = await build_service(handler).search_concepts(
        graph_uris=["http://rdf.insee.fr/graphes/codes/naf2025"],
        term="houille",
        lang="fr",
        limit=20,
    )

    # Ten times the page, capped by the catalog budget: the exact match may sit past the page.
    assert "LIMIT 200" in sent[0]
    assert answer.matches[0].label == "Houille"
    assert answer.matches[0].score == 3


async def test_describe_scheme_explains_a_graph_without_a_scheme() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"head": {"vars": ["s", "p", "o"]}, "results": {"bindings": []}})

    with pytest.raises(AppToolError) as caught:
        await build_service(handler).describe_scheme("http://rdf.insee.fr/graphes/codes/nafr2-cpfr21")

    assert caught.value.code is ErrorCode.NOT_FOUND
    assert "ConceptScheme" in str(caught.value)


async def test_an_unknown_report_target_is_a_not_found_with_the_ids_to_try() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"head": {"vars": ["g", "r"]}, "results": {"bindings": []}})

    with pytest.raises(AppToolError) as caught:
        await build_service(handler).get_quality_report("999999", "text")

    assert caught.value.code is ErrorCode.NOT_FOUND
    assert "s2277" in str(caught.value)


async def test_walk_hierarchy_takes_one_query_per_level() -> None:
    root = "http://id.insee.fr/codes/naf2025/section/A"
    child = "http://id.insee.fr/codes/naf2025/division/01"
    grandchild = "http://id.insee.fr/codes/naf2025/groupe/01.1"
    queries: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        query = sent_query(request)
        queries.append(query)
        if "skos:notation" in query and "VALUES ?p" not in query:
            bindings = [
                {"c": {"type": "uri", "value": root}, "code": {"value": "A"}, "label": {"value": "AGRICULTURE"}}
            ]
        elif f"<{root}>" in query:
            bindings = [
                {"p": {"value": root}, "c": {"value": child}, "code": {"value": "01"}, "label": {"value": "Culture"}}
            ]
        else:
            bindings = [{"p": {"value": child}, "c": {"value": grandchild}, "code": {"value": "01.1"}}]
        return httpx.Response(200, json={"head": {"vars": []}, "results": {"bindings": bindings}})

    answer = await build_service(handler).walk_hierarchy(
        graph_uri="http://rdf.insee.fr/graphes/codes/naf2025",
        code="A",
        direction="down",
        depth=2,
    )

    assert len(queries) == 3  # the lookup, then one query per level
    assert answer.depth_reached == 2
    assert answer.roots[0].children[0].code == "01"
    assert answer.roots[0].children[0].children[0].code == "01.1"
    assert answer.truncated is False


def test_an_edition_date_ranks_before_label_length_within_a_score() -> None:
    """Same exact label in three editions: the newest issue date wins, whatever the scheme is called."""

    def row(graph: str, label: str, uri: str) -> dict:
        return {
            "g": {"type": "uri", "value": graph},
            "c": {"type": "uri", "value": uri},
            "label": {"type": "literal", "value": label, "xml:lang": "fr"},
            "kind": {"type": "literal", "value": "prefLabel"},
        }

    bindings = [
        row("http://rdf.insee.fr/graphes/codes/cpfr1", "Houille", "http://x/cpfr1/05"),
        row("http://rdf.insee.fr/graphes/codes/cpf2025", "Houille", "http://x/cpf2025/05"),
        # A weaker match in the newest edition still loses to an exact one in an older edition.
        row("http://rdf.insee.fr/graphes/codes/cpf2025", "Extraction de houille", "http://x/cpf2025/05.1"),
    ]
    issued = {
        "http://rdf.insee.fr/graphes/codes/cpf2025": "2027-01-01T00:00:00",
        "http://rdf.insee.fr/graphes/codes/cpfr1": "2003-01-01T00:00:00",
    }

    answer = parse_concept_matches(bindings, term="houille", lang="fr", limit=5, issued_by_graph=issued)

    assert [match.scheme for match in answer.matches] == ["cpf2025", "cpfr1", "cpf2025"]
    assert answer.matches[0].scheme_issued == "2027-01-01T00:00:00"


async def test_a_bare_number_prefers_the_report_named_after_it() -> None:
    """`2278` is a report id and an operation number: the graph named 2278 must win."""

    def report(graph_id: str, report_uri: str, target: str, attribute: str) -> dict:
        return {
            "g": {"value": f"http://rdf.insee.fr/graphes/qualite/rapport/{graph_id}"},
            "r": {"value": report_uri},
            "id": {"value": graph_id},
            "target": {"value": target},
        }

    rows = [
        report("2310", "http://id.insee.fr/qualite/rapport/2310", "http://id.insee.fr/operations/operation/s2278", ""),
        report("2278", "http://id.insee.fr/qualite/rapport/2278", "http://id.insee.fr/operations/operation/s2277", ""),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        query = sent_query(request)
        if "MetadataReport" in query and "?id" in query:
            return httpx.Response(
                200, json={"head": {"vars": ["g", "r", "id", "target"]}, "results": {"bindings": rows}}
            )
        return httpx.Response(200, json={"head": {"vars": []}, "results": {"bindings": []}})

    answer = await build_service(handler).get_quality_report("2278", "text")

    # The report whose graph is named 2278, not the one whose *target* ends with s2278.
    assert answer.graph.endswith("/rapport/2278")
    assert answer.report_uri.endswith("/qualite/rapport/2278")
