"""P1-T5 telemetry writer tests."""

from __future__ import annotations

import asyncio

from governor.telemetry import RequestLeg, RouteTrace, RouteTraceWriter, TelemetryWriter


async def test_telemetry_writer_batches_to_fake_sink() -> None:
    batches: list[list[RequestLeg]] = []

    async def sink(batch: list[RequestLeg]) -> None:
        batches.append(batch)

    writer = TelemetryWriter(sink, batch_size=100, flush_interval_s=0.01)
    await writer.start()
    await writer.enqueue(
        RequestLeg(
            route_id="route-1",
            profile="coder",
            model_id="ps/laguna-s-2.1",
            leg_role="primary",
            pattern="single",
            stream=False,
            ok=True,
            task_type="debug",
            complexity="hard",
            decision_source="oc/jev-1.13-free",
        )
    )
    await asyncio.sleep(0.03)
    await writer.close()

    assert len(batches) == 1
    assert batches[0][0].route_id == "route-1"


async def test_route_trace_writer_batches_durable_trace() -> None:
    traces: list[list[RouteTrace]] = []

    async def sink(batch: list[RouteTrace]) -> None:
        traces.append(batch)

    writer = RouteTraceWriter(sink, batch_size=100, flush_interval_s=0.01)
    await writer.start()
    await writer.enqueue(
        RouteTrace(
            route_id="00000000-0000-0000-0000-000000000001",
            profile="coder",
            status="ok",
            primary_model="free/a",
            decision={"task_type": "debug", "source": "heuristic"},
            legs=[{"model_id": "free/a", "status": "ok", "ok": True}],
        )
    )
    await asyncio.sleep(0.03)
    await writer.close()

    assert len(traces) == 1
    assert traces[0][0].route_id == "00000000-0000-0000-0000-000000000001"
