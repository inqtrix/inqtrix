"""Which places hand text to a person, and whose words each one carries.

A reader surface is a place where a run writes text a human then reads:
a narration line, an artifact row, a clarification round, the answer
itself. Nothing in the code said which
places those were. So each one was guarded when somebody happened to
notice it, the ones nobody noticed carried model text unguarded, and no
test could tell the two apart — the question "is this surface covered?"
had no address to be asked at.

This module is that address, and it is DERIVED rather than written down.
:data:`READER_TEXT_ARGUMENTS` names the call and the argument that carry
reader text; a test reads every such call out of the source, builds the
same key :func:`reader_surface_key` builds, and holds the result against
:data:`READER_TEXT_AUTHOR`. A surface nobody classified is a surface
nobody asked the question about: who wrote this text, and what keeps an
internal identifier out of it.

The key carries the EXPRESSION, not just the place, so that changing what
a surface writes re-asks the question instead of inheriting the previous
answer. That is the whole point: a classification that survives a rewrite
of the thing it classifies is a label, not a guard.
"""

from __future__ import annotations

MODEL_TEXT_GUARDED = "model_text_guarded"
"""A model wrote this text, and the writer guard sees it before a reader.

The guard is the one in :mod:`inqtrix.agents.report_quality`
(``introduced_identifiers``/``added_identifiers`` over
``writer_identifiers``, with ``user_authored_text`` as the exemption).
There is exactly one, on purpose: a second mechanism would have to be
kept in agreement with the first, and the surfaces it did not cover
would be invisible again.
"""

RUNTIME_TEXT = "runtime_text"
"""This codebase wrote the text: a literal, or an :mod:`inqtrix.i18n` key.

No model contributed a fragment, so no identifier can arrive in it. A
template whose placeholders are filled with model text is NOT this — the
expression in the key names those fills, and a new one makes the key new.
"""

USER_TEXT = "user_text"
"""The user's own words, carried through unchanged.

Not guarded, and the reason belongs at the surface: an identifier a
person typed is theirs to keep, and rewriting their document's name
would be an edit nobody asked for.
"""

NOT_READ = "not_read"
"""Machinery: the value is stored, but no reader is ever shown it.

The weakest claim here, so it is the one the enumeration checks hardest,
and it carries the most weight: it is also the blanket exemption from
the fixed-language rule, because a string nobody reads has no language
to get wrong. Claimed wrongly, it legitimizes a German sentence on an
English reader's transcript with one word in a dictionary.

So it may be claimed only by an artifact write, and only for the kinds
in :data:`MACHINERY_ARTIFACT_KINDS`. A narration line, a clarification
round and an answer exist in order to be read; there is no
version of those where the claim is true, and the enumeration refuses it
outright rather than looking for a reason it might hold.
"""

MACHINERY_ARTIFACT_KINDS = ("evidence_bundle", "context_archive")
"""The artifact kinds written for the machine and never shown as text.

The kernel's evidence ledger and its compaction archive: rows
whose ``content_markdown`` is empty and whose payload is read back by
the run itself, never rendered as a document.

Named here rather than reused from elsewhere, because the obvious
existing tuple is the wrong one.
``NAMED_ARTIFACT_KINDS`` is about canvas documents that carry derived
FILE NAMES (``artifact_names``); ``answer`` and ``critic_report`` are
read by a person without being in it, so a surface writing one of those
could have claimed ``NOT_READ`` and passed. Held against
:data:`~inqtrix.harness.contracts.ports.ARTIFACT_KINDS` so a renamed or
retired kind fails here instead of quietly widening the exemption.
"""

READER_TEXT_ARGUMENTS: dict[str, tuple[str, ...]] = {
    "upsert_artifact": ("title", "content_markdown"),
    "keep_interrupted_answer": ("title", "content_markdown"),
    "emit_narration": ("line",),
    "narrate": ("template_key", "params"),
    "stream_answer_text": ("text",),
    "build_clarification": ("questions", "default_assumption"),
    "emit_review_findings": ("findings", "unapplied"),
    "ProgressRef": ("title",),
}
"""The calls that put text in front of a reader, and which argument does it.

Every entry is a CHOKE POINT — a port a text must pass through to reach
a person — and that is the whole reason deriving from them is worth
anything: a surface can only be added by calling one of them.

- the durable artifact row (``upsert_artifact``) and the answer text a stop
  cut off (``keep_interrupted_answer``);
- the answer in the run's live answer stream
  (``AnswerStreamWriter.stream_answer_text``, the one way an answer's text
  reaches that stream: a model turn's as the model writes it, the finished
  answer of a run without model turns once its publication starts), which the
  writer passes through the run's reader guard bundle by bundle. The
  publication's bracket around an answer (``RunHandle.emit_answer``) carries
  its size and no text;
- the transcript narration (``narration.emit_narration``, the single
  emitter of ``NARRATION_EVENT``);
- a segment's narrate (``SegmentContext.narrate``, ``KernelDeps.narrate``),
  which writes a line by its template: its callers name the template and
  the parameters, so they are the surfaces, and its one call of the
  emitter is a relay;
- a clarification round (``build_clarification``) — the prompts and
  option labels a person is asked, written by a model;
- the review's findings (``review_pass.emit_review_findings``, the single
  emitter of ``REVIEW_FINDINGS_EVENT``) — the passages a review objected
  to and what is wrong with each, written by the review's model;
- the title of a reference in a progress frame (``ProgressRef``), the one
  free text a frame of ``inqtrix.operation.progress`` carries: every place
  that builds a reference with a title says whose words it carries.

An enumeration that claims completeness is worse than none — it makes
what it misses invisible. So what is in here is named one port at a time,
and what is outside is named too, below. A call from one declared entry
point into another is a RELAY, and the derivation skips it.

The SCOPE, stated so it cannot be mistaken for more: an agent run's
outcome record (``inqtrix.agent.outcome``) is NOT in here. Its ``lines``
carry the review's open points — criterion texts, gaps and findings a
model wrote — beside counts and codes, so "the argument that is reader
text" is not a property of the call there; every line passes the run's
reader guard (``KernelDeps.guard_reader_text``) in
``run_outcome.send_outcome`` before the record is sent. The activity rows
(``inqtrix.agent.activity``), whose ``label`` and ``detail`` were outside
for the same reason, are no longer sent: what they told goes through the
progress of a call or of the model turn, the phases, the transcript lines
and the review's findings, each in here or without text. A stored run
still shows its rows as the event catalog presents them.
"""

READER_TEXT_AUTHOR: dict[str, str] = {
    # -- the kernel transcript --------------------------------------- #
    # Every line names a template of the desk and its parameters
    # (``harness.contracts.narration``). One parameter is model text, a
    # child's title; the emitter passes every string parameter through the
    # run's reader guard.
    "agents.kernel.algorithm:narrate.template_key="
    "'agent_memory_detail_unavailable'": RUNTIME_TEXT,
    "agents.kernel.algorithm:narrate.template_key="
    "'agent_memory_candidates_failed'": RUNTIME_TEXT,
    # A Stufe that verifies nothing says so, naming the Stufe: its id from
    # the server's own table, never a text a model or a user wrote.
    "agents.kernel.algorithm:narrate.template_key="
    "'kernel_review_waived'": RUNTIME_TEXT,
    "agents.kernel.algorithm:narrate.params="
    "{'tier': deps.tier}": RUNTIME_TEXT,
    # A limit's line: the template of its kind and the gate's numbers
    # (``AgentLimitGate.narration``), as the card's question words them.
    "agents.kernel.algorithm:narrate.template_key=key": RUNTIME_TEXT,
    "agents.kernel.algorithm:narrate.params=numbers": RUNTIME_TEXT,
    # The review pass's line: a template of the pass and its count.
    "agents.kernel.deps:narrate.template_key=template_key": RUNTIME_TEXT,
    "agents.kernel.deps:narrate.params=params": RUNTIME_TEXT,
    "agents.kernel.projections.children:narrate.template_key="
    "'kernel_child_finished'": RUNTIME_TEXT,
    "agents.kernel.projections.children:narrate.params="
    "{'title': title, 'coverage': coverage}": MODEL_TEXT_GUARDED,
    # Three lines told through the segment's narrate.
    "harness.runtime.compaction:narrate.template_key='kernel_context_compacted'": RUNTIME_TEXT,
    "harness.runtime.compaction:narrate.params="
    "{'count': payload['messages_summarized']}": RUNTIME_TEXT,
    "harness.runtime.middleware.child_batch:narrate.template_key="
    "'kernel_batchguard_ask_first' if ask_turn else "
    "'kernel_batchguard_bundled'": RUNTIME_TEXT,
    "harness.runtime.recovery:narrate.template_key=f'kernel_recovery_{reason}'": RUNTIME_TEXT,
    # -- artifact rows ----------------------------------------------- #
    # The kernel's evidence ledger: machinery, and the reason stands at the
    # call site.
    "agents.kernel.deps:upsert_artifact.title='Kernel evidence'": NOT_READ,
    "agents.kernel.deps:upsert_artifact.content_markdown=''": RUNTIME_TEXT,
    # The answer's draft: named from the message table in the run's answer
    # language, as the publication names the answer; its body is the draft
    # after the citation check that keeps internal identifiers out, and a
    # draft that fails the check is not written.
    "agents.kernel.algorithm:upsert_artifact.title=title": RUNTIME_TEXT,
    "agents.kernel.algorithm:upsert_artifact.content_markdown=draft": (
        MODEL_TEXT_GUARDED
    ),
    # The segment's artifact port is a transport, like the answer row below:
    # the operation that hands it a title and a body has them checked first.
    # The canvas operation gets both from the kernel, which checks title and
    # body together (``canvas_write_input``).
    "runs.harness_ports:upsert_artifact.title=title": MODEL_TEXT_GUARDED,
    "runs.harness_ports:upsert_artifact.content_markdown=content_markdown": (
        MODEL_TEXT_GUARDED
    ),
    # The answer row: named from the message table in the question's
    # language (the name is built once in ``publish``), body checked by
    # the producing algorithm before this transport is handed it.
    "services.agent_answer_publisher:upsert_artifact.title=title": (
        RUNTIME_TEXT
    ),
    "services.agent_answer_publisher:upsert_artifact.content_markdown=''": (
        RUNTIME_TEXT
    ),
    "services.agent_answer_publisher:upsert_artifact.content_markdown="
    "answer": MODEL_TEXT_GUARDED,
    # The finished answer of a run without model turns (research, knowledge,
    # a direct call), sent once as the frames of one message inside its
    # publication's bracket. Its algorithm checked the body whole before this
    # transport is handed it, as for the run's result; the writer's guard
    # passes each bundle as it is (``_checked_whole``).
    "services.run_service:stream_answer_text.text=piece": MODEL_TEXT_GUARDED,
    # The answer while the model writes it: the text of the root's model
    # turns, each bundle through the run's one reader guard (``guard`` of the
    # writer, ``KernelDeps.guard_reader_text``), with the end that may still
    # become an identifier held back until the guard can see it whole.
    "harness.runtime.stream:stream_answer_text.text=text": MODEL_TEXT_GUARDED,
    # The text a stop cut off, kept as the run's interrupted answer: named
    # like the published answer, and its body is the live text, which the
    # writer guarded before a reader saw it (``AnswerStreamWriter.abort``).
    "services.agent_answer_publisher:keep_interrupted_answer.title=title": (
        RUNTIME_TEXT
    ),
    "services.agent_answer_publisher:keep_interrupted_answer.content_markdown="
    "text": MODEL_TEXT_GUARDED,
    # -- a clarification round ---------------------------------------- #
    # The prompts and option labels a person is asked when the model asks,
    # through the projection over the question shape
    # (``clarification.guarded_questions``) with the run's guard.
    "agents.kernel.projections.interaction:build_clarification.questions="
    "guarded_questions(questions, deps.guard_reader_text)": MODEL_TEXT_GUARDED,
    # The assumption the run proceeds under if nobody answers. Written by
    # the model that asked, shown under the question.
    "agents.kernel.projections.interaction:build_clarification.default_assumption="
    "deps.guard_reader_text(default_assumption)": MODEL_TEXT_GUARDED,
    # A round that asks a skill's inputs: the questions and options the
    # skill's author declared before any run, carried through unchanged.
    # A skill the run was started with the user chose; a skill the model
    # loads is the user's own (``model_may_activate``).
    "services.skill_service:build_clarification.questions=questions": USER_TEXT,
    # -- the review's findings ----------------------------------------- #
    # What a review objected to: each finding and its passage, sent before
    # the revision call, and the findings the revision left standing after
    # it. The verdict wrote the findings; the emitter passes them through
    # the run's reader guard, and a reason is a code the desk words.
    "agents.kernel.algorithm:emit_review_findings.findings="
    "review_findings(assessment, language)": MODEL_TEXT_GUARDED,
    "agents.kernel.algorithm:emit_review_findings.unapplied=unapplied": (
        MODEL_TEXT_GUARDED
    ),
    # -- the title of a progress reference ------------------------------- #
    # An analysis names the documents it opened by their titles: the names
    # the users gave their documents, carried through unchanged and cut
    # visibly to the length a frame carries. A producer of other titles, the
    # sources of a search say, brings its guard and its line here.
    "plugins.documents.sweep:ProgressRef.title=title": USER_TEXT,
}
"""Whose words every reader surface of this server carries.

Keyed by :func:`reader_surface_key`, and derived from the source rather
than maintained beside it: the test that reads these calls out of the
tree fails on a surface that is missing here, and on an entry here that
no longer matches any call.

Identical expressions in one module collapse to one entry on purpose -
the same expression gets the same answer, and two rows that must agree
are two rows that can disagree. Where an expression is a bare local name
and therefore says nothing on its own, the reason stands at the call
site, which is where a reader of the code is.
"""


def reader_surface_key(
    module: str, callee: str, argument: str, expression: str
) -> str:
    """The address of one reader surface.

    ``module`` is dotted and relative to ``inqtrix``; ``expression`` is
    the argument as :func:`ast.unparse` writes it. Built here rather than
    in the test so the map and the derivation cannot spell the same
    surface two ways.
    """
    return f"{module}:{callee}.{argument}={expression}"
