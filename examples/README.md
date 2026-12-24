# Examples

| File | What it shows |
|---|---|
| [`cursor.json`](cursor.json), [`claude-desktop.json`](claude-desktop.json) | Cursor and Claude Desktop over HTTP with the user's token; Claude Desktop through the `mcp-remote` bridge |
| [`vscode-mcp.json`](vscode-mcp.json) | VS Code's `.vscode/mcp.json` over HTTP; the token is asked through `inputs` and kept out of the file |
| [`mcp-stdio.json`](mcp-stdio.json) | Claude Desktop or Cursor launching the server over stdio (`uvx akko-mcp-atlas==0.2.0`), the user's token in `MCP_USER_TOKEN`, the client secret read from a file (`ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET_FILE`) |
| [`mistral_agents.py`](mistral_agents.py) | an agent on Mistral's Agents API with the official `mistralai` SDK, whose MCP client runs in your process with the user's token: `search_entities` to find tables and columns, `describe_catalog_table` to read one by its Trino name, `get_lineage` to follow its data, `get_term` for the business vocabulary |

The server verifies the user's token at the door (its audience must be the server's own) and,
by default, reads Atlas as that user, with a token for Atlas it obtains by token exchange: what
the agent learns is what Atlas and Ranger let that user see, and every tool only reads.
