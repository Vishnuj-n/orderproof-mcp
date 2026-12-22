# Route Genie through the same MCP tools as external clients

Genie calls the public tool contract through an MCP client even though both run in one FastAPI service. The extra HTTP hop exercises the same schemas, user isolation and checkout errors the judges encounter. The MCP and HTTP routes delegate all writes to the same commerce code so neither route can bypass those checks.
