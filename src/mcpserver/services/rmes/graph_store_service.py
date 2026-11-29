"""The RMES graph store: sending SPARQL to it and reading the answer.

The endpoint and its budgets are bound once at startup. Everything below the transport is
pure, so query shaping can be checked without reaching the network.
"""

import asyncio
import re
import time
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from ...errors import AppToolError, ErrorCode
from ...models.rmes import (
    MAX_REPORT_VALUE_CHARS,
    GraphRow,
    HierarchyNode,
    QualityReportOutput,
    ResourceProperty,
    SchemeInfo,
    SearchConceptsOutput,
    WalkHierarchyOutput,
)
from .nomenclature_queries import (
    SEARCH_OVERSCAN,
    build_attribute_labels_query,
    build_children_query,
    build_code_lookup_query,
    build_concept_search_query,
    build_levels_query,
    build_report_attributes_query,
    build_report_lookup_query,
    build_report_metadata_query,
    build_scheme_counts_query,
    build_scheme_issued_query,
    build_scheme_properties_query,
    build_target_label_query,
    canonical_attribute_uri,
    level_of,
    parse_concept_matches,
    parse_nodes,
    parse_report_attributes,
    parse_scheme_issued,
    parse_schemes,
)

# Ask the store for one row per named graph, with how many triples it holds, biggest first.
# `?s ?p ?o` matches every triple, so COUNT(*) per ?g is that graph's size. It is the only
# query that touches the whole store, which is why it has its own budget and is cached.
GRAPH_LISTING_QUERY = (
    "SELECT ?g (COUNT(*) AS ?nbTriples) WHERE { GRAPH ?g { ?s ?p ?o } } GROUP BY ?g ORDER BY DESC(?nbTriples)"
)

# A PREFIX or BASE declaration, stripped whether or not it sits on its own line. Only the declaration
# is removed: anchoring on the end of the line deleted the rest of it too, so `PREFIX ex: <...> SELECT`
# written as one line lost its SELECT and was reported as an undetectable query form.
STRIP_PREFIX_PATTERN = re.compile(r"(?i)^[ \t]*(?:PREFIX|BASE)\s+(?:[^\s:<>]*:\s*)?<[^<>]*>", re.MULTILINE)
QUERY_FORM_PATTERN = re.compile(r"(?i)\b(SELECT|ASK|CONSTRUCT|DESCRIBE)\b")
# A LIMIT that bounds the whole query is the last thing in it -- OFFSET may follow or precede it,
# but nothing else does. Matching LIMIT anywhere counted one belonging to a subquery, or the word
# sitting in a string literal, and left the outer query unbounded.
TRAILING_LIMIT_PATTERN = re.compile(r"(?i)\bLIMIT\s+\d+\b(?:\s+OFFSET\s+\d+)?\s*;?\s*$")
# The same clause, but read rather than tested: the numbers are what a caller needs to page.
PAGE_PATTERN = re.compile(r"(?i)\bLIMIT\s+(\d+)(?:\s+OFFSET\s+(\d+))?\s*;?\s*$")

# What carries no keyword even when it spells one: IRIs, string literals (all four quotings) and comments.
# Masked before the guards below look for keywords, so `<http://x/delete>`, "drop" or `# load` do not
# count, and a `#` inside an IRI does not start a comment. Alternation order is the scan order SPARQL's
# own tokenizer uses: whichever construct opens first wins.
INERT_TOKEN_PATTERN = re.compile(
    r'"""[\s\S]*?"""'
    r"|'''[\s\S]*?'''"
    r'|"(?:[^"\\\n]|\\.)*"'
    r"|'(?:[^'\\\n]|\\.)*'"
    r'|<[^<>"{}|^`\\\x00-\x20]*>'
    r"|#[^\n]*"
)
# A keyword, not part of a variable (`?add`), a prefixed name (`ex:load`, `add:`) or a language tag.
KEYWORD_BOUNDARY_BEFORE = r"(?<![?$:@\w-])"
KEYWORD_BOUNDARY_AFTER = r"(?![\w:-])"
# The SPARQL 1.1 Update operations. RMES is a public read-only endpoint and should refuse them
# anyway; this does not rely on it.
UPDATE_KEYWORD_PATTERN = re.compile(
    KEYWORD_BOUNDARY_BEFORE + r"(INSERT|DELETE|LOAD|CLEAR|DROP|CREATE|ADD|MOVE|COPY)" + KEYWORD_BOUNDARY_AFTER,
    re.IGNORECASE,
)
# Federated query: `SERVICE <url> { ... }` makes the endpoint call that URL on the caller's behalf.
SERVICE_KEYWORD_PATTERN = re.compile(
    KEYWORD_BOUNDARY_BEFORE + r"SERVICE" + KEYWORD_BOUNDARY_AFTER,
    re.IGNORECASE,
)
# The RMES endpoint runs Virtuoso, which rejects TRIM() at parse time. Catching it here turns a
# syntax error into a message that says what to write instead: the same correction the caller would
# otherwise have to discover by trial.
TRIM_CALL_PATTERN = re.compile(KEYWORD_BOUNDARY_BEFORE + r"TRIM\s*\(", re.IGNORECASE)

JSON_RESULT_FORMS = ("SELECT", "ASK")
LIMITABLE_FORMS = ("SELECT", "CONSTRUCT")
UNKNOWN_FORM = "UNKNOWN"


@dataclass(frozen=True)
class SparqlResponse:
    """One answer from the endpoint, already separated into its two possible shapes."""

    limit_added: int | None = None
    hint: str | None = None
    turtle: str | None = None
    variables: list[str] | None = None
    bindings: list[dict[str, Any]] | None = None
    # ASK answers no rows at all: the endpoint replies with `"boolean": true|false`.
    boolean: bool | None = None


# ----------------------------------------------------------------------------------------------------------------------
# Query shaping --------------------------------------------------------------------------------------------------------
# ----------------------------------------------------------------------------------------------------------------------


def detect_query_form(query: str) -> str:
    """Return SELECT / ASK / CONSTRUCT / DESCRIBE, ignoring any PREFIX or BASE preamble."""
    body = STRIP_PREFIX_PATTERN.sub("", query)
    match = QUERY_FORM_PATTERN.search(body)
    return match.group(1).upper() if match else UNKNOWN_FORM


def mask_inert_tokens(query: str) -> str:
    """Blank out IRIs, string literals and comments, keeping the keywords and structure around them."""
    return INERT_TOKEN_PATTERN.sub(" ", query)


def check_query_is_allowed(query: str) -> None:
    """Refuse update operations, federated SERVICE calls and TRIM(), before anything is sent."""
    code = mask_inert_tokens(query)
    update = UPDATE_KEYWORD_PATTERN.search(code)
    if update:
        raise AppToolError(
            ErrorCode.INVALID_QUERY,
            f"Operation de mise a jour SPARQL refusee ({update.group(1).upper()}) : ce serveur est en "
            "lecture seule. Utilise SELECT, ASK, CONSTRUCT ou DESCRIBE.",
        )
    if SERVICE_KEYWORD_PATTERN.search(code):
        raise AppToolError(
            ErrorCode.INVALID_QUERY,
            "Les requetes federees (SERVICE) sont refusees : interroge uniquement les graphes RMES.",
        )
    if TRIM_CALL_PATTERN.search(code):
        raise AppToolError(
            ErrorCode.INVALID_QUERY,
            "TRIM() n'existe pas sur cet endpoint (Virtuoso) : la requete serait rejetee a l'analyse. "
            'Pour tester un espace, utilise STRENDS(STR(?x), " ") ou CONCAT(STR(?a), " ") = STR(?b) ; '
            "pour normaliser, LCASE() et REPLACE() sont disponibles.",
        )


def ensure_row_limit(query: str, query_form: str, max_rows: int) -> tuple[str, bool]:
    """Append a LIMIT when the caller supplied none, so an open query cannot flood the response."""
    if query_form not in LIMITABLE_FORMS:
        return query, False
    if TRAILING_LIMIT_PATTERN.search(query.rstrip()):
        return query, False
    return query.rstrip().rstrip(";") + f"\nLIMIT {max_rows}", True


def parse_page(query: str) -> tuple[int | None, int]:
    """The LIMIT and OFFSET a caller wrote, as numbers. A query without one has no page to continue."""
    match = PAGE_PATTERN.search(query.rstrip())
    if not match:
        return None, 0
    return int(match.group(1)), int(match.group(2) or 0)


def next_offset_for(
    requested_limit: int | None,
    offset: int,
    returned_rows: int,
    added_limit: int | None,
) -> int | None:
    """Where the next page starts, or None when this answer is the last one.

    Two cases: the server appended the LIMIT (the page is what `max_rows` allowed), or the caller
    wrote one. Either way, a page shorter than its limit is the end of the answer -- saying so is the
    difference between a model stopping and a model paging until it times out.
    """
    effective_limit = added_limit if added_limit is not None else requested_limit
    if effective_limit is None or returned_rows < effective_limit:
        return None
    return offset + returned_rows


def build_accept_header(query_form: str) -> str:
    """SELECT and ASK answer in JSON; CONSTRUCT and DESCRIBE answer in Turtle."""
    if query_form in JSON_RESULT_FORMS:
        return "application/sparql-results+json"
    return "text/turtle"


def build_limit_hint(max_rows: int) -> str:
    """Tell the caller a limit was added and how to raise it."""
    return (
        f"Aucune clause LIMIT trouvee : une limite de {max_rows} a ete ajoutee "
        "automatiquement pour eviter une reponse trop volumineuse. "
        "Passe max_rows pour l'augmenter si besoin."
    )


def parse_resource_properties(bindings: list[dict[str, Any]]) -> list[ResourceProperty]:
    """Map the SELECT bindings of a resource description onto the records the tool returns."""
    return [
        ResourceProperty(
            graph=binding["g"]["value"],
            direction=binding["direction"]["value"],
            predicate=binding["p"]["value"],
            value=binding["o"]["value"],
            value_type=binding["o"].get("type"),
            lang=binding["o"].get("xml:lang"),
        )
        for binding in bindings
    ]


def build_resource_query(resource_uri: str, graph_uri: str | None, max_rows: int) -> str:
    """Ask for every triple where the resource appears, in either direction."""
    graph_clause = f"<{graph_uri}>" if graph_uri else "?g"
    graph_values = f"VALUES ?g {{ <{graph_uri}> }}" if graph_uri else ""
    # Interpolated, not parameterised: SPARQL has no bind parameters for IRIs. Safe because both
    # URIs are `pattern`-checked in models/rmes.py against the IRI grammar, so neither can carry
    # the `>` that would close the brackets and let the rest run as query text.
    return f"""
    SELECT ?g ?direction ?p ?o WHERE {{
      {graph_values}
      {{
        GRAPH {graph_clause} {{ <{resource_uri}> ?p ?o }}
        BIND("outgoing" AS ?direction)
      }} UNION {{
        GRAPH {graph_clause} {{ ?o ?p <{resource_uri}> }}
        BIND("incoming" AS ?direction)
      }}
    }} LIMIT {max_rows}
    """


# ----------------------------------------------------------------------------------------------------------------------
# Service --------------------------------------------------------------------------------------------------------------
# ----------------------------------------------------------------------------------------------------------------------


def _report_match_rank(binding: dict[str, Any], target: str) -> tuple[int, str]:
    """How well a report row matches what the caller named: lower is better, then by graph URI."""
    graph_name = binding["g"]["value"].rstrip("/").rsplit("/", 1)[-1]
    identifier = binding.get("identifier", {}).get("value")
    if graph_name == target:
        rank = 0
    elif identifier == target:
        rank = 1
    else:
        rank = 2
    return rank, binding["g"]["value"]


class RmesGraphStoreService:
    """Queries the RDF graph store behind RMES, and caches its expensive graph listing."""

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        sparql_endpoint_url: str,
        graph_base_uri: str,
        graph_listing_timeout_seconds: float,
        graph_listing_max_rows: int,
        graph_cache_ttl_seconds: float,
        resource_query_timeout_seconds: float,
        resource_query_max_rows: int,
        catalog_query_timeout_seconds: float = 20.0,
        catalog_query_max_rows: int = 500,
        hierarchy_max_nodes: int = 200,
    ) -> None:
        self._http_client = http_client
        self._sparql_endpoint_url = sparql_endpoint_url
        # Read by the tool, which passes it to the pure taxonomy functions.
        self.graph_base_uri = graph_base_uri
        self._graph_listing_timeout_seconds = graph_listing_timeout_seconds
        self._graph_listing_max_rows = graph_listing_max_rows
        self._graph_cache_ttl_seconds = graph_cache_ttl_seconds
        # describe_rmes_resource sends a fixed query the model cannot size, so it has its own budget,
        # separate from run_rmes_sparql's schema bounds.
        self._resource_query_timeout_seconds = resource_query_timeout_seconds
        self._resource_query_max_rows = resource_query_max_rows
        # The catalog tools' queries are written here, not by the caller, so they share one budget.
        self._catalog_query_timeout_seconds = catalog_query_timeout_seconds
        self._catalog_query_max_rows = catalog_query_max_rows
        # A tree can be wide (CPF sousCategorie); this is where the walk stops rather than flooding.
        self._hierarchy_max_nodes = hierarchy_max_nodes
        self._graph_rows: list[GraphRow] | None = None
        self._graph_rows_fetched_at = 0.0
        # Graph URI -> newest issue date of its scheme(s). Cached with the listing: it is a property
        # of the store, read once to rank search results by currency rather than by accident.
        self._scheme_issued: dict[str, str] | None = None
        self._scheme_issued_fetched_at = 0.0
        # Without this, every request arriving during the long listing runs it again.
        self._graph_rows_lock = asyncio.Lock()

    async def execute(
        self,
        query: str,
        timeout_seconds: float,
        max_rows: int,
    ) -> SparqlResponse:
        """Send one query and return its answer, translating every failure for the caller."""
        check_query_is_allowed(query)
        query_form = detect_query_form(query)
        if query_form == UNKNOWN_FORM:
            raise AppToolError(
                ErrorCode.INVALID_QUERY,
                "Impossible de detecter SELECT / ASK / CONSTRUCT / DESCRIBE dans la requete. "
                "Verifie la syntaxe SPARQL (pas GraphQL).",
            )

        effective_query, limit_added = ensure_row_limit(query, query_form, max_rows)
        accept = build_accept_header(query_form)

        try:
            response = await self._http_client.post(
                self._sparql_endpoint_url,
                data={"query": effective_query},
                headers={"Accept": accept},
                timeout=timeout_seconds,
            )
            response.raise_for_status()
        except httpx.TimeoutException:
            raise AppToolError(
                ErrorCode.BACKEND_UNAVAILABLE,
                f"Le endpoint RMES n'a pas repondu en moins de {timeout_seconds}s. "
                "Restreins la requete (ajoute une clause GRAPH precise, reduis le LIMIT, "
                "evite les scans sans filtre sur tous les graphes).",
                retryable=True,
            )
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            body = exc.response.text[:2000]
            if status == httpx.codes.BAD_REQUEST:
                raise AppToolError(
                    ErrorCode.INVALID_QUERY,
                    f"Le endpoint RMES a rejete la requete (erreur de syntaxe SPARQL probable) : {body}",
                )
            # 502/503/504 is how this endpoint answers a query too heavy for it: the gateway gives up
            # before the store does. Saying so turns an opaque HTML page into the correction that
            # actually works.
            if status in {httpx.codes.BAD_GATEWAY, httpx.codes.SERVICE_UNAVAILABLE, httpx.codes.GATEWAY_TIMEOUT}:
                raise AppToolError(
                    ErrorCode.BACKEND_UNAVAILABLE,
                    f"Le endpoint RMES a abandonne ({status}) : la requete est trop lourde pour lui. "
                    "Ajoute une clause GRAPH <uri> precise, reduis le nombre de graphes dans VALUES, "
                    "filtre avant de joindre, ou coupe la requete en deux.",
                    retryable=True,
                )
            raise AppToolError(
                ErrorCode.UPSTREAM_ERROR,
                f"Le endpoint RMES a repondu {status} : {body}",
                retryable=exc.response.is_server_error,
            )
        except httpx.RequestError as exc:
            raise AppToolError(
                ErrorCode.BACKEND_UNAVAILABLE,
                f"Impossible de contacter l'endpoint RMES ({type(exc).__name__}).",
                retryable=True,
            )

        if accept == "text/turtle":
            return SparqlResponse(
                limit_added=max_rows if limit_added else None,
                turtle=response.text,
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise AppToolError(
                ErrorCode.PARSE_ERROR,
                f"Le endpoint RMES a renvoye une reponse non-JSON : {exc}",
            )

        return SparqlResponse(
            limit_added=max_rows if limit_added else None,
            hint=build_limit_hint(max_rows) if limit_added else None,
            variables=payload.get("head", {}).get("vars"),
            bindings=payload.get("results", {}).get("bindings"),
            # Present only for ASK, where the whole answer is this flag.
            boolean=payload.get("boolean"),
        )

    async def fetch_graph_rows(self) -> list[GraphRow]:
        """Return every graph with its triple count, cached because the COUNT is expensive."""
        if self._is_graph_cache_fresh():
            return self._graph_rows

        async with self._graph_rows_lock:
            # A waiter that queued behind the fetch finds the answer already there.
            if self._is_graph_cache_fresh():
                return self._graph_rows

            response = await self.execute(
                GRAPH_LISTING_QUERY,
                timeout_seconds=self._graph_listing_timeout_seconds,
                max_rows=self._graph_listing_max_rows,
            )
            self._graph_rows = [
                GraphRow(
                    graph=binding["g"]["value"],
                    triples=int(binding["nbTriples"]["value"]),
                )
                for binding in response.bindings or []
            ]
            self._graph_rows_fetched_at = time.time()
            return self._graph_rows

    def _is_graph_cache_fresh(self) -> bool:
        """True while the cached listing is still within its time to live."""
        if self._graph_rows is None:
            return False
        return (time.time() - self._graph_rows_fetched_at) <= self._graph_cache_ttl_seconds

    async def describe_resource(
        self,
        resource_uri: str,
        graph_uri: str | None,
    ) -> list[ResourceProperty]:
        """Return every triple the endpoint holds about the resource, in either direction."""
        response = await self.execute(
            build_resource_query(resource_uri, graph_uri, self._resource_query_max_rows),
            timeout_seconds=self._resource_query_timeout_seconds,
            max_rows=self._resource_query_max_rows,
        )
        return parse_resource_properties(response.bindings or [])

    # ------------------------------------------------------------------------------------------------------------------
    # Catalog tools: fixed queries, one budget
    # ------------------------------------------------------------------------------------------------------------------

    async def search_concepts(
        self,
        graph_uris: list[str],
        term: str,
        lang: str,
        limit: int,
    ) -> SearchConceptsOutput:
        """Find concepts whose French or English label contains `term`, ranked by how well it matches.

        The query overscans -- ten times the requested page -- and orders by edition date before the
        label, because ranking happens after the answer arrives: a page of 20 taken in store order
        would be filled by whichever editions the store happened to return first. The overscan is
        capped by the catalog budget.
        """
        fetch_limit = min(limit * SEARCH_OVERSCAN, self._catalog_query_max_rows)
        response = await self.execute(
            build_concept_search_query(graph_uris, term, lang, fetch_limit),
            timeout_seconds=self._catalog_query_timeout_seconds,
            max_rows=fetch_limit,
        )
        return parse_concept_matches(
            response.bindings or [],
            term,
            lang,
            limit,
            issued_by_graph=await self._scheme_issued_dates(),
        )

    async def _scheme_issued_dates(self) -> dict[str, str]:
        """Issue date per graph, cached. A failure degrades the ranking, never the search."""
        if (
            self._scheme_issued is not None
            and (time.time() - self._scheme_issued_fetched_at) <= self._graph_cache_ttl_seconds
        ):
            return self._scheme_issued
        try:
            response = await self.execute(
                build_scheme_issued_query(),
                timeout_seconds=self._catalog_query_timeout_seconds,
                max_rows=self._catalog_query_max_rows,
            )
        except AppToolError:
            return {}
        self._scheme_issued = parse_scheme_issued(response.bindings or [])
        self._scheme_issued_fetched_at = time.time()
        return self._scheme_issued

    async def describe_scheme(self, graph_uri: str) -> list[SchemeInfo]:
        """Everything the graph says about the scheme(s) it publishes: labels, prose, dates, levels."""
        properties = await self.execute(
            build_scheme_properties_query(graph_uri),
            timeout_seconds=self._catalog_query_timeout_seconds,
            max_rows=self._catalog_query_max_rows,
        )
        if not properties.bindings:
            raise AppToolError(
                ErrorCode.NOT_FOUND,
                f"Aucun skos:ConceptScheme dans <{graph_uri}>. Verifie le nom avec search_rmes_graphs "
                "(categorie 'nomenclatures') : tous les graphes de codes n'en publient pas (les tables "
                "de correspondance xkos, par exemple).",
            )

        counts = await self.execute(
            build_scheme_counts_query(graph_uri),
            timeout_seconds=self._catalog_query_timeout_seconds,
            max_rows=self._catalog_query_max_rows,
        )
        levels = await self.execute(
            build_levels_query(graph_uri),
            timeout_seconds=self._catalog_query_timeout_seconds,
            max_rows=self._catalog_query_max_rows,
        )
        return parse_schemes(
            properties.bindings or [],
            counts.bindings or [],
            levels.bindings or [],
        )

    async def get_quality_report(self, target: str, text_format: str) -> QualityReportOutput:
        """Assemble the quality report of an operation or indicator, with its SIMS attributes."""
        lookup = await self.execute(
            build_report_lookup_query(target),
            timeout_seconds=self._catalog_query_timeout_seconds,
            max_rows=self._catalog_query_max_rows,
        )
        rows = lookup.bindings or []
        if not rows:
            raise AppToolError(
                ErrorCode.NOT_FOUND,
                f"Aucun rapport qualite ne cible '{target}'. Essaie l'identifiant de l'operation "
                "('s2277'), celui du rapport ('2278'), ou une URI id.insee.fr complete.",
            )

        # A bare number is ambiguous: "2278" is a report id, but it is also an operation number, and
        # `s2278` belongs to a different report. Prefer the graph named after the target, then the
        # matching identifier, then a target whose URI ends with it.
        rows.sort(key=lambda binding: _report_match_rank(binding, target))
        graph_uri = rows[0]["g"]["value"]
        report_uri = rows[0]["r"]["value"]

        metadata = await self.execute(
            build_report_metadata_query(graph_uri, report_uri),
            timeout_seconds=self._catalog_query_timeout_seconds,
            max_rows=self._catalog_query_max_rows,
        )
        labels: dict[str, str] = {}
        created = modified = report_id = target_uri = None
        for binding in metadata.bindings or []:
            predicate = binding["p"]["value"]
            value = binding["o"]["value"]
            language = binding["o"].get("xml:lang")
            if predicate == "http://www.w3.org/2000/01/rdf-schema#label" and language:
                labels[language] = value
            elif predicate == "http://purl.org/dc/terms/created":
                created = value
            elif predicate == "http://purl.org/dc/terms/modified":
                modified = value
            elif predicate in {
                "http://www.w3.org/ns/adms#identifier",
                "http://www.w3.org/ns/sdmx-mm#identifier",
            }:
                report_id = value
            elif predicate == "http://www.w3.org/ns/sdmx-mm#target":
                target_uri = value

        attributes_response = await self.execute(
            build_report_attributes_query(graph_uri),
            timeout_seconds=self._catalog_query_timeout_seconds,
            max_rows=self._catalog_query_max_rows,
        )
        attribute_rows = attributes_response.bindings or []
        attribute_labels = await self._attribute_labels(
            [row["pred"]["value"] for row in attribute_rows],
        )

        target_label = None
        target_kind = "other"
        if target_uri:
            if "/operations/operation/" in target_uri:
                target_kind = "operation"
            elif "/produits/indicateur/" in target_uri:
                target_kind = "indicator"
            label_response = await self.execute(
                build_target_label_query(target_uri),
                timeout_seconds=self._catalog_query_timeout_seconds,
                max_rows=self._catalog_query_max_rows,
            )
            for binding in label_response.bindings or []:
                if binding["label"].get("xml:lang") in (None, "fr"):
                    target_label = binding["label"]["value"]
                    break

        attributes = parse_report_attributes(
            attribute_rows,
            attribute_labels,
            text_format,
            MAX_REPORT_VALUE_CHARS,
        )
        return QualityReportOutput(
            report_uri=report_uri,
            report_id=report_id,
            graph=graph_uri,
            labels=labels,
            created=created,
            modified=modified,
            target=target_uri,
            target_label=target_label,
            attributes=attributes,
            attribute_count=len(attributes),
            target_kind=target_kind,
        )

    async def _attribute_labels(self, attribute_uris: list[str]) -> dict[str, str]:
        """Human labels for the attribute codes, when the SIMS-FR reference graph has them.

        A per-report attribute (`/qualite/attribut/2278/S.3.1`) borrows the label of its shared
        counterpart (`/qualite/simsv2fr/attribut/S.3.1`), so both URIs are looked up at once and the
        answer is keyed by the canonical one.
        """
        canonical = sorted({canonical_attribute_uri(uri) for uri in attribute_uris})
        if not canonical:
            return {}
        response = await self.execute(
            build_attribute_labels_query(canonical),
            timeout_seconds=self._catalog_query_timeout_seconds,
            max_rows=self._catalog_query_max_rows,
        )
        return {
            binding["a"]["value"]: binding["label"]["value"]
            for binding in response.bindings or []
            if binding["label"].get("xml:lang") in (None, "fr")
        }

    async def walk_hierarchy(
        self,
        graph_uri: str,
        code: str,
        direction: Literal["down", "up"],
        depth: int,
    ) -> WalkHierarchyOutput:
        """Walk `depth` levels from a code, downward (narrower) or upward (broader).

        Breadth-first, one query per level rather than one recursive query: the walk then costs a
        bounded number of round-trips and can stop at the node budget instead of asking the endpoint
        for a tree it would have to abandon.
        """
        roots_response = await self.execute(
            build_code_lookup_query(graph_uri, code),
            timeout_seconds=self._catalog_query_timeout_seconds,
            max_rows=self._catalog_query_max_rows,
        )
        roots = parse_nodes(roots_response.bindings or [], "c")
        if not roots:
            raise AppToolError(
                ErrorCode.NOT_FOUND,
                f"Aucun concept de notation '{code}' dans <{graph_uri}>. La notation depend de "
                "l'edition : '05' existe en NAF 2025 comme en NAF rev. 2, mais pas forcement dans "
                "le graphe demande.",
            )

        frontier = list(roots.values())
        seen_nodes = len(frontier)
        depth_reached = 0
        truncated = False

        for _ in range(depth):
            if not frontier or truncated:
                break
            children_response = await self.execute(
                build_children_query(graph_uri, [node.uri for node in frontier], direction),
                timeout_seconds=self._catalog_query_timeout_seconds,
                max_rows=self._catalog_query_max_rows,
            )
            found: dict[str, dict[str, dict[str, Any]]] = {}
            for binding in children_response.bindings or []:
                found.setdefault(binding["p"]["value"], {})[binding["c"]["value"]] = binding
            next_level: list[HierarchyNode] = []
            for node in frontier:
                raw_children = found.get(node.uri, {})
                # One node per child URI, carrying the code and label the query returned with it.
                node.children = [
                    HierarchyNode(
                        uri=binding["c"]["value"],
                        code=binding.get("code", {}).get("value"),
                        label=binding.get("label", {}).get("value"),
                        level=level_of(binding["c"]["value"]),
                    )
                    for binding in (raw_children[uri] for uri in sorted(raw_children))
                ]
                next_level.extend(node.children)
            depth_reached += 1
            seen_nodes += len(next_level)
            if seen_nodes > self._hierarchy_max_nodes:
                truncated = True
            frontier = next_level

        return WalkHierarchyOutput(
            graph=graph_uri,
            direction=direction,
            roots=list(roots.values()),
            truncated=truncated,
            depth_reached=depth_reached,
        )
