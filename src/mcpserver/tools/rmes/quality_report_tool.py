"""Tool: get_quality_report."""

from fastmcp.dependencies import Depends

from ...lifespan.rmes import get_rmes_graph_store_service
from ...models.rmes import QualityReportOutput, ReportTarget, ReportTextFormat
from ...services.rmes.graph_store_service import RmesGraphStoreService


async def get_quality_report(
    target: ReportTarget,
    text_format: ReportTextFormat = "text",
    rmes_graph_store_service: RmesGraphStoreService = Depends(get_rmes_graph_store_service),
) -> QualityReportOutput:
    """Rend le rapport qualite qui documente une operation statistique (ou un indicateur), attribut par attribut.

    Repond a "la qualite de cette operation est-elle documentee, et que dit-elle ?" sans connaitre les
    645 graphes de rapports ni la structure SIMS : `target` accepte l'identifiant de l'operation
    ('s2277'), celui du rapport ('2278') ou une URI. Chaque attribut (S.3.1, S.3.8, I.18.11...) est
    renvoye avec son code, son libelle quand il existe, et ses textes par langue.

    PERIMETRE -- RMES ne contient aucune serie statistique : ni PIB, ni prix, ni emploi, ni valeur
    d'indicateur. Les textes d'un rapport qualite sont des evaluations redigees, pas des mesures ;
    seule exception a l'absence de chiffres, les populations legales 2010-2016 (`demo/popleg<annee>`).
    Pour un chiffre, adresse-toi aux sources de donnees de l'Insee (api.insee.fr).

    WHEN TO USE
    - Before citing an INSEE operation: check the documented coverage, precision and timeliness.
    - To answer "why does this series stop in 2019" with the producer's own explanation.

    WHEN NOT TO USE
    - To list which operations exist: query the `operations` graph with `run_rmes_sparql`.

    `text_format='text'` (defaut) retire le balisage des textes SIMS ; 'html' le conserve quand la
    mise en forme porte du sens. Un texte de plus de 2 000 caracteres est coupe et `truncated` le dit.
    """
    return await rmes_graph_store_service.get_quality_report(
        target=target,
        text_format=text_format,
    )
