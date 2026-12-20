"""A bound tool shows the model its own arguments, calls through dispatch and answers as the call ended.

The probe operation stands for every operation a plugin declares with a model tool. The
host is a test double: it admits every call and keeps archived texts in memory. A test
awaits the tool on a configured loop, as the graph's tool node does.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

pytest.importorskip("langgraph")

from langchain_core.messages import AIMessage, ToolMessage  # noqa: E402
from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402
from langgraph.graph import END, START, MessagesState, StateGraph  # noqa: E402
from langgraph.prebuilt import ToolNode, ToolRuntime  # noqa: E402
from langgraph.types import Command  # noqa: E402
from pydantic import BaseModel, ConfigDict, Field, create_model  # noqa: E402

from inqtrix.harness import PluginRegistry, invocation_for  # noqa: E402
from inqtrix.harness.contracts.errors import AuthorizationRevoked, OperationError  # noqa: E402
from inqtrix.harness.contracts.operations import (  # noqa: E402
    InvocationStatus,
    ModelToolSpec,
    OperationResult,
    OperationWarning,
)
from inqtrix.harness.contracts.plugins import PLUGIN_CONTRACT_VERSION, PluginManifest  # noqa: E402
from inqtrix.harness.runtime.tool_binding import build_model_tools  # noqa: E402
from tests.harness.dispatch_probe import ProbeIn, ProbeOut, answering, catalog, completed, segment, spec  # noqa: E402
from tests._process_loop import run_on_configured_loop  # noqa: E402

TOOL = ModelToolSpec(name="probe_tool", description="Read a probe.")


class _Host:
    def __init__(self, *, refusal: str | None = None, prepared: Any = None, failure_artifact: Any = None) -> None:
        self._refusal = refusal
        self._prepared = prepared
        self._failure_artifact = failure_artifact
        self.registry: Any = None
        self.archived: list[tuple[str, str]] = []
        self.segment = segment()

    async def refusal(self, spec):
        return self._refusal

    async def prepare(self, spec, tool_call_id, args):
        return self._prepared

    def failure_text(self, spec, error):
        return None

    def failure_artifact(self, spec, args):
        return self._failure_artifact

    def invocation_for(self, spec, tool_call_id, args):
        return invocation_for(self.registry, spec.operation_id, args, run_id="run_1", tool_call_id=tool_call_id)

    def context(self):
        return self.segment

    async def project(self, spec, result, args):
        return None

    async def archive_text(self, title, text):
        self.archived.append((title, text))
        return "art_1"

    def archive_pointer(self, ref):
        return f"read_canvas(artifact_id={ref})"

    async def offload_if_bulky(self, tool_name, text):
        return text


class _ProjectingHost(_Host):
    """A host that builds the answer of a call itself, from its output and its arguments."""

    async def project(self, spec, result, args):
        return f"Projected {result.output.text}.", {"args": dict(args)}


def _tool(handler, *, model_tool: ModelToolSpec = TOOL, host: _Host | None = None):
    host = host or _Host()
    host.registry = catalog(dataclasses.replace(spec("probe.read", handler), model_tool=model_tool))
    (tool,) = build_model_tools(host.registry, {"probe.read"}, lambda segment: host)
    return tool, host


def _invoke(tool, call: dict) -> ToolMessage:
    """Run one call of *tool* outside a graph: the call carries the runtime a graph would hand it."""
    runtime = ToolRuntime(state={}, context=None, config={}, stream_writer=None, tool_call_id=call["id"], store=None)
    return run_on_configured_loop(tool.ainvoke({**call, "args": {**call["args"], "runtime": runtime}}))


def _call(tool, text: str = "x", call_id: str = "call_1") -> ToolMessage:
    call = {"type": "tool_call", "id": call_id, "name": tool.name, "args": {"text": text}}
    return _invoke(tool, call)


def _answer(model_text: str, **fields):
    async def handler(payload, call):
        return OperationResult(
            status=InvocationStatus.COMPLETED, output=ProbeOut(text=payload.text), model_text=model_text, **fields
        )

    return handler


def test_the_model_sees_the_tools_own_arguments_and_never_the_call_id():
    tool, _host = _tool(_answer("ok"))

    schema = tool.tool_call_schema.model_json_schema()

    assert (tool.name, tool.description, sorted(schema["properties"])) == ("probe_tool", "Read a probe.", ["text"])


def test_a_call_goes_through_dispatch_and_answers_with_text_artifact_and_remarks():
    tool, host = _tool(_answer(
        "Probe read.", tool_artifact={"probe": 1}, warnings=(OperationWarning("probe.partial", "Only a part."),)
    ))

    message = _call(tool, call_id="call_7")

    assert (message.content, message.artifact, message.status) == (
        "Probe read.\nNote (probe.partial): Only a part.", {"probe": 1}, "success",
    )
    assert host.segment.events.emitted == []


def test_a_call_without_artifact_leaves_none_as_a_text_tool_does():
    tool, _host = _tool(_answer("Probe read."))

    assert _call(tool).artifact is None


class _Window(BaseModel):
    start: int
    end: int


def test_a_host_that_answers_itself_reads_the_call_as_plain_data_with_the_defaults_the_model_sees():
    model_tool = dataclasses.replace(
        TOOL, args_model=create_model("probe_tool", text=(str, ...), window=(_Window, ...), depth=(int, 3))
    )
    tool, _host = _tool(_answer("unused"), model_tool=model_tool, host=_ProjectingHost())
    call = {"type": "tool_call", "id": "call_1", "name": tool.name, "args": {"text": "x", "window": {"start": 2, "end": 5}}}

    message = _invoke(tool, call)

    assert (message.content, message.artifact) == (
        "Projected x.", {"args": {"text": "x", "window": {"start": 2, "end": 5}, "depth": 3}},
    )


class _Bounded(BaseModel):
    text: str = Field(min_length=1)


def test_an_argument_the_input_model_refuses_fails_the_call_in_the_words_of_dispatch():
    """The tool's own arguments carry no bounds; what the input model refuses is no raw exception of the tool."""
    calls = []

    async def handler(payload, call):
        calls.append(call)
        return completed(ProbeOut(text=payload.text))

    model_tool = dataclasses.replace(
        TOOL, args_model=create_model("probe_tool", text=(str, ...)), to_input=lambda args: _Bounded(text=args.text)
    )
    tool, _host = _tool(handler, model_tool=model_tool)
    call = {"type": "tool_call", "id": "call_1", "name": tool.name, "args": {"text": ""}}

    message = _invoke(tool, call)

    assert (message.content, message.status, calls) == (
        "Tool error (invalid_input): Invalid input for probe.read: text (string_too_short). Mention this restriction in the answer.",
        "error", [],
    )


class _Refusing:
    guard_id = "probe.refuse"

    def deny(self, spec, invocation, ctx):
        return "Not in this run."


class _PreparingHost(_Host):
    """A host whose preparation answers the call itself, and counts that it was asked."""

    def __init__(self) -> None:
        super().__init__()
        self.prepared: list[str] = []

    async def prepare(self, spec, tool_call_id, args):
        self.prepared.append(tool_call_id)
        return "The host's own answer."


def test_a_guard_refuses_a_call_before_the_host_prepares_it():
    """A rule's refusal comes first: the host's preparation neither answers nor runs for a call a guard refuses."""
    host = _PreparingHost()
    host.registry = PluginRegistry()
    host.registry.register_plugin(PluginManifest(
        plugin_id="probe", version="1.0.0", contract_version=PLUGIN_CONTRACT_VERSION, namespaces=("probe",), requires=(),
        operations=(dataclasses.replace(spec("probe.read", _answer("unused")), model_tool=TOOL),), guards=(_Refusing(),),
    ))
    host.registry.freeze()
    (tool,) = build_model_tools(host.registry, {"probe.read"}, lambda segment: host)
    call = {"type": "tool_call", "id": "call_1", "name": tool.name, "args": {"text": "x"}}

    message = _invoke(tool, call)

    assert (message.content, message.status, host.prepared) == (
        "Tool blocked: Not in this run. Mention this restriction in the answer.", "error", [],
    )


def test_a_text_above_the_tools_limit_is_cut_visibly_with_the_way_to_the_rest():
    tool, host = _tool(_answer("0123456789"), model_tool=dataclasses.replace(TOOL, max_model_chars=4))

    message = _call(tool)

    assert message.content == "0123\n[truncated: 6 characters omitted; full text: read_canvas(artifact_id=art_1)]"
    assert host.archived == [("Tool output probe_tool", "0123456789")]


def test_a_refused_call_answers_with_the_refusal_and_runs_nothing():
    """A refusal the host still makes ends as the failure it is, like one of the guards of the call path."""
    calls = []

    async def handler(payload, call):
        calls.append(call)
        return completed(ProbeOut(text=payload.text))

    tool, _host = _tool(handler, host=_Host(refusal="Tool blocked: not in this tier. Mention this restriction in the answer."))
    call = {"type": "tool_call", "id": "call_1", "name": tool.name, "args": {"text": "x"}}

    message = _invoke(tool, call)

    assert (message.content, message.status, message.artifact, calls) == (
        "Tool blocked: not in this tier. Mention this restriction in the answer.", "error", None, [],
    )


def test_a_call_the_host_prepares_runs_with_its_input_and_a_prepared_refusal_runs_nothing():
    """The host still makes checks of the kernel before a call: the input it builds reaches
    the handler in place of the tool's own, and its refusal answers as a failed call without
    running anything, so the count, the event and the span read it as one."""
    seen: list[str] = []

    async def handler(payload, call):
        seen.append(payload.text)
        return OperationResult(status=InvocationStatus.COMPLETED, output=ProbeOut(text=payload.text), model_text="Done.")

    prepared_tool, _host = _tool(handler, host=_Host(prepared={"text": "prepared"}))
    refused_tool, _other = _tool(handler, host=_Host(prepared="Not today."))

    def _run(tool):
        call = {"type": "tool_call", "id": "call_1", "name": tool.name, "args": {"text": "asked"}}
        return _invoke(tool, call)

    answered = _run(prepared_tool)
    refused = _run(refused_tool)

    assert (answered.content, seen) == ("Done.", ["prepared"])
    assert (refused.content, refused.status, seen) == ("Not today.", "error", ["prepared"])


def test_a_failure_reaches_the_model_as_an_error_with_its_text():
    async def handler(payload, call):
        raise OperationError.domain("probe.not_found", "No such probe.")

    tool, _host = _tool(handler)

    message = _call(tool)

    assert (message.status, message.content) == (
        "error", "Tool error (probe.not_found): No such probe. Mention this restriction in the answer.",
    )
    assert message.artifact is None


def test_a_failure_keeps_the_artifact_its_call_carries():
    """A call whose arguments quote a document keeps that dependency when it fails, before or in the operation."""

    def _call(tool, text: str = "x", call_id: str = "call_1"):
        call = {"type": "tool_call", "id": call_id, "name": tool.name, "args": {"text": text}}
        return _invoke(tool, call)

    async def handler(payload, call):
        raise OperationError.domain("probe.not_found", "No such probe.")

    carried = {"material_dependencies": {"editor_documents": [{"document_id": "ed_1", "comment_ids": []}]}}
    tool, _host = _tool(handler, host=_Host(failure_artifact=carried))
    failed = _call(tool)

    async def refuse_unread(spec, tool_call_id, args):
        from inqtrix.harness.contracts.errors import ToolCallFailed

        raise ToolCallFailed("Tool error (probe.read_required): read first.")

    refused_host = _Host(failure_artifact=carried)
    refused_host.prepare = refuse_unread
    refused_tool, _ = _tool(_answer("never"), host=refused_host)
    refused = _call(refused_tool, call_id="call_2")

    async def unreadable(spec, result, args):
        from inqtrix.harness.contracts.errors import ToolCallFailed

        raise ToolCallFailed("Selection not readable: it changed.")

    unprojected_host = _Host(failure_artifact=carried)
    unprojected_host.project = unreadable
    unprojected_tool, _ = _tool(_answer("ran"), host=unprojected_host)
    unprojected = _call(unprojected_tool, call_id="call_4")

    assert (failed.status, failed.artifact) == ("error", carried)
    assert (refused.status, refused.content, refused.artifact) == (
        "error", "Tool error (probe.read_required): read first.", carried,
    )
    # A text the host cannot build after the operation ran fails the call the same way.
    assert (unprojected.status, unprojected.content, unprojected.artifact) == (
        "error", "Selection not readable: it changed.", carried,
    )
    succeeded, _ = _tool(_answer("ok"), host=_Host(failure_artifact=carried))
    assert _call(succeeded, call_id="call_3").artifact is None


def test_a_revoked_authority_passes_through_and_ends_the_run():
    async def handler(payload, call):
        raise AuthorizationRevoked("The owner lost access.")

    tool, _host = _tool(handler)

    with pytest.raises(AuthorizationRevoked):
        _call(tool)


def _deferring(runs: list[str], *, completes_on_resume: bool):
    async def handler(payload, call):
        runs.append(payload.text)
        if len(runs) == 1 or not completes_on_resume:
            return OperationResult(
                status=InvocationStatus.DEFERRED, output=None, model_text="", interrupt_payload={"kind": "children"}
            )
        return OperationResult(status=InvocationStatus.COMPLETED, output=ProbeOut(text=payload.text), model_text="Done.")

    return handler


def _park_and_resume(tool):
    """Run one tool call in a graph until it parks, then resume it; the tool node awaits the call."""
    graph = StateGraph(MessagesState)
    graph.add_node("tools", ToolNode([tool]))
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    app = graph.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "thread_1"}}
    start = {"messages": [AIMessage(content="", tool_calls=[{"id": "call_1", "name": tool.name, "args": {"text": "x"}}])]}
    resume = Command(resume={"decision": "approve"})
    return run_on_configured_loop(app.ainvoke(start, config)), run_on_configured_loop(app.ainvoke(resume, config))


def test_a_deferred_call_interrupts_the_graph_and_runs_again_on_resume():
    """The interrupt is raised in the graph's task, and on resume the call runs again and completes."""
    runs: list[str] = []
    tool, _host = _tool(_deferring(runs, completes_on_resume=True))

    parked, resumed = _park_and_resume(tool)

    assert [item.value for item in parked["__interrupt__"]] == [{"kind": "children"}]
    assert (resumed["messages"][-1].content, runs) == ("Done.", ["x", "x"])


def test_a_call_that_waits_again_after_the_resume_ends_as_an_error():
    """Past the interrupt the run was resumed; a call that waits once more would read as
    an empty success. It ends as an error the model reads, and nothing runs a third time."""
    runs: list[str] = []
    tool, _host = _tool(_deferring(runs, completes_on_resume=False))

    _parked, resumed = _park_and_resume(tool)

    message = resumed["messages"][-1]
    assert (message.status, message.content, runs) == (
        "error",
        "Tool error (invalid_result): probe.read is still waiting after the resume; the call did not complete. "
        "Mention this restriction in the answer.",
        ["x", "x"],
    )


def _rounds(runs: list[str], waits: list[str]):
    """A call that asks one round per run, in the order of *waits*, and completes once all are asked."""

    async def handler(payload, call):
        runs.append(payload.text)
        if len(runs) <= len(waits):
            return OperationResult(
                status=InvocationStatus.DEFERRED,
                output=None,
                model_text="",
                interrupt_payload={"kind": "clarification", "id": waits[len(runs) - 1]},
            )
        return OperationResult(status=InvocationStatus.COMPLETED, output=ProbeOut(text=payload.text), model_text="Done.")

    return handler


def _park_and_answer(tool, answered: list[str]):
    """Run one tool call until it parks, then resume it once per id in *answered*; every stop it made."""
    graph = StateGraph(MessagesState)
    graph.add_node("tools", ToolNode([tool]))
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    app = graph.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "thread_1"}}
    start = {"messages": [AIMessage(content="", tool_calls=[{"id": "call_1", "name": tool.name, "args": {"text": "x"}}])]}
    stops = [run_on_configured_loop(app.ainvoke(start, config))]
    for clarification_id in answered:
        resume = Command(resume={"kind": "clarification", "id": clarification_id, "status": "answered"})
        stops.append(run_on_configured_loop(app.ainvoke(resume, config)))
    return stops


def test_a_call_that_waits_for_a_new_round_after_the_resume_parks_again_and_completes_after_its_answer():
    """A resume value names the round it answers. A call that asks a second round after the first
    was answered parks again for it, instead of reading the first round's answer as the second's."""
    runs: list[str] = []
    tool, _host = _tool(_rounds(runs, ["clr_a", "clr_b"]))

    first, second, done = _park_and_answer(tool, ["clr_a", "clr_b"])

    assert [item.value for item in first["__interrupt__"]] == [{"kind": "clarification", "id": "clr_a"}]
    assert [item.value for item in second["__interrupt__"]] == [{"kind": "clarification", "id": "clr_b"}]
    assert (done["messages"][-1].status, done["messages"][-1].content, runs) == ("success", "Done.", ["x", "x", "x"])


def test_a_call_that_waits_for_the_round_its_resume_answered_ends_as_an_error():
    """The resume answered this very round and the call waits for it once more: it ends as an error."""
    runs: list[str] = []
    tool, _host = _tool(_rounds(runs, ["clr_a", "clr_a"]))

    _first, resumed = _park_and_answer(tool, ["clr_a"])

    message = resumed["messages"][-1]
    assert (message.status, message.content.split(":")[0], runs) == ("error", "Tool error (invalid_result)", ["x", "x"])


class _Where(BaseModel):
    anchor: str


class _PlacedArgs(BaseModel):
    text: str
    where: _Where


class _NamingHost(_Host):
    def __init__(self) -> None:
        super().__init__()
        self.named: list[Any] = []

    def invocation_for(self, spec, tool_call_id, args):
        call = super().invocation_for(spec, tool_call_id, args)
        self.named.append(call)
        return call


def test_a_call_whose_arguments_hold_a_model_runs_and_is_named_by_their_json_form():
    """The tool gets its arguments checked, the nested model as an instance; the digest
    of the call reads them in their JSON form, as the same call with plain values."""
    placed = dataclasses.replace(TOOL, args_model=_PlacedArgs, to_input=lambda args: ProbeIn(text=args.text))
    tool, host = _tool(_answer("Probe read."), model_tool=placed, host=_NamingHost())

    message = _invoke(
        tool, {"type": "tool_call", "id": "call_1", "name": tool.name, "args": {"text": "x", "where": {"anchor": "a"}}}
    )

    plain = invocation_for(host.registry, "probe.read", {"text": "x", "where": {"anchor": "a"}}, run_id="run_1")
    assert (message.content, message.status) == ("Probe read.", "success")
    assert [call.args_sha256 for call in host.named] == [plain.args_sha256]


def test_a_description_names_another_operations_tool_as_the_catalog_declares_it():
    """A description names the tool of another operation by its id. The model reads the name the
    catalog gives that tool; a name the catalog does not give fails the binding, never the model."""
    reader = dataclasses.replace(
        spec("probe.read", answering()),
        model_tool=ModelToolSpec(name="probe_tool", description="Read a probe; for more, call {tool:probe.more}."),
    )
    more = dataclasses.replace(
        spec("probe.more", answering()), model_tool=ModelToolSpec(name="probe_more_renamed", description="More.")
    )
    host = _Host()
    host.registry = catalog(reader, more)

    tools = {tool.name: tool for tool in build_model_tools(host.registry, {"probe.read", "probe.more"}, lambda segment: host)}

    assert tools["probe_tool"].description == "Read a probe; for more, call probe_more_renamed."
    with pytest.raises(ValueError, match=r"\['probe\.more'\]"):
        build_model_tools(catalog(reader), {"probe.read"}, lambda segment: host)


def test_a_call_is_answered_by_the_host_of_the_segment_it_runs_in():
    """The tools are bound once per process: each call builds its host from the context its graph runs with."""
    host = _Host()
    host.registry = catalog(dataclasses.replace(spec("probe.read", _answer("ok")), model_tool=TOOL))
    built_for: list[Any] = []

    def host_for(segment: Any) -> _Host:
        built_for.append(segment)
        return host

    (tool,) = build_model_tools(host.registry, {"probe.read"}, host_for)
    graph = StateGraph(MessagesState, context_schema=dict)
    graph.add_node("tools", ToolNode([tool]))
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    call = {"id": "call_1", "name": tool.name, "args": {"text": "x"}, "type": "tool_call"}
    segment = {"segment": "S1"}

    run_on_configured_loop(graph.compile().ainvoke({"messages": [AIMessage(content="", tool_calls=[call])]}, context=segment))

    assert built_for == [segment]
    # What the model sees of the tool is its arguments only: the runtime stays out of the schema.
    assert set(tool.tool_call_schema.model_json_schema()["properties"]) == {"text"}


class _StrictIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str


def test_a_tool_whose_input_forbids_extra_arguments_still_meets_its_segment():
    """The graph hands the runtime as an argument: a strict input model must not refuse the call for it."""
    host = _Host()
    host.registry = catalog(dataclasses.replace(spec("probe.read", _answer("ok")), input_model=_StrictIn, model_tool=TOOL))
    built_for: list[Any] = []

    def host_for(segment: Any) -> _Host:
        built_for.append(segment)
        return host

    (tool,) = build_model_tools(host.registry, {"probe.read"}, host_for)
    graph = StateGraph(MessagesState, context_schema=dict)
    graph.add_node("tools", ToolNode([tool]))
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    call = {"id": "call_1", "name": tool.name, "args": {"text": "x"}, "type": "tool_call"}

    out = run_on_configured_loop(
        graph.compile().ainvoke({"messages": [AIMessage(content="", tool_calls=[call])]}, context={"segment": "S1"})
    )

    assert built_for == [{"segment": "S1"}]
    assert out["messages"][-1].content == "ok"


def test_a_finished_row_keeps_its_calls_last_position_and_the_facts_and_warnings_of_its_result():
    """The finished row folds where the call's last frame stood; its facts and warnings are its result's alone.

    The handler reports facts and a warning of its own while it runs: they stay in its frames and never
    reach the row.
    """
    from inqtrix.harness.contracts.events import TOOL_FINISHED_EVENT
    from inqtrix.harness.contracts.progress import FactKey, FinalProgress, ProgressUnit, ToolFinishedPayload
    from inqtrix.harness.runtime.stream import observe_update
    from tests._segments import stream_context
    from tests.harness.progress_probe import probe_publisher

    publisher, _clock, sent = probe_publisher()

    async def handler(payload, call):
        call.progress.update(stage="read", done=3, total=4, unit=ProgressUnit.WINDOW, facts={FactKey.SOURCES: 9})
        call.progress.warn("window_skipped")
        return OperationResult(
            status=InvocationStatus.COMPLETED, output=ProbeOut(text=payload.text), model_text="Probe read.",
            facts={FactKey.RESULTS: 2}, warnings=(OperationWarning("probe.partial", "Only a part."),),
        )

    host = _Host()
    host.segment = dataclasses.replace(host.segment, progress=publisher)
    tool, _host = _tool(handler, host=host)
    message = _call(tool, call_id="call_7")
    run_on_configured_loop(publisher.pump())
    events: list[tuple[str, dict[str, Any]]] = []

    async def aemit(event_type: str, payload: dict[str, Any]) -> None:
        events.append((event_type, payload))

    run_on_configured_loop(observe_update(
        stream_context(aemit, progress=publisher), {"tools": {"messages": [message]}}, lambda: {}, {},
        result_calls=frozenset(),
    ))

    [(event_type, payload)] = events
    finished = ToolFinishedPayload.model_validate(payload)
    last = sent.frames[-1]
    assert (event_type, last.final, dict(last.facts), last.warnings) == (
        TOOL_FINISHED_EVENT, True, {FactKey.SOURCES: 9}, ("window_skipped",),
    )
    assert finished.final_progress == FinalProgress(stage=last.stage, done=last.done, total=last.total, unit=last.unit)
    assert (dict(finished.result_facts), finished.warnings) == ({FactKey.RESULTS: 2}, ("probe.partial",))
    assert (finished.invocation_id, finished.operation_id, finished.tool, finished.outcome) == (
        "call_7", "probe.read", "probe_tool", "ok",
    )


class _FailureTextHost(_Host):
    """A host whose text of a call that completed reads as a failure under the one contract of the tool texts."""

    async def project(self, spec, result, args):
        return "Tool error (probe.read_nothing): the probe read nothing.", {}


def test_a_calls_message_records_how_it_ended():
    """Done, done without results, failed with the code of its failure, refused with a policy's code, and
    completed with a text that fails under the contract: failed with the code its text names."""
    from inqtrix.harness.contracts.markers import recorded_call_end
    from inqtrix.harness.contracts.progress import FactKey

    async def not_found(payload, call):
        raise OperationError.domain("probe.not_found", "No such probe.")

    done, _ = _tool(_answer("Probe read.", facts={FactKey.RESULTS: 2, FactKey.SOURCES: 1}))
    empty, _ = _tool(_answer("Nothing found.", facts={FactKey.RESULTS: 0}))
    failed, _ = _tool(not_found)
    refused, _ = _tool(_answer("never"), host=_Host(refusal="Tool blocked: not in this tier."))
    read_nothing, _ = _tool(_answer("unused", facts={FactKey.RESULTS: 0}), host=_FailureTextHost())

    ended = [recorded_call_end(_call(tool)) for tool in (done, empty, failed, refused, read_nothing)]

    assert [(end["operation_id"], end["outcome"], end["facts"]) for end in ended] == [
        ("probe.read", "ok", {"results": 2, "sources": 1}),
        ("probe.read", "empty", {"results": 0}),
        ("probe.read", "resource_unavailable", {}),
        ("probe.read", "policy_denied", {}),
        ("probe.read", "resource_unavailable", {"results": 0}),
    ]
