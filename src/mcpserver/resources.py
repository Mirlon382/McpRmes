"""MCP resources: reference material a model reads on demand instead of on every session.

Tool descriptions are paid for by every client, on every conversation. The vocabulary table and the
endpoint's quirks are long, and needed only once a model is actually writing SPARQL, so they live
here and the tool description points at them. A client that does not surface resources still gets the
short version, which is why the description keeps the two traps that cost the most.
"""

from fastmcp import FastMCP

VOCABULARIES_URI = "rmes://vocabularies"

VOCABULARIES_TEXT = """# Vocabulaires et pieges de l'endpoint RMeS

## Graphes

`search_rmes_graphs` liste les familles et leurs graphes. Les URI commencent par
`http://rdf.insee.fr/graphes/` :

- `codes/<nom>` -- nomenclatures (naf2025, nafr2, cpfr21, cpf2025, pcs2020, coicop2018, eap2025...)
- `qualite/rapport/<id>` -- un rapport qualite par operation documentee (645 graphes)
- `qualite/simsv2fr` -- vocabulaire SIMS-FR qui porte les libelles des attributs qualite
- `operations` -- catalogue des operations statistiques
- `demo/popleg<annee>` -- populations legales 2010-2016 (les seules valeurs chiffrees du store)
- `geo/cog` -- code officiel geographique

## Vocabulaires

- `skos:` concepts, prefLabel/altLabel, notation, broader/narrower, inScheme, hasTopConcept
- `xkos:` nomenclatures statistiques : levels (liste rdf), after (edition precedente), belongsTo,
  sourceConcept/targetConcept pour les tables de correspondance
- `sdmx-mm:` rapports qualite : MetadataReport, target, ReportedAttribute, metadataReport
- `rdf.insee.fr/def/base#` ontologie pivot : StatisticalOperation, StatisticalIndicator,
  disseminationStatus, html (texte SIMS), additionalMaterial
- `dcterms:`, `dce:description`, `pav:lastRefreshedOn`, `prov:`, `org:`, `dcat:`

## Pieges verifies sur cet endpoint (Virtuoso)

- **TRIM() n'existe pas** : la requete est rejetee a l'analyse. Pour tester un espace, utilise
  `STRENDS(STR(?x), " ")` ou `CONCAT(STR(?a), " ") = STR(?b)` ; pour normaliser, `LCASE()` et
  `REPLACE()` sont disponibles.
- **Les jointures lourdes finissent en 504** (la passerelle abandonne avant le store). Filtre sur un
  `GRAPH <uri>` precis, reduis les graphes d'un `VALUES`, ou coupe la requete en deux.
- **Un FILTER non-agrege dans une projection GROUP BY est refuse** : passe par une sous-requete
  `{ SELECT (SUBSTR(...) AS ?x) WHERE { ... } }` puis groupe sur `?x`.
- **Les libelles sont repetes par langue** : `FILTER(lang(?label) = "fr")`, sinon chaque concept
  apparait deux fois.
- **Les listes rdf:List** (`xkos:levels`) ne se lisent pas en SELECT simple : `describe_scheme` les
  deboite dans l'ordre.

## Exemples

Codes NAF 2025 dont le libelle contient "extraction" :

    PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
    SELECT ?code ?label WHERE {
      GRAPH <http://rdf.insee.fr/graphes/codes/naf2025> {
        ?c skos:notation ?code ; skos:prefLabel ?label .
        FILTER(lang(?label) = "fr")
        FILTER(CONTAINS(LCASE(STR(?label)), "extraction"))
      }
    } LIMIT 10

Correspondance NAF rev. 2 -> CPF rev. 2.1 pour la division 05 :

    PREFIX xkos: <http://rdf-vocabulary.ddialliance.org/xkos#>
    SELECT ?cpf WHERE {
      GRAPH <http://rdf.insee.fr/graphes/codes/nafr2-cpfr21> {
        ?a xkos:sourceConcept <http://id.insee.fr/codes/nafr2/division/05> ;
           xkos:targetConcept ?cpf
      }
    }

Rapport qualite d'une operation, sans passer par `get_quality_report` :

    PREFIX sdmx-mm: <http://www.w3.org/ns/sdmx-mm#>
    SELECT ?report ?attr WHERE {
      GRAPH ?g {
        ?report sdmx-mm:target <http://id.insee.fr/operations/operation/s2277> .
        ?attr sdmx-mm:metadataReport ?report .
      }
      FILTER(STRSTARTS(STR(?g), "http://rdf.insee.fr/graphes/qualite/rapport/"))
    } LIMIT 20
"""


def _vocabularies() -> str:
    """The vocabulary table and the endpoint's traps, for a model that is about to write SPARQL."""
    return VOCABULARIES_TEXT


def register_resources(mcp: FastMCP) -> None:
    """Publish the reference material. One resource: everything else is a tool."""
    mcp.resource(VOCABULARIES_URI, mime_type="text/markdown", name="vocabulaires-rmes")(_vocabularies)
