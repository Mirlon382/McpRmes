"""Tool: run_rmes_sparql."""

from fastmcp.dependencies import Depends

from ...lifespan.rmes import get_rmes_graph_store_service
from ...models.rmes import (
    DEFAULT_QUERY_TIMEOUT_SECONDS,
    DEFAULT_ROW_LIMIT,
    MaxRows,
    SparqlOutput,
    SparqlQuery,
    TimeoutSeconds,
)
from ...services.rmes.graph_store_service import RmesGraphStoreService, next_offset_for, parse_page


async def run_rmes_sparql(
    sparql_query: SparqlQuery,
    timeout_seconds: TimeoutSeconds = DEFAULT_QUERY_TIMEOUT_SECONDS,
    max_rows: MaxRows = DEFAULT_ROW_LIMIT,
    rmes_graph_store_service: RmesGraphStoreService = Depends(get_rmes_graph_store_service),
) -> SparqlOutput:
    """Execute une requete SPARQL libre sur RMES, la base de metadonnees, nomenclatures et
    definitions de l'INSEE.

    PERIMETRE -- RMES ne contient aucune serie statistique : ni PIB, ni prix, ni emploi, ni valeur
    d'indicateur. Une requete qui cherche un chiffre ramene des libelles ou des codes, pas des
    nombres ; les postes d'un rapport qualite sont du texte, pas des mesures. Seule exception, les
    populations legales par commune et canton 2010-2016 (graphes `demo/popleg<annee>`). Pour un
    chiffre, adresse-toi aux sources de donnees de l'Insee (api.insee.fr) : RMES dit ce que la
    statistique signifie, pas ce qu'elle vaut.

    WHEN TO USE
    - Vocabulary, code definitions and classifications, once you know which graphs to target.

    WHEN NOT TO USE
    - You have not called `search_rmes_graphs` yet. Call it first to learn the available graph categories.

    Lecture seule : les operations de mise a jour (INSERT, DELETE, LOAD, CLEAR, DROP, ...), les
    requetes federees (SERVICE) et TRIM() (absent de cet endpoint) sont refuses avant envoi.

    Bonnes pratiques :
    - Filtre toujours sur un ou plusieurs graphes precis : GRAPH <uri> { ... } ou VALUES ?g { ... }.
      Scanner tous les graphes est ce qui fait abandonner la requete (502/503/504) sur cet endpoint.
    - Ajoute FILTER(lang(?label) = "fr") sur les libelles SKOS, sinon chaque concept revient en double.
    - Ecris LIMIT toi-meme ; sans clause, `max_rows` est ajoute (champ `limit_added`). Pour paginer,
      `LIMIT n OFFSET m` : la reponse renvoie `next_offset` tant qu'il reste des lignes, et `null`
      quand la page est la derniere.

    Vocabulaires (skos, xkos, sdmx-mm, rdf.insee.fr/def/base#) et pieges de l'endpoint : lis la
    ressource `rmes://vocabularies`, qui porte la table des prefixes et des exemples verifies. Si ton
    client n'expose pas les ressources, l'essentiel est :
      skos:  <http://www.w3.org/2004/02/skos/core#>
      xkos:  <http://rdf-vocabulary.ddialliance.org/xkos#>
      sdmx-mm: <http://www.w3.org/ns/sdmx-mm#>  (rapports qualite : MetadataReport, target)

    Exemple -- codes NAF 2025 contenant "extraction" :
        PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
        SELECT ?code ?label WHERE {
          GRAPH <http://rdf.insee.fr/graphes/codes/naf2025> {
            ?c skos:notation ?code ; skos:prefLabel ?label .
            FILTER(lang(?label) = "fr")
            FILTER(CONTAINS(LCASE(STR(?label)), "extraction"))
          }
        } LIMIT 10

    Les requetes CONSTRUCT/DESCRIBE renvoient du Turtle (`format="turtle"`, champ `turtle`)
    plutot que des lignes (`format="json"`, champs `variables`/`bindings`).
    Les requetes ASK renvoient leur reponse dans le champ `boolean` (true/false), sans lignes.
    """
    # Read the page the caller asked for before the service appends a LIMIT: the numbers are what
    # `next_offset` is computed from, and the appended one is reported separately in `limit_added`.
    requested_limit, offset = parse_page(sparql_query)

    response = await rmes_graph_store_service.execute(
        query=sparql_query,
        timeout_seconds=timeout_seconds,
        max_rows=max_rows,
    )
    if response.turtle is not None:
        return SparqlOutput(
            format="turtle",
            limit_added=response.limit_added,
            turtle=response.turtle,
        )
    result_count = None if response.bindings is None else len(response.bindings)
    return SparqlOutput(
        format="json",
        limit_added=response.limit_added,
        hint=response.hint,
        variables=response.variables,
        bindings=response.bindings,
        boolean=response.boolean,
        result_count=result_count,
        # ASK has no rows to page; a CONSTRUCT answer is one document, not a page.
        next_offset=(
            next_offset_for(requested_limit, offset, result_count, response.limit_added)
            if result_count is not None
            else None
        ),
    )
