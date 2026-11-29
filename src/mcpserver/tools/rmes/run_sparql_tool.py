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
from ...services.rmes.graph_store_service import RmesGraphStoreService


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

    Lecture seule : les operations de mise a jour (INSERT, DELETE, LOAD, CLEAR, DROP, ...) et les
    requetes federees (SERVICE) sont refusees avant envoi.

    Bonnes pratiques :
    - Toujours filtrer sur un ou plusieurs graphes precis avec GRAPH <uri> { ... } ou
      VALUES ?g { <uri1> <uri2> } plutot que de scanner tous les graphes.
    - Toujours ajouter FILTER(lang(?label) = "fr") sur les litteraux SKOS pour eviter les
      doublons multilingues.
    - Une clause LIMIT est fortement recommandee ; si absente, `max_rows` est ajoutee
      automatiquement (indique dans la reponse via `limit_added`/`hint`).
    - Vocabulaires : skos (concepts, labels, broader/narrower), xkos (nomenclatures
      statistiques : ClassificationLevel, ExplanatoryNote), dcterms (metadonnees),
      rdf.insee.fr/def/{geo,demo,base}# (vocabulaires INSEE).

    Vocabulaires principaux rencontres dans cette base (au-dela de skos/xkos/dcterms) :
    - sdmx-mm: (http://www.w3.org/ns/sdmx-mm#) -- rapports qualite. Un sdmx-mm:MetadataReport
      a une cible via sdmx-mm:target (vers un id.insee.fr/operations/operation/...) et des
      sdmx-mm:ReportedAttribute rattaches via sdmx-mm:metadataReport.
    - rdf.insee.fr/def/base# -- ontologie pivot : StatisticalOperation,
      StatisticalOperationSeries, StatisticalOperationFamily (graphe "operations"),
      StatisticalIndicator (graphe "produits"), StatutDiffusion...
    - org: (http://www.w3.org/ns/org#) -- Organization / OrganizationalUnit (graphes
      "organisations" et "organisations/insee").
    - dcat: (http://www.w3.org/ns/dcat#) -- Dataset / CatalogRecord (graphe "catalogue").

    Exemple -- recherche de codes NAF contenant "extraction" :
        PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
        SELECT ?s ?label WHERE {
          GRAPH <http://rdf.insee.fr/graphes/codes/naf2025> {
            ?s skos:prefLabel ?label .
            FILTER(lang(?label) = "fr")
            FILTER(CONTAINS(LCASE(STR(?label)), "extraction"))
          }
        } LIMIT 10

    Les requetes CONSTRUCT/DESCRIBE renvoient du Turtle (`format="turtle"`, champ `turtle`)
    plutot que des lignes (`format="json"`, champs `variables`/`bindings`).
    Les requetes ASK renvoient leur reponse dans le champ `boolean` (true/false), sans lignes.
    """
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
    return SparqlOutput(
        format="json",
        limit_added=response.limit_added,
        hint=response.hint,
        variables=response.variables,
        bindings=response.bindings,
        boolean=response.boolean,
    )
