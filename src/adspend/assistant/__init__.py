"""The assistant: a model that answers account managers' questions from the warehouse's tools.

The loop, the prompt and the figure checks are plain code; the model and the tools are adapters
behind the ports in `types`, Gemini's REST API and an MCP client.
"""
