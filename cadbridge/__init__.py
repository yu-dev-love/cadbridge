"""cadbridge - SolidWorks + Proteus automation for LLM harnesses.

Public surface:
    dsl.normalize(job) -> (norm, error)
    solidworks.SwRunner(api).run(norm)
    proteus.ProteusDriver(backend).run(steps)
    mcp_server: stdio MCP endpoint (python -m cadbridge.mcp_server)
"""

__version__ = "1.0.0"
