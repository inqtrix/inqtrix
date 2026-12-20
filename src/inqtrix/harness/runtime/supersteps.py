"""Translate remaining work into a technical recursion bound for one graph invocation."""

# A conversation turn includes the inbox, approval and planner nodes.
# Roles omit those nodes and fit within the same conservative bound.
SUPERSTEPS_PER_TOOL_TURN = 9
ANSWER_TURN_SUPERSTEPS = 9


def step_ceiling(tool_turns: int) -> int:
    """Leave room for the final answer or the completion of a turn parked mid-graph."""
    return ANSWER_TURN_SUPERSTEPS + tool_turns * SUPERSTEPS_PER_TOOL_TURN
