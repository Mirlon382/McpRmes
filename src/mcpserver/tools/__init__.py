"""Tool registration entrypoint.

The only place that knows about the MCP server. Every RMES tool is registered here, each as a plain
function -- none of them carries a registration wrapper. Each takes its service through `Depends`, so
no tool owns state of its own.

Two families, and the split matters more than the count:

  raw access  -- `search_rmes_graphs`, `describe_rmes_resource`, `run_rmes_sparql`: the store as it
                 is, for a caller that knows what to ask.
  questions   -- `search_concepts`, `describe_scheme`, `walk_hierarchy`, `get_quality_report`: the
                 fixed shapes an LLM would otherwise have to write SPARQL for, and get wrong.
"""

from fastmcp import FastMCP
from mcp.types import ToolAnnotations

from ..settings import Settings
from .rmes.describe_resource_tool import describe_rmes_resource
from .rmes.describe_scheme_tool import describe_scheme
from .rmes.quality_report_tool import get_quality_report
from .rmes.run_sparql_tool import run_rmes_sparql
from .rmes.search_concepts_tool import search_concepts
from .rmes.search_graphs_tool import search_rmes_graphs
from .rmes.walk_hierarchy_tool import walk_hierarchy

# Les tools sont consultatifs, ne modifient pas leur environnement
READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    openWorldHint=False,
    idempotentHint=True,
)


def register_tools(mcp: FastMCP, settings: Settings) -> None:
    """Register the tools."""
    mcp.tool(search_rmes_graphs, annotations=READ_ONLY)
    mcp.tool(describe_rmes_resource, annotations=READ_ONLY)
    mcp.tool(run_rmes_sparql, annotations=READ_ONLY)
    mcp.tool(search_concepts, annotations=READ_ONLY)
    mcp.tool(describe_scheme, annotations=READ_ONLY)
    mcp.tool(walk_hierarchy, annotations=READ_ONLY)
    mcp.tool(get_quality_report, annotations=READ_ONLY)
