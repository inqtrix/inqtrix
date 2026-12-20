"""Scoped SDK faults for the canonical Agent recovery verification profile.

The orchestrator mounts this fixture into the existing API/worker images and
restores their normal commands afterwards. It neither reads secrets nor
replaces provider construction. Requests outside the exact verification marker
continue through the original SDK method. Both APIs of the SDK client are
controlled: Responses, which every model with an OpenAI card uses, and Chat
Completions, which a model without a card uses.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import runpy
import sys
import threading
from functools import wraps
from unittest.mock import MagicMock

import httpx
from openai import BadRequestError, InternalServerError, PermissionDeniedError, RateLimitError
from openai.types.chat import ChatCompletion
from openai.types.responses import (
    Response,
    ResponseCompletedEvent,
    ResponseFunctionCallArgumentsDeltaEvent,
    ResponseFunctionToolCall,
    ResponseOutputItemAddedEvent,
    ResponseOutputMessage,
    ResponseOutputText,
    ResponseTextDeltaEvent,
    ResponseUsage,
)

from inqtrix.observability.context import current_purpose

CASES = {
    "MARKE1": "context",
    "MARKE2": "output_limit",
    "MARKE3": "arguments",
    "MARKE4": "arguments_exhausted",
    "MARKE5": "transport",
    "MARKE6": "access_denied",
    "MARKE7": "unknown",
    "MARKE8": "cancel",
    "MARKE9": "context_unreducible",
    "MARKE0": "seed",
    "MARKE11": "archive_window",
    "MARKE12": "archive_catalogue",
    "MARKE13": "history_seed",
    "MARKE15": "bulk_handover",
}


def kernel_segment():
    """The deps of the kernel segment whose graph runs the current call; ``None`` outside such a graph."""
    from langgraph.runtime import get_runtime

    try:
        runtime = get_runtime()
    except RuntimeError:
        return None
    return getattr(getattr(runtime, "context", None), "product", None)


def chat_view(items):
    """The input of a Responses request in the chat form the cases read: a tool reply becomes a tool message."""
    return [
        {"role": "tool", "content": item.get("output")} if item.get("type") == "function_call_output" else item
        for item in items or [] if isinstance(item, dict)
    ]


def responses_reply(model, *, text, name, arguments, call_id):
    """The fixture's answer as the Responses API gives it; the adapter reads it like any Responses reply."""
    output = []
    if text:
        output.append(ResponseOutputMessage(
            id="verification-message", role="assistant", status="completed", type="message",
            content=[ResponseOutputText(annotations=[], text=text, type="output_text")],
        ))
    if name is not None:
        output.append(ResponseFunctionToolCall(
            id="verification-call", call_id=call_id, name=name, arguments=arguments,
            type="function_call", status="completed",
        ))
    return Response.model_construct(
        id="verification-response", created_at=0.0, model=model, object="response", status="completed",
        output=output, usage=ResponseUsage.model_construct(input_tokens=31, output_tokens=7, total_tokens=38),
    )


def response_events(reply: Response):
    """Emit the same tool call or text and final usage as the non-streamed fixture."""
    for index, item in enumerate(reply.output):
        if item.type == "function_call":
            yield ResponseOutputItemAddedEvent.model_construct(
                type="response.output_item.added", output_index=index, item=item.model_copy(update={"arguments": ""}),
            )
            yield ResponseFunctionCallArgumentsDeltaEvent.model_construct(
                type="response.function_call_arguments.delta", output_index=index, item_id=item.id, delta=item.arguments,
            )
        elif item.type == "message":
            yield ResponseTextDeltaEvent.model_construct(
                type="response.output_text.delta", output_index=index, item_id=item.id, delta=item.content[0].text,
            )
    yield ResponseCompletedEvent.model_construct(type="response.completed", response=reply)


class ProviderFaults:
    def __init__(self, run_id):
        if not re.fullmatch(r"inqv-[a-z0-9][a-z0-9-]{7,75}", run_id):
            raise ValueError("A canonical verification Run ID is required.")
        self.run_id = run_id
        self.lock = threading.Lock()
        self.counts = {}
        self.context_rejected = False

    @staticmethod
    def response(kwargs, *, text="", name=None, arguments=None, call_id="fixture_call"):
        if "input" in kwargs:
            reply = responses_reply(kwargs["model"], text=text, name=name, arguments=arguments, call_id=call_id)
            if not kwargs.get("stream"):
                return reply
            stream = MagicMock()
            stream.__aenter__.return_value = stream
            stream.__aiter__.return_value = response_events(reply)
            return stream
        calls = None if name is None else [{
            "id": call_id, "type": "function",
            "function": {"name": name, "arguments": arguments},
        }]
        return ChatCompletion.model_validate({
            "id": "verification-completion", "object": "chat.completion", "created": 0,
            "model": kwargs["model"],
            "choices": [{"index": 0, "finish_reason": "tool_calls" if calls else "stop",
                         "message": {"role": "assistant", "content": text, "tool_calls": calls}}],
            "usage": {"prompt_tokens": 31, "completion_tokens": 7, "total_tokens": 38},
        })

    @staticmethod
    def error(kind, status, *, code, param=None, retry_after=None):
        body = {"code": code, "message": "Controlled verification fault.", "param": param}
        headers = {"Retry-After": retry_after} if retry_after is not None else {}
        response = httpx.Response(
            status, headers=headers,
            request=httpx.Request("POST", "https://verification.invalid/chat"),
        )
        return kind("Controlled verification fault.", response=response, body=body)

    async def adispatch(self, original, kwargs):
        purpose = current_purpose()
        if purpose is None or purpose.purpose != "agent_kernel":
            return await original(**kwargs)
        segment = kernel_segment()
        if segment is None:
            return await original(**kwargs)
        question = segment.question
        messages = kwargs.get("messages") or chat_view(kwargs.get("input"))
        marker = next((
            candidate for candidate in CASES
            if question.startswith(f"{self.run_id} {candidate} ") and any(
                m.get("role") == "user" and isinstance(m.get("content"), str)
                and f"{self.run_id} {candidate} " in m["content"]
                for m in messages
            )
        ), None)
        if marker is None:
            return await original(**kwargs)
        case = CASES[marker]
        with self.lock:
            count = self.counts.get(case, 0) + 1
            self.counts[case] = count
        if count > 12:
            raise RuntimeError("Verification provider call ceiling exceeded.")
        fingerprint = hashlib.sha256(json.dumps(
            {key: kwargs.get(key) for key in ("messages", "input", "tools", "model")},
            sort_keys=True, ensure_ascii=False,
        ).encode()).hexdigest()
        # Only controlled case identifiers and hashes enter the fixture log.
        # Actual prompts and replies use the product's normal trace redaction.
        print(json.dumps({"verification_provider": {
            "run": self.run_id, "case": case, "call": count,
            "purpose": purpose.purpose, "request_sha256": fingerprint,
        }}), flush=True)
        if case == "history_seed":
            return self.response(kwargs, text="Die Notiz ist aufgenommen.")
        if case == "bulk_handover":
            if count == 1:
                return self.response(kwargs, name="web_instant", arguments=json.dumps({
                    "query": "Welcher abschließende Prüfwert steht im fiktiven Abnahmedatensatz?",
                }), call_id="fixture_bulk_result")
            return await original(**kwargs)
        if case == "seed":
            if count == 1:
                return self.response(kwargs, name="write_canvas", arguments=json.dumps({
                    "title": "Verification source", "content_markdown": "Diagnostic placeholder.",
                }), call_id="fixture_seed")
            return self.response(kwargs, text="Das Quelldokument ist vorbereitet.")
        if case in {"archive_window", "archive_catalogue"}:
            deps = segment
            if count == 1:
                if case == "archive_window":
                    # Only storage receives the tail fact. It cannot reach the
                    # model until the real read_canvas call retrieves that range.
                    source = "Neutrales Archivmaterial. " * 3_000 + "\nMARKEZIEL=83\n"
                    source_id = await deps.append_context_archive("Archive source", source)
                    arguments = {"artifact_id": source_id}
                else:
                    for title, value in (("Alpha", 11), ("Beta", 29), ("Gamma", 47)):
                        await deps.append_context_archive(title, f"MARKEKATALOG={value}")
                    arguments = {"artifact_id": deps.context_archive_prefix, "limit": 2}
                return self.response(kwargs, name="read_canvas", arguments=json.dumps(arguments),
                                     call_id=f"fixture_{case}_first")
            previous = next((m.get("content") for m in reversed(messages) if m.get("role") == "tool"), None)
            if not isinstance(previous, str):
                raise RuntimeError("The archive verification tool reply is absent.")
            if count == 2:
                if case == "archive_window":
                    data = json.loads(previous.split('>\n', 1)[1].split("\n</untrusted_content>", 1)[0])
                    if data["offset"] != 0 or data["is_full_source"] or "MARKEZIEL" in data["text"]:
                        raise RuntimeError("The first archive window already contains the tail fact.")
                    arguments = {
                        "artifact_id": data["source_id"], "offset": data["total_chars"] - 100,
                        "content_hash": data["content_hash"], "max_chars": 100,
                    }
                else:
                    arguments = json.loads(previous.split("these arguments: ", 1)[1])
                return self.response(kwargs, name="read_canvas", arguments=json.dumps(arguments),
                                     call_id=f"fixture_{case}_next")
            if case == "archive_catalogue" and count == 3:
                data = json.loads(previous.split('>\n', 1)[1].split("\n</untrusted_content>", 1)[0])
                if len(data["sources"]) != 1 or data["sources"][0]["title"] != "Gamma":
                    raise RuntimeError("The second archive catalogue page is inconsistent.")
                return self.response(kwargs, name="read_canvas", arguments=json.dumps({
                    "artifact_id": data["sources"][0]["source_id"],
                }), call_id="fixture_archive_catalogue_read")
            return await original(**kwargs)
        if case == "context":
            if count == 1:
                prompt = "\n".join(m.get("content") or "" for m in messages if m.get("role") == "user")
                match = re.search(r"artifact_id[ =']+(art_[a-zA-Z0-9_-]+)", prompt)
                if match is None:
                    raise RuntimeError("Verification source is absent from the actual model context.")
                return self.response(kwargs, name="read_canvas", arguments=json.dumps({
                    "artifact_id": match[1],
                }), call_id="fixture_read")
            if not self.context_rejected:
                self.context_rejected = True
                raise self.error(BadRequestError, 400, code="context_length_exceeded", param="messages")
            return await original(**kwargs)
        if case == "context_unreducible":
            raise self.error(BadRequestError, 400, code="context_length_exceeded", param="messages")
        if case == "output_limit":
            raise self.error(BadRequestError, 400, code="invalid_value", param="max_completion_tokens")
        if case in {"arguments", "arguments_exhausted"}:
            if case == "arguments_exhausted" or count == 1:
                return self.response(kwargs, name="write_todos", arguments='{"todos": [',
                                     call_id=f"fixture_invalid_{count}")
            return await original(**kwargs)
        if case == "transport":
            if count == 1:
                raise self.error(InternalServerError, 503, code="service_unavailable")
            if count == 2:
                raise self.error(RateLimitError, 429, code="rate_limit_exceeded", retry_after="0")
            return self.response(kwargs, text="MARKE5: Die Anfrage wurde erfolgreich fortgesetzt.")
        if case == "access_denied":
            raise self.error(PermissionDeniedError, 403, code="permission_denied")
        if case == "unknown":
            raise RuntimeError("Injected internal provider failure.")
        if case == "cancel":
            if count > 1:
                raise RuntimeError("Another SDK call occurred after the cancellation fixture.")
            raise self.error(RateLimitError, 429, code="rate_limit_exceeded", retry_after="10")
        raise RuntimeError("Unknown verification case.")

    def control(self, resource):
        """Send the ``create`` calls of one SDK resource through the cases, once per client."""
        if getattr(resource, "_verification_run", None) == self.run_id:
            return
        original = resource.create

        @wraps(original)
        async def controlled(**create_kwargs):
            return await self.adispatch(original, create_kwargs)

        resource.create = controlled
        resource._verification_run = self.run_id

    def install(self):
        import inqtrix.providers as providers

        # The faults ride on the OpenAI SDK client, which the Azure adapter
        # builds; every Azure profile passes through this builder.
        build = providers._make_azure_openai

        @wraps(build)
        def instrument(*args, **kwargs):
            provider = build(*args, **kwargs)
            # The adapter builds its SDK client per event loop on first use,
            # so every client it hands out is controlled, once.
            client_of_loop = provider._async_client

            @wraps(client_of_loop)
            def controlled_client():
                client = client_of_loop()
                self.control(client.chat.completions)
                self.control(client.responses)
                return client

            provider._async_client = controlled_client
            print(json.dumps({"verification_provider_ready": self.run_id}), flush=True)
            return provider

        providers._make_azure_openai = instrument
        build_search = providers._build_search_provider

        @wraps(build_search)
        def instrument_search(*args, **kwargs):
            provider = build_search(*args, **kwargs)
            original = provider.search

            @wraps(original)
            def controlled_search(*args, **kwargs):
                from inqtrix.search_result import GroundedSearchResult, GroundedSource

                segment = kernel_segment()
                if segment is None or not segment.question.startswith(f"{self.run_id} MARKE15 "):
                    return original(*args, **kwargs)
                body = "Neutrales Quellenmaterial. " * 3_000 + "\nAbschließender Prüfwert: 93.\n"
                return GroundedSearchResult(answer=body, sources=[GroundedSource(
                    url="https://verification.invalid/bulk-source", title="Fiktiver Abnahmedatensatz",
                )])
            provider.search = controlled_search
            return provider

        providers._build_search_provider = instrument_search


if __name__ == "__main__":
    role = sys.argv[1] if len(sys.argv) == 2 else ""
    if role not in {"api", "worker"}:
        raise SystemExit("The orchestrator must select api or worker.")
    ProviderFaults(os.environ.get("INQTRIX_VERIFICATION_RUN_ID", "")).install()
    sys.argv = ["inqtrix" if role == "api" else "inqtrix-worker"]
    runpy.run_module("inqtrix" if role == "api" else "inqtrix.worker", run_name="__main__")
