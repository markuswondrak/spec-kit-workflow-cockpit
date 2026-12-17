"""Terminal focus content, from the outcome and persisted step timings."""

from rich.text import Text

from ...services.snapshot import OutcomeKind, RunSnapshot
from ..palette import palette
from ..view_model import format_elapsed


def outcome_summary(snapshot: RunSnapshot, closing: str) -> tuple[Text, Text]:
    outcome = snapshot.outcome
    heading, tone = {
        OutcomeKind.SUCCESS: ("✓ RUN COMPLETE", palette.signal),
        OutcomeKind.ABORT: ("/ RUN ABORTED", palette.hold),
        OutcomeKind.FAILURE: ("× RUN FAILED", palette.fault),
    }[outcome.kind]
    step = outcome.step_id or snapshot.current_step_id or "—"
    engine = outcome.engine_status or snapshot.engine_status or snapshot.status
    content = Text.assemble((step, f"bold {palette.paper}"), (f"   engine {engine}\n\n", palette.fog))
    if outcome.detail_label:
        content.append(outcome.detail_label + "\n", tone)
    if outcome.detail:
        content.append(outcome.detail + "\n\n", palette.paper)
    projection = snapshot.graph_projection
    if outcome.kind is OutcomeKind.SUCCESS and projection:
        done = [state for state in projection.nodes if state.status == "completed"]
        skipped = sum(state.status == "skipped" for state in projection.nodes)
        content.append(f"{len(done)} completed   {skipped} skipped\n", palette.signal)
        nodes = projection.graph.by_key
        timed = [s for s in done if s.duration_seconds is not None and not nodes[s.key].is_call]
        if timed:
            content.append("\nLongest steps\n", palette.fog)
            for state in sorted(timed, key=lambda s: s.duration_seconds, reverse=True)[:3]:
                content.append(format_elapsed(state.duration_seconds) + "   ", palette.paper)
                content.append(nodes[state.key].display_scope_path + "\n", palette.fog)
        content.append("\n")
    content.append(closing, palette.paper)
    return Text(heading, style=f"bold {tone}"), content
