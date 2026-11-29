"""Pydantic schemas for RMES (SPARQL) tools."""

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, Field, StringConstraints

from ..data.rmes.graph_categories import CATEGORY_DEFINITIONS, FALLBACK_CATEGORY_DEFINITION
from ..settings import load_tool_limits
from .common import MAX_SHORT_TEXT_CHARS, ShortText

# ----------------------------------------------------------------------------------------------------------------------
# Schema bounds --------------------------------------------------------------------------------------------------------
# ----------------------------------------------------------------------------------------------------------------------

# Budgets an operator tunes to what the endpoint can bear: the RMES_QUERY_* settings. They are read once,
# here, because the schema is built from them when the tool is registered; a deployment that changes them
# advertises its own limits under the same tool name, which is the point.
_tool_limits = load_tool_limits()
DEFAULT_QUERY_TIMEOUT_SECONDS = _tool_limits.rmes_query_default_timeout_seconds
MAX_QUERY_TIMEOUT_SECONDS = _tool_limits.rmes_query_max_timeout_seconds
DEFAULT_ROW_LIMIT = _tool_limits.rmes_query_default_max_rows
MAX_ROW_LIMIT = _tool_limits.rmes_query_max_rows

MAX_SPARQL_QUERY_CHARS = 20_000
# Far above any real IRI. Both URIs are interpolated into a query, so they are bounded like it.
MAX_IRI_CHARS = 2048

# Budgets of the fixed-shape catalog tools, also readable from the settings for the same reason.
DEFAULT_SEARCH_LIMIT = _tool_limits.rmes_search_default_limit
MAX_SEARCH_LIMIT = _tool_limits.rmes_search_max_limit
MAX_HIERARCHY_DEPTH = _tool_limits.rmes_hierarchy_max_depth
# A quality report's texts are short, but a few embed whole tables. Each value is clipped to this
# length rather than returned whole: the tool says when it truncated, so a model can ask for the
# attribute again with format='html' instead of silently losing half a sentence.
MAX_REPORT_VALUE_CHARS = 2_000

# ----------------------------------------------------------------------------------------------------------------------
# Enumerations ---------------------------------------------------------------------------------------------------------
# ----------------------------------------------------------------------------------------------------------------------


# Derived from the rule table so a new family cannot be added without becoming selectable.
# "ALL" is not a family: it means "do not filter".
GraphCategoryChoice = StrEnum(
    "GraphCategoryChoice",
    {
        "ALL": "ALL",
        **{entry["key"].upper(): entry["key"] for entry in [*CATEGORY_DEFINITIONS, FALLBACK_CATEGORY_DEFINITION]},
    },
)


# ----------------------------------------------------------------------------------------------------------------------
# Tool parameters ------------------------------------------------------------------------------------------------------
# ----------------------------------------------------------------------------------------------------------------------

# --- search_rmes_graphs ---

GraphUriSubstring = Annotated[
    ShortText | None,
    Field(
        description=(
            "Filtre les graphes dont l'URI contient cette sous-chaine (insensible a la "
            "casse), ex. 'naf' ou 'qualite/rapport'. Active automatiquement le detail "
            f"complet (`graphs`) dans les categories retenues. {MAX_SHORT_TEXT_CHARS} caractères maximum."
        ),
        examples=[
            "naf",
            "qualite/rapport",
            "geo",
        ],
    ),
]

# The server validates in strict mode, where an enum field only accepts an enum instance -- never the
# string a client sends. Converting first keeps "ALL" valid and still refuses an unknown name, with
# the published schema unchanged.
GraphCategory = Annotated[
    GraphCategoryChoice,
    BeforeValidator(lambda value: GraphCategoryChoice(value) if isinstance(value, str) else value),
    Field(description="Categorie de graphes a cibler."),
]

ExpandGraphs = Annotated[
    bool,
    Field(
        description=(
            "Si True, inclut la liste complete des graphes (URI + nb de triplets) pour "
            "chaque categorie retenue, au lieu de seulement quelques exemples. Se "
            "declenche automatiquement si `graph_uri_substring` est fourni ou `graph_category != ALL`."
        ),
    ),
]

# --- describe_rmes_resource ---

# Both URIs below are interpolated into `<...>` in a SPARQL query. The SPARQL grammar already
# forbids these characters inside an IRI, so rejecting them costs no legitimate value and stops a
# crafted URI from closing the brackets and continuing the query. The caller gets a schema error
# naming the parameter instead of a syntax error from RMES.
IRI_PATTERN = r'^[^<>"{}|^`\\\x00-\x20]+$'

ResourceUri = Annotated[
    str,
    Field(
        description=f"URI complete de la ressource RDF a decrire. {MAX_IRI_CHARS} caractères maxi.",
        pattern=IRI_PATTERN,
        max_length=MAX_IRI_CHARS,
        examples=[
            "http://id.insee.fr/codes/naf2025/section/A",
        ],
    ),
]

GraphUri = Annotated[
    str | None,
    Field(
        description=(
            "URI d'un graphe nomme pour restreindre la recherche. Sans cette valeur (None par defaut), "
            f"la recherche se fait sur tous les graphes (plus lent). {MAX_IRI_CHARS} caractères maxi."
        ),
        pattern=IRI_PATTERN,
        max_length=MAX_IRI_CHARS,
    ),
]

# --- run_rmes_sparql ---

# Only blank and oversized queries are refused here; the query form is checked by the service.

SparqlQuery = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_SPARQL_QUERY_CHARS),
    Field(
        description=(
            f"Requete SPARQL complete (SELECT / ASK / CONSTRUCT / DESCRIBE).{MAX_SPARQL_QUERY_CHARS} caractères maxi."
        ),
    ),
]

TimeoutSeconds = Annotated[
    float,
    Field(
        description=f"Timeout en secondes (supérieur à 0 et plafonné à {MAX_QUERY_TIMEOUT_SECONDS}s).",
        gt=0,
        le=MAX_QUERY_TIMEOUT_SECONDS,
    ),
]

MaxRows = Annotated[
    int,
    Field(
        description=f"Limite de lignes ajoutee si absente de la requete (de 1 a {MAX_ROW_LIMIT}).",
        ge=1,
        le=MAX_ROW_LIMIT,
    ),
]

# --- search_concepts ---

SearchText = Annotated[
    ShortText,
    Field(
        description=(
            "Mot ou fragment de libelle recherche, insensible a la casse et aux accents. "
            f"Exemples : 'houille', 'commerce de gros', 'chomage'. {MAX_SHORT_TEXT_CHARS} caracteres maxi."
        ),
        examples=["houille", "commerce de gros"],
    ),
]

SearchLanguage = Annotated[
    Literal["fr", "en"],
    Field(description="Langue des libelles interroges : 'fr' (defaut) ou 'en'."),
]

SearchLimit = Annotated[
    int,
    Field(
        description=f"Nombre de resultats renvoyes, du plus pertinent au moins pertinent (1 a {MAX_SEARCH_LIMIT}).",
        ge=1,
        le=MAX_SEARCH_LIMIT,
    ),
]

# --- describe_scheme / walk_hierarchy / get_quality_report ---

# A short graph name ("naf2025"), a path ("codes/naf2025") or a full graph URI. Interpolated into
# `<...>`, so it is bounded by the same rule as the URIs above.
SchemeName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_SHORT_TEXT_CHARS, pattern=IRI_PATTERN),
    Field(
        description=(
            "Nomenclature ciblee : nom court ('naf2025', 'cpfr21'), chemin ('codes/naf2025') ou URI complete du graphe."
        ),
        examples=["naf2025", "cpfr21", "codes/pcs2020"],
    ),
]

HierarchyDirection = Annotated[
    Literal["down", "up"],
    Field(description="'down' suit skos:narrower (enfants), 'up' suit skos:broader (parents)."),
]

HierarchyDepth = Annotated[
    int,
    Field(
        description=f"Nombre de niveaux parcourus (1 a {MAX_HIERARCHY_DEPTH}).",
        ge=1,
        le=MAX_HIERARCHY_DEPTH,
    ),
]

# A notation ("05", "05.1", "A") or a full concept URI. Interpolated into a query, so it is bounded
# by the IRI rule: a code is never allowed to carry the characters that would close `<...>`.
ConceptCode = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_SHORT_TEXT_CHARS, pattern=IRI_PATTERN),
    Field(
        description="Notation du concept ('05', '05.1', 'A') ou URI complete du concept.",
        examples=["05", "05.1", "B"],
    ),
]

ReportTarget = Annotated[
    ShortText,
    Field(
        description=(
            "Cible du rapport qualite : identifiant de rapport ('2278'), identifiant d'operation "
            "('s2277', '2277') ou URI complete de l'un ou de l'autre."
        ),
        examples=["2278", "s2277"],
    ),
]

ReportTextFormat = Annotated[
    Literal["text", "html"],
    Field(
        description=(
            "'text' (defaut) retire le balisage HTML des textes SIMS ; 'html' le conserve, "
            "utile quand la mise en forme porte du sens (listes, tableaux)."
        ),
    ),
]


# ----------------------------------------------------------------------------------------------------------------------
# Result models --------------------------------------------------------------------------------------------------------
# ----------------------------------------------------------------------------------------------------------------------

# --- search_rmes_graphs ---


class GraphRow(BaseModel):
    graph: str
    triples: int


class CategoryBucket(BaseModel):
    category: str
    label: str
    description: str
    count: int
    total_triples: int
    examples: list[str]
    graphs: list[GraphRow] | None = None


class GraphsOutput(BaseModel):
    total_graphs_matched: int
    categories: list[CategoryBucket]
    # Graphs the listing hides on purpose, with the reason: a model that later greps the raw store
    # for graph names should not conclude they were missed by accident.
    suppressed: list["SuppressedGraphEntry"] = []


class SuppressedGraphEntry(BaseModel):
    graph: str
    reason: Literal["alias", "broken"]
    canonical: str | None = None
    note: str


# --- describe_rmes_resource ---


class ResourceProperty(BaseModel):
    graph: str
    direction: Literal["outgoing", "incoming"]
    predicate: str
    value: str
    value_type: str | None = None
    lang: str | None = None


class ResourceOutput(BaseModel):
    uri: str
    properties: list[ResourceProperty]
    count: int


# --- search_concepts ---


class ConceptMatch(BaseModel):
    # Short name of the graph ("naf2025"), plus its full URI: the model needs the first to talk about
    # the nomenclature and the second to write the next query.
    scheme: str
    graph: str
    uri: str
    code: str | None = None
    label: str
    # The path segment that names the level ("division", "groupe", "sousCategorie"...), read off the
    # concept URI. Cheap and usually right; the level nodes themselves are the authoritative source.
    level: str | None = None
    matched_on: Literal["prefLabel", "altLabel"] = "prefLabel"
    # The date the scheme holds codes was issued. Within one score, the newest edition comes first:
    # "Houille" is an exact label in CPF rev.1, rev.2 and 2025 alike, and a model needs to see which
    # one is current without cross-referencing three schemes.
    scheme_issued: str | None = None
    # 3 = exact label, 2 = starts with the term, 1 = contains it. Returned so the ranking is visible
    # rather than something the model has to guess at.
    score: int


class SearchConceptsOutput(BaseModel):
    query: str
    lang: Literal["fr", "en"]
    count: int
    # True when the store held more matches than were returned, so a narrower term is needed.
    truncated: bool
    matches: list[ConceptMatch]


# --- describe_scheme ---


class SchemeLevel(BaseModel):
    """One rung of an `xkos:levels` list, in the order the scheme declares."""

    position: int
    # Level nodes are usually labelled ("Section NAF"); the list item is a URI either way.
    label: str | None = None
    uri: str | None = None


class SchemeInfo(BaseModel):
    uri: str
    label_fr: str | None = None
    label_en: str | None = None
    alt_labels: list[str] = []
    description_fr: str | None = None
    description_en: str | None = None
    issued: str | None = None
    last_refreshed: str | None = None
    dissemination_status: str | None = None
    # The edition chain: `xkos:after` points at the scheme this one replaces.
    after: str | None = None
    belongs_to: str | None = None
    # Both are URIs: the store versions its notes as resources (`.../noteChangement/<date>/fr`),
    # so what comes back is a pointer to read, not a sentence.
    change_note_uri: str | None = None
    scope_note_uri: str | None = None
    concept_count: int
    top_concept_count: int
    levels: list[SchemeLevel]


class DescribeSchemeOutput(BaseModel):
    graph: str
    # A graph can hold several schemes: `na08` publishes four NA-2008 aggregation levels at once, and
    # that is exactly the kind of thing a caller should see rather than have collapsed for them.
    schemes: list[SchemeInfo]


# --- get_quality_report ---


class ReportAttribute(BaseModel):
    # The SIMS code the store uses as the predicate ("S.3.8", "I.18.11").
    code: str
    label: str | None = None
    # Language tag -> text. Repeating attributes (fr and en) are merged here, not returned twice.
    values: dict[str, str]
    truncated: bool = False


class QualityReportOutput(BaseModel):
    report_uri: str
    report_id: str | None = None
    graph: str
    labels: dict[str, str]
    created: str | None = None
    modified: str | None = None
    target: str | None = None
    target_label: str | None = None
    attributes: list[ReportAttribute]
    attribute_count: int
    # Reports that target an indicator rather than an operation exist (55 of them), so the caller is
    # told which kind it got instead of having to infer it from the URI.
    target_kind: Literal["operation", "indicator", "other"] = "other"


# --- walk_hierarchy ---


class HierarchyNode(BaseModel):
    uri: str
    code: str | None = None
    label: str | None = None
    level: str | None = None
    children: list["HierarchyNode"] = []


class WalkHierarchyOutput(BaseModel):
    graph: str
    direction: Literal["down", "up"]
    roots: list[HierarchyNode]
    # True when the node budget or the depth limit stopped the walk before it ran out of tree.
    truncated: bool
    depth_reached: int


# --- run_rmes_sparql ---


class SparqlOutput(BaseModel):
    format: Literal["json", "turtle"] = "json"
    limit_added: int | None = None
    hint: str | None = None
    variables: list[str] | None = None
    bindings: list[dict[str, Any]] | None = None
    # ASK only: the endpoint answers true/false instead of rows.
    boolean: bool | None = None
    turtle: str | None = None
    # How many rows this answer holds, and where the next page starts when the answer filled the
    # page exactly. Both are null for ASK and CONSTRUCT.
    result_count: int | None = None
    next_offset: int | None = None


# Forward references are resolved here rather than left to the first validation call: a test that
# only builds the schema should not be the thing that discovers a typo in a model name.
GraphsOutput.model_rebuild()
HierarchyNode.model_rebuild()
