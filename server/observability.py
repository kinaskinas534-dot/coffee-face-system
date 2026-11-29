"""OpenTelemetry tracing helpers for the Coffee Face request workflow."""

import os
import re
import secrets

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import (
    NonRecordingSpan,
    SpanContext,
    TraceFlags,
    TraceState,
    set_span_in_context,
)


_WORKFLOW_ID_PATTERN = re.compile(r"^[0-9a-fA-F]{32}$")

_provider = TracerProvider(
    resource=Resource.create({"service.name": "coffee-face-server"})
)
_provider.add_span_processor(
    BatchSpanProcessor(
        OTLPSpanExporter(
            endpoint=os.getenv(
                "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
                "http://localhost:4318/v1/traces",
            )
        )
    )
)
trace.set_tracer_provider(_provider)
tracer = trace.get_tracer("coffee-face")


def start_workflow_span(workflow_id, name, attributes=None, start_time=None):
    """Start a span using a UUID workflow ID as its trace ID.

    The client keeps this ID across identify and place_order messages. This lets
    Tempo show both RabbitMQ deliveries in one trace even though they are
    separate requests and the client does not export its own spans.
    """
    if not isinstance(workflow_id, str) or not _WORKFLOW_ID_PATTERN.fullmatch(workflow_id):
        raise ValueError("workflow_id must be a 32-character hexadecimal UUID")

    parent = SpanContext(
        trace_id=int(workflow_id, 16),
        span_id=secrets.randbits(64) or 1,
        is_remote=True,
        trace_flags=TraceFlags(TraceFlags.SAMPLED),
        trace_state=TraceState(),
    )
    parent_context = set_span_in_context(NonRecordingSpan(parent), Context())
    return tracer.start_as_current_span(
        name,
        context=parent_context,
        attributes=attributes or {},
        start_time=start_time,
    )
