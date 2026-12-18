"""View model helpers mapping snapshots to renderable strings (no Textual)."""

from __future__ import annotations

from dataclasses import dataclass

from rich.cells import cell_len, set_cell_size

from ..services.graph import GraphNode, resolve_declared_id
from ..services.projection import GraphProjection, NodeState
from ..services.snapshot import GateState, OutcomeKind, RunSnapshot
from ..session.resume import ResumeDecision

STATUS_GRAMMAR: dict[str, tuple[str, str]] = {
    "idle": ("[ ]", "IDLE"),
    "initializing": ("[>]", "STARTING"),
    "running": ("[>]", "RUNNING"),
    "paused": ("[!]", "PAUSED"),
    "awaiting": ("[!]", "AWAITING DECISION"),
    "aborting": ("[/]", "ABORTING"),
    "completed": ("[x]", "COMPLETE"),
    "success": ("[x]", "COMPLETE"),
    "failed": ("[X]", "FAILED"),
    "failure": ("[X]", "FAILED"),
    "aborted": ("[/]", "ABORTED"),
    "abort": ("[/]", "ABORTED"),
    "unknown": ("[ ]", "UNKNOWN"),
}


def state_grammar(status: str) -> tuple[str, str]:
    return STATUS_GRAMMAR.get(status, ("[ ]", status.upper() or "UNKNOWN"))


def format_elapsed(seconds: float) -> str:
    total = int(max(0.0, seconds))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_duration(seconds: float) -> str:
    """Inline runway duration: ``(MM:SS)``, or a lone ``-`` when it took no time."""
    if int(max(0.0, seconds)) == 0:
        return "-"
    return f"({format_elapsed(seconds)})"


STEP_MARKERS = {
    "pending": "·",
    "running": "▶",
    "paused": "◆",
    "completed": "✓",
    "skipped": "-",
    "failed": "×",
    "aborted": "/",
    "blocked": "!",
}


@dataclass(frozen=True)
class RunwayRow:
    id: str
    text: str
    status: str
    active: bool
    full_label: str = ""
    #: Scope-qualified identity, so a nested row is distinct from a root one.
    key: tuple = ()
    #: Display scope path for a nested row (``review-release > review``).
    scope_path: str = ""
    #: A handled ``continue_on_error`` call failure.
    handled: bool = False


def default_focus_mode(snapshot: RunSnapshot) -> str:
    if snapshot.terminal:
        return "outcome"
    if snapshot.gate is not None:
        return "gate"
    return "output"


@dataclass(frozen=True)
class OutputUpdate:
    """One change to apply to the engine output panel."""

    lines: tuple[str, ...]
    reset: bool = False


class OutputCursor:
    """Track what the output panel shows and when a new phase starts.

    Output is appended incrementally from the supervisor's monotonic
    ``output_emitted`` counter. When the run leaves a gate for another step the
    panel restarts, so only the new phase is shown. The decision is driven by
    the snapshot's gate and outcome, never by log text. The watermark taken
    while the gate is still decidable keeps the first lines of the resumed
    engine process, which can arrive before ``state.json`` advances.
    """

    def __init__(self, max_lines: int = 2000) -> None:
        #: Retained-line bound of the output panel; a marker plus the tail must fit.
        self._max_lines = max_lines
        self._written = 0
        self._gate_key: tuple | None = None
        self._gate_emitted = 0
        self._gate_frozen = False

    @staticmethod
    def _key(snapshot: RunSnapshot) -> tuple | None:
        gate = snapshot.gate
        if gate is None or snapshot.terminal:
            return None
        return (gate.scope_path, gate.runtime_step_id)

    def _keeps_output(self, snapshot: RunSnapshot, emitted: int) -> bool:
        """True when leaving the gate must not clear the panel (abort or silent failure)."""
        outcome = snapshot.outcome
        if snapshot.stale or snapshot.status in ("aborting", "aborted"):
            return True
        if snapshot.engine_status == "aborted":
            return True
        if outcome is None:
            return False
        if outcome.kind is OutcomeKind.ABORT or outcome.engine_status == "aborted":
            return True
        # A failure with nothing new to show keeps the evidence already on screen.
        return outcome.kind is OutcomeKind.FAILURE and emitted <= self._gate_emitted

    def advance(self, snapshot: RunSnapshot, truncation_marker: str) -> OutputUpdate | None:
        emitted = snapshot.output_emitted
        key = self._key(snapshot)
        leaving = (
            self._gate_key is not None
            and key != self._gate_key
            and not self._keeps_output(snapshot, emitted)
        )
        update: OutputUpdate | None
        if leaving:
            update = self._windowed(snapshot, emitted - self._gate_emitted, truncation_marker, reset=True)
            self._written = emitted
        else:
            update = self._windowed(snapshot, emitted - self._written, truncation_marker, reset=False)
            if update is not None:
                self._written = emitted
        self._track_gate(snapshot, key, emitted)
        return update

    def _track_gate(self, snapshot: RunSnapshot, key: tuple | None, emitted: int) -> None:
        if key is None:
            self._gate_key = None
            self._gate_frozen = False
            return
        state = snapshot.gate.state
        submitted = state in (GateState.SUBMITTED, GateState.UNVERIFIED)
        if key != self._gate_key:
            self._gate_key = key
            self._gate_emitted = emitted
            self._gate_frozen = submitted
        elif submitted:
            # Once a choice is submitted, later lines may belong to the next phase.
            self._gate_frozen = True
        elif state is GateState.READY or not self._gate_frozen:
            self._gate_emitted = emitted
            self._gate_frozen = False

    def _windowed(
        self, snapshot: RunSnapshot, delta: int, truncation_marker: str, *, reset: bool
    ) -> OutputUpdate | None:
        tail = tuple(snapshot.output_tail)
        if delta <= 0:
            return OutputUpdate((), True) if reset else None
        if delta > len(tail):
            # Leave room for the marker so the bounded panel never evicts it.
            kept = tail[-(self._max_lines - 1):] if len(tail) >= self._max_lines else tail
            return OutputUpdate((truncation_marker, *kept), True)
        return OutputUpdate(tail[-delta:], reset)


GATE_BUTTON_LIMIT = 3
"""Declared choices at or below this count render as equal-weight buttons."""


def gate_affordance(options: tuple[str, ...] | list[str]) -> str:
    """Select the gate decision affordance from the declared choice count.

    ``none`` for zero choices, ``buttons`` for one to ``GATE_BUTTON_LIMIT``,
    and ``select`` for more. The boundary is inclusive at three.
    """
    if not options:
        return "none"
    return "buttons" if len(options) <= GATE_BUTTON_LIMIT else "select"


@dataclass(frozen=True)
class GateDecision:
    """Presentation decision for the current gate, free of Textual imports."""

    mode: str
    message: str
    notice: str
    tone: str
    options: tuple[str, ...]
    selectable: bool
    hint: str
    affordance: str
    #: The scope the gate lives in, e.g. ``review-release > review`` ("" at root).
    scope_line: str = ""


def gate_decision(snapshot: RunSnapshot) -> GateDecision:
    """Resolve how the unified gate snapshot is presented.

    Transport is never consulted: the gate's presentation state decides
    whether choices are live. Declared options stay visible while submitted,
    unverified, or blocked, but only ``ready`` gates are selectable.
    """
    gate = snapshot.gate
    if gate is None:
        return GateDecision(
            "blocked",
            "The engine is paused.",
            "This pause is not a declared gate; only Abort is available.",
            "fog",
            (),
            False,
            "selection unavailable",
            "none",
        )
    selectable = gate.selectable
    affordance = gate_affordance(gate.options)
    if gate.state is GateState.READY:
        notice = "Choose an option, then confirm. Opening files is optional."
        tone = "fog"
        if affordance == "select":
            hint = "1..N/enter confirm  down open"
        else:
            hint = "1..N/enter confirm  left/right"
    elif gate.state is GateState.SUBMITTED:
        notice = gate.acknowledged or (
            "Choice submitted once. Persisted engine state stays authoritative; "
            "waiting for it to advance."
        )
        tone = "hold"
        hint = "waiting for persisted state"
    elif gate.state is GateState.UNVERIFIED:
        notice = gate.acknowledged or (
            "CHOICE SENT, STATE NOT ADVANCED\n"
            "The choice was submitted once and will not be sent again. "
            "Expand Engine Output to inspect the prompt state."
        )
        tone = "fault"
        hint = "choices disabled  /  x  abort run"
    else:
        notice = gate.reason or "This gate cannot be decided; only Abort is available."
        tone = "fault"
        hint = "only x  abort run is available"
    scope_line = f"scope {gate.display_scope_path}" if gate.nested else ""
    return GateDecision(
        mode=gate.state.value,
        message=gate.message,
        notice=notice,
        tone=tone,
        options=gate.options,
        selectable=selectable,
        hint=hint,
        affordance=affordance,
        scope_line=scope_line,
    )


def resume_decision(snapshot: RunSnapshot) -> ResumeDecision:
    """Resolve the Resume affordance for an adopted, non-read-only failed run.

    Availability and the named resume point are derived from the snapshot only;
    the write-once token comes from the coordinator through the session. A
    missing declaration degrades to the raw runtime id and no nested parent.
    """
    if not snapshot.adopted:
        return ResumeDecision(False, reason="Only an adopted run can be resumed.")
    if snapshot.read_only:
        return ResumeDecision(False, reason="View-only mode: the run cannot be resumed.")
    if snapshot.engine_status != "failed":
        return ResumeDecision(False, reason="The run is not in a failed state.")
    step_id = snapshot.current_step_id
    step_label = step_id or "—"
    nested = False
    parent_label = ""
    projection = snapshot.graph_projection
    if projection is not None and step_id:
        declared = resolve_declared_id(step_id, projection.graph.declared_ids)
        node = projection.graph.by_id.get(declared) if declared is not None else None
        if node is not None:
            step_id = declared
            step_label = node.label or node.id
            if node.parent_id:
                parent = projection.graph.by_id.get(node.parent_id)
                if parent is not None:
                    nested = True
                    parent_label = parent.label or parent.id
    return ResumeDecision(
        available=True,
        step_id=step_id,
        step_label=step_label,
        nested=nested,
        parent_label=parent_label,
    )


def _tail_truncate(value: str, limit: int) -> str:
    """Clip a label to ``limit`` columns, preserving its identifying prefix.

    Tail truncation keeps the leading identifier (e.g. ``assessment-...``) that
    distinguishes sibling steps, unlike middle truncation which drops it.
    """
    if cell_len(value) <= limit:
        return value
    if limit <= 3:
        return set_cell_size(value, limit)
    return set_cell_size(value, limit - 3) + "..."


def current_key(projection: GraphProjection) -> tuple:
    key = projection.current_node_key or ((projection.current_node_id,) if projection.current_node_id else ())
    # A flat run identifies an inline body step by bare id, even within a loop.
    if len(key) == 1 and key not in projection.graph.by_key:
        return next((state.key for state in projection.nodes if state.active and state.id == key[0]), key)
    return key


def active_call(projection: GraphProjection) -> GraphNode | None:
    """A call itself belongs to the parent scope until a child is current."""
    key = current_key(projection)
    return max(
        (call for call in projection.graph.calls if len(call.key) < len(key) and key[:len(call.key)] == call.key),
        key=lambda call: len(call.key),
        default=None,
    )


def _scope_nodes(projection: GraphProjection):
    scope = active_call(projection)
    root = scope.key if scope else ()
    depth = scope.depth + 1 if scope else 0
    # The graph is in preorder. Skip a nested call's body, not its inline siblings.
    collapsed = None
    for node in projection.graph.nodes:
        if node.key[:len(root)] != root or node.key == root:
            continue
        if collapsed and node.key[:len(collapsed)] == collapsed:
            continue
        collapsed = node.key if node.is_call else None
        yield node, max(0, node.depth - depth)


def render_runway(projection: GraphProjection | None, *, width: int = 36) -> list[RunwayRow]:
    """Render graph data into stable, terminal-sized runway rows."""
    if projection is None:
        return []
    states = projection.by_key
    current = current_key(projection)
    first_in_branch = set()
    rows: list[RunwayRow] = []
    for node, depth in _scope_nodes(projection):
        key = node.key
        state = states.get(key) or NodeState(id=node.id, key=key)
        branch_key = (node.parent_key, node.branch)
        connector = ""
        if node.branch:
            connector = "├ " if branch_key not in first_in_branch else "│ "
            first_in_branch.add(branch_key)
        prefix = "  " * min(depth, 4) + connector
        is_current = key == current
        marker = "▶" if is_current and state.status == "pending" else STEP_MARKERS.get(state.status, "·")
        meta: list[str] = []
        if node.gate:
            meta.append("gate")
        if node.is_call:
            meta.append("call" if node.target_resolved else "unresolved")
        if state.handled:
            meta.append("handled")
        if state.attempts > 1:
            meta.append(f"#{state.attempts}")
        show_duration = (
            state.duration_seconds is not None
            and not node.gate
            and (is_current or state.status == "completed")
        )
        tail = ("  " + " ".join(meta)) if meta else ""
        duration = format_duration(state.duration_seconds) if show_duration else ""
        # The elapsed value is right-aligned to the row's trailing edge, so its
        # columns are reserved out of the label budget and the row never grows
        # past `width`.
        if len(prefix) + len(tail) + 10 > width:
            prefix = ""
        max_tail = max(0, width - len(prefix) - 6)
        kept = list(meta)
        while kept and len("  " + " ".join(kept)) > max_tail:
            kept.pop()
        tail = ("  " + " ".join(kept)) if kept else ""
        fixed = len(prefix) + len(marker) + 1 + len(tail)
        duration_width = len(duration) + 1 if duration else 0
        if duration and fixed + duration_width + 8 > width:
            duration = ""
            duration_width = 0
        label_width = max(0, width - fixed - duration_width)
        label = set_cell_size(_tail_truncate(" ".join(node.label.split()), label_width), label_width)
        body = f"{prefix}{marker} {label}{tail}"
        if duration:
            body += " " + duration
        rows.append(
            RunwayRow(
                node.id if len(key) == 1 else ">".join(str(part) for part in key),
                body,
                state.status,
                state.active or is_current,
                node.label,
                key=key,
                scope_path=node.display_scope_path,
                handled=state.handled,
            )
        )
    return rows


def header_status(snapshot: RunSnapshot) -> str:
    if snapshot.awaiting_decision and snapshot.gate is not None and snapshot.gate.state is not GateState.SUBMITTED:
        return "awaiting"
    return snapshot.status


def header_fields(snapshot: RunSnapshot) -> dict[str, str]:
    _symbol, word = state_grammar(header_status(snapshot))
    return {
        "word": word,
        "branch": snapshot.branch or "unknown",
        "elapsed": format_elapsed(snapshot.elapsed_seconds),
        "workflow": snapshot.workflow_name or snapshot.workflow_id or "workflow",
        "run": snapshot.abbreviated_run_id or "—",
    }
