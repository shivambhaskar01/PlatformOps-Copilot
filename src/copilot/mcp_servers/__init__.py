"""MCP servers exposing the copilot to any MCP-capable client.

Four servers rather than one, so a client can mount only the capability it is
entitled to: ``knowledge`` (read-only RAG) is safe for everyone, while
``kubernetes``, ``terraform`` and ``cicd`` can be withheld from clients that
should not be able to touch infrastructure at all. Least privilege at the
transport boundary, not just in the policy file.
"""

from copilot.mcp_servers.common import Runtime, build_server, envelope

__all__ = ["Runtime", "build_server", "envelope"]
