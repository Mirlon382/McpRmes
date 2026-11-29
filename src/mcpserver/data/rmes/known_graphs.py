"""Graph paths this server knows to be misleading, and what to do about them.

Static reference data, like the family table next to it: no behaviour beyond two lookups.

Two things live here, both discovered by auditing the store rather than by reading its docs:

  SUPERSEDED_GRAPHS -- a second publication of a dataset that already has a graph. Listing both
  makes "which graph holds this?" have two answers, and querying both double-counts. The alias is
  suppressed from the listing and the canonical path is reported in its place.

  BROKEN_GRAPHS -- a graph that cannot be used as published. `qualite/rapport/null` is a report
  whose id was serialised as the string "null": it holds six attribute texts for operation 2255 and
  declares no target, so it is invisible to any query that joins on `sdmx-mm:target`. Keeping it in
  the listing advertises 645 reports when 644 are addressable.

Both lists are keyed by the path part of the graph URI (what the family rules match on), so the same
entry works for any store whose graphs sit under the configured base.
"""

from dataclasses import dataclass
from typing import Literal

# path -> the path that carries the same dataset
SUPERSEDED_GRAPH_ALIASES: dict[str, str] = {
    # NAF/NA 2008 published twice: same 41,148 triples, same four ConceptSchemes, ~65 triples apart.
    "codes/na08": "codes/na2008",
}

# path -> why it cannot be used
BROKEN_GRAPHS: dict[str, str] = {
    "qualite/rapport/null": (
        "Identifiant de rapport serialise en 'null' : six textes d'attributs pour l'operation 2255, "
        "aucune cible sdmx-mm:target. Le rapport n'est pas adressable par son identifiant."
    ),
}

SuppressedReason = Literal["alias", "broken"]


@dataclass(frozen=True)
class SuppressedGraph:
    """A graph the listing hides, and where its content actually lives."""

    path: str
    reason: SuppressedReason
    canonical: str | None
    note: str


def suppressed_graphs() -> list[SuppressedGraph]:
    """Every graph the listing hides, in a stable order: aliases first, then the broken ones."""
    return [
        SuppressedGraph(
            path=path,
            reason="alias",
            canonical=canonical,
            note=f"Seconde publication du meme jeu de donnees que {canonical} ; interroge ce dernier.",
        )
        for path, canonical in SUPERSEDED_GRAPH_ALIASES.items()
    ] + [SuppressedGraph(path=path, reason="broken", canonical=None, note=note) for path, note in BROKEN_GRAPHS.items()]


def is_suppressed(path: str) -> bool:
    """True for a path the listing must not advertise."""
    return path in SUPERSEDED_GRAPH_ALIASES or path in BROKEN_GRAPHS
