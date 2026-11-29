"""Tool: describe_scheme."""

from fastmcp.dependencies import Depends

from ...lifespan.rmes import get_rmes_graph_store_service
from ...models.rmes import DescribeSchemeOutput, SchemeName
from ...services.rmes.graph_refs import resolve_existing_graph
from ...services.rmes.graph_store_service import RmesGraphStoreService


async def describe_scheme(
    scheme: SchemeName,
    rmes_graph_store_service: RmesGraphStoreService = Depends(get_rmes_graph_store_service),
) -> DescribeSchemeOutput:
    """Decrit une nomenclature : libelles, texte de cadrage, dates, statut, chaine d'editions, niveaux.

    Repond a "quelle nomenclature, quelle edition, et jusqu'ou descend-elle" sans ecrire de SPARQL :
    le libelle exact, la description, `issued`, la date de derniere mise a jour, le statut de
    diffusion, l'edition que celle-ci remplace (`xkos:after`), la serie a laquelle elle appartient,
    le nombre de concepts, les concepts racines et la liste ORDONNEE des niveaux.

    PERIMETRE -- RMES ne contient aucune serie statistique : ni PIB, ni prix, ni emploi, ni valeur
    d'indicateur. Cette nomenclature range des concepts, pas des observations ; seule exception, les
    populations legales par commune et canton 2010-2016 (`demo/popleg<annee>`). Pour un chiffre,
    adresse-toi aux sources de donnees de l'Insee (api.insee.fr).

    WHEN TO USE
    - Before querying a nomenclature: which of `naf`, `nafr1`, `nafr2`, `naf2025` applies to your data.
    - To learn the level names and their order, instead of guessing them from the URIs.
    - To check whether the edition you have was superseded, and by what.

    WHEN NOT TO USE
    - You want the codes themselves: use `search_concepts` or `walk_hierarchy`.

    Un graphe peut publier plusieurs schemes (le graphe `na08` en contient quatre, un par niveau
    d'agregation de la NA 2008) : `schemes` les renvoie tous plutot que d'en choisir un.
    """
    rows = await rmes_graph_store_service.fetch_graph_rows()
    row = resolve_existing_graph(scheme, rows, rmes_graph_store_service.graph_base_uri)
    schemes = await rmes_graph_store_service.describe_scheme(row.graph)
    return DescribeSchemeOutput(graph=row.graph, schemes=schemes)
