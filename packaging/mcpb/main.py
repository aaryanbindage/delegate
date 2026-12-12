"""Entry point inside delegate.mcpb (Claude Desktop extension): the delegate package sits next to this file."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from delegate.mcp import serve  # noqa: E402

serve()
