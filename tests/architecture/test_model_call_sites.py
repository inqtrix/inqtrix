"""Provider completions belong to the gateway and the provider adapters."""

import ast
from pathlib import Path

import inqtrix


ROOT = Path(inqtrix.__file__).parent


def test_workflows_reach_the_model_through_the_gateway():
    bypasses = []
    for path in sorted(ROOT.rglob("*.py")):
        name = path.relative_to(ROOT).as_posix()
        if name == "execution_authority.py" or (name.startswith("providers/") and name != "providers/rerankers.py"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            # Include references handed to executors and dynamic method lookups.
            if isinstance(node, ast.Attribute):
                receiver, method = node.value, node.attr
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
                  and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)):
                receiver, method = node.args[0], node.args[1].value
            else:
                continue
            if method in {"complete_with_metadata", "acomplete_with_metadata", "acomplete_structured", "achat", "astream_chat"}:
                bypasses.append((name, node.lineno, method))
            elif method in {"complete", "acomplete", "complete_structured", "chat"}:
                # The run store completes jobs, a review completes a typed request,
                # and the plugin's model port exposes complete_structured itself.
                target = ast.unparse(receiver).split(".")[-1]
                if target in {"llm", "_llm", "llm_provider", "spi", "provider", "_provider"}:
                    bypasses.append((name, node.lineno, method))
    assert bypasses == []


def test_direct_knowledge_and_analysis_entry_points_bind_provider_work():
    """The operation itself runs in the account, including when there is no enclosing run."""
    for module, owner, operation in (
        ("server/routers/knowledge.py", "create_collection", "create_collection"),
        ("server/routers/knowledge.py", "search", "search_reported"),
        ("server/routers/knowledge.py", "add_document", "add_document"),
        ("services/indexing_service.py", "execute_indexing_operation", "_dispatch_indexing_operation"),
        ("parity/_analysis.py", "generate_llm_analysis_report", "complete_text"),
    ):
        tree = ast.parse((ROOT / module).read_text(encoding="utf-8"))
        [entry] = [
            node for node in ast.walk(tree)
            if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)) and node.name == owner
        ]
        calls = {
            node for node in ast.walk(entry)
            if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] == operation
        }
        guarded = {
            call for block in ast.walk(entry) if isinstance(block, ast.With)
            if any(
                isinstance(value, ast.Call) and ast.unparse(value.func) == "standalone_budget"
                for item in block.items for value in ast.walk(item.context_expr)
            )
            for statement in block.body for call in ast.walk(statement) if call in calls
        }
        assert calls and calls == guarded, (module, owner)
