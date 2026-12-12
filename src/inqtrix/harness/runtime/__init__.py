"""The runtime of the harness (K2): where operations meet the agent framework.

Only the composition root imports this package; the kernel and the plugins never do.
"""

from inqtrix.harness.runtime.middleware.turn_hooks import build_turn_middleware
from inqtrix.harness.runtime.tool_binding import ToolHost, build_model_tools, project_result

__all__ = ["ToolHost", "build_model_tools", "build_turn_middleware", "project_result"]
