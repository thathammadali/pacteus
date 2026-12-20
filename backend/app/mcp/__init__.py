"""MCP client: use Model Context Protocol servers (the ones Claude Desktop, Claude Code, Cursor and VS Code use) from Pacteus.

spec.py     the server entry Pacteus stores, and import of other tools' config files
bundle.py   install of .mcpb / .dxt extension bundles (Claude Desktop's extension format)
manager.py  starts servers, keeps them running while used, lists and calls their tools
policy.py   which tools run freely, which ask first, which are blocked
See docs/MCP.md."""
