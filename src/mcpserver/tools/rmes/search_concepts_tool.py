"""Tool: search_concepts."""

from fastmcp.dependencies import Depends

from ...lifespan.rmes import get_rmes_graph_store_service
from ...models.rmes import (
    DEFAULT_SEARCH_LIMIT,
    SchemeName,
    SearchConceptsOutput,
    SearchLanguage,
    SearchLimit,
    SearchText,
)
from ...services.rmes.graph_refs import resolve_existing_graph
from ...services.rmes.graph_store_service import RmesGraphStoreService
from ...services.rmes.graph_taxonomy import filter_graph_rows

NOMENCLATURE_CATEGORY = "nomenclatures"


async def search_concepts(
    text: SearchText,
    scheme: SchemeName | None = None,
    lang: SearchLanguage = "fr",
    limit: SearchLimit = DEFAULT_SEARCH_LIMIT,
    rmes_graph_store_service: RmesGraphStoreService = Depends(get_rmes_graph_store_service),
) -> SearchConceptsOutput:
    """Trouve les codes dont le libelle contient un mot, dans toutes les nomenclatures ou dans une seule.

    C'est le point d'entree quand on part d'un mot et non d'un code : "houille", "commerce de gros",
    "chomage". Chaque resultat porte la nomenclature, le code, le libelle, le niveau et le graphe a
    interroger ensuite.

    PERIMETRE -- RMES ne contient aucune serie statistique : ni PIB, ni prix, ni emploi, ni valeur
    d'indicateur. Cette recherche ramene des libelles et des codes, jamais un chiffre ; seule
    exception, les populations legales par commune et canton 2010-2016 (`demo/popleg<annee>`). Pour un
    chiffre, adresse-toi aux sources de donnees de l'Insee (api.insee.fr).

    WHEN TO USE
    - You have a word, a theme or a partial label and need the code, the scheme or the exact wording.
    - Before `run_rmes_sparql`: it saves guessing which graph to query and how the label is spelled.

    WHEN NOT TO USE
    - You already have a code or a URI: use `walk_hierarchy` or `describe_rmes_resource`.
    - You want figures: this store holds metadata.

    Le classement est visible dans `score` : 3 = libelle exact, 2 = commence par le terme,
    1 = contient le terme. `truncated=true` signifie qu'il y a plus de resultats que la page : affine
    le terme plutot que d'augmenter `limit`.
    """
    rows = await rmes_graph_store_service.fetch_graph_rows()

    if scheme:
        graph_uris = [resolve_existing_graph(scheme, rows, rmes_graph_store_service.graph_base_uri).graph]
    else:
        graph_uris = [
            row.graph
            for row in filter_graph_rows(
                rows=rows,
                graph_uri_substring=None,
                graph_category=NOMENCLATURE_CATEGORY,
                graph_base_uri=rmes_graph_store_service.graph_base_uri,
            )
        ]

    return await rmes_graph_store_service.search_concepts(
        graph_uris=graph_uris,
        term=text,
        lang=lang,
        limit=limit,
    )
