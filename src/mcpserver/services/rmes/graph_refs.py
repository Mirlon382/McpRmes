"""Turning whatever a caller calls a graph into the graph URI the store actually holds.

A caller says `naf2025`, `codes/naf2025` or the full URI; all three mean one graph. Resolution is
against the cached listing rather than the URI grammar alone, so a typo becomes a message listing the
names that do exist instead of a query that returns nothing.
"""

from ...data.rmes.known_graphs import SUPERSEDED_GRAPH_ALIASES
from ...errors import AppToolError, ErrorCode
from ...models.rmes import GraphRow

MAX_SUGGESTIONS = 3


def graph_uri_for(reference: str, graph_base_uri: str) -> str:
    """`naf2025` -> `.../graphes/codes/naf2025`; a path or a full URI is kept as given."""
    if reference.startswith(("http://", "https://")):
        return reference
    if "/" in reference:
        return graph_base_uri + reference.lstrip("/")
    return f"{graph_base_uri}codes/{reference}"


def resolve_existing_graph(reference: str, rows: list[GraphRow], graph_base_uri: str) -> GraphRow:
    """Return the cached row for the graph the caller named, or explain what does exist.

    An alias is resolved to the graph that holds the data: asking for `na08` answers with `na2008`,
    because those are the same 41,148 triples and only one of them is listed.
    """
    wanted = graph_uri_for(reference, graph_base_uri)
    path = wanted[len(graph_base_uri) :] if wanted.startswith(graph_base_uri) else wanted
    canonical_path = SUPERSEDED_GRAPH_ALIASES.get(path)
    if canonical_path:
        wanted = graph_base_uri + canonical_path

    for row in rows:
        if row.graph == wanted:
            return row

    needle = reference.lower()
    suggestions = [row.graph for row in rows if needle in row.graph.lower()][:MAX_SUGGESTIONS]
    hint = ""
    if suggestions:
        hint = " Proches de ce que tu cherches : " + ", ".join(f"<{uri}>" for uri in suggestions) + "."
    raise AppToolError(
        ErrorCode.NOT_FOUND,
        f"Graphe '{reference}' introuvable.{hint} Liste-les avec search_rmes_graphs, ou passe un nom "
        "court ('naf2025'), un chemin ('codes/naf2025') ou une URI complete.",
    )
