"""Tool servers shipped with Orapheo (Model Context Protocol, stdio transport).

Each module runs as ``python -m orapheo.mcp_servers.<name>``. Their stdout carries the
protocol: nothing else may be printed there (child processes get their own stdout).
"""
