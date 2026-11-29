"""Tool: walk_hierarchy."""

from fastmcp.dependencies import Depends

from ...lifespan.rmes import get_rmes_graph_store_service
from ...models.rmes import ConceptCode, HierarchyDepth, HierarchyDirection, SchemeName, WalkHierarchyOutput
from ...services.rmes.graph_refs import resolve_existing_graph
from ...services.rmes.graph_store_service import RmesGraphStoreService


async def walk_hierarchy(
    scheme: SchemeName,
    code: ConceptCode,
    direction: HierarchyDirection = "down",
    depth: HierarchyDepth = 1,
    rmes_graph_store_service: RmesGraphStoreService = Depends(get_rmes_graph_store_service),
) -> WalkHierarchyOutput:
    """Descend ou remonte la hierarchie d'une nomenclature a partir d'un code, niveau par niveau.

    "Qu'y a-t-il sous la section J ?", "a quoi appartient la classe 05.1 ?" : renvoie l'arbre, chaque
    noeud portant son code, son libelle et son niveau. `direction='down'` suit `skos:narrower`,
    `direction='up'` suit `skos:broader`.

    PERIMETRE -- RMES ne contient aucune serie statistique : ni PIB, ni prix, ni emploi, ni valeur
    d'indicateur. La hierarchie est celle des nomenclatures ; seule exception, les populations legales
    par commune et canton 2010-2016 (`demo/popleg<annee>`). Pour un chiffre, adresse-toi aux sources
    de donnees de l'Insee (api.insee.fr).

    WHEN TO USE
    - Classify text: walk down from a section to find the terminal code that fits.
    - Roll a fine code up to the level a table is published at.

    WHEN NOT TO USE
    - You do not have a code yet: start with `search_concepts`.

    `truncated=true` signale que le budget de noeuds a ete atteint : reduis `depth` ou pars d'un code
    plus bas. Un meme code peut exister a plusieurs niveaux (NA 2008 publie plusieurs agregations) :
    `roots` en renvoie alors plusieurs.
    """
    rows = await rmes_graph_store_service.fetch_graph_rows()
    row = resolve_existing_graph(scheme, rows, rmes_graph_store_service.graph_base_uri)
    return await rmes_graph_store_service.walk_hierarchy(
        graph_uri=row.graph,
        code=code,
        direction=direction,
        depth=depth,
    )
