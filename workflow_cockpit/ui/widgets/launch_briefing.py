"""Presentation builders for the Tactical Mission Control launch surface."""

from __future__ import annotations

from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.color import Color, Gradient
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.widgets import Button, Static

from ...services.definition import InputSpec, StepSpec, WorkflowDefinition
from ..palette import palette
from .header import _hex6, _single_line

COMPACT_LOGO = (
    "█▀▀ █▀█ █▀▀ █▄▀ █▀█ █ ▀█▀",
    "█▄▄ █▄█ █▄▄ █ █ █▀▀ █  █ ",
)

MAX_PREVIEW_STEPS = 10
MAX_PREVIEW_INPUTS = 5

_STEP_BADGES: dict[str, tuple[str, str]] = {
    "gate": ("◆", "gate"),
    "shell": ("·", "shell"),
    "if": ("◇", "conditional"),
    "switch": ("◇", "switch"),
    "while": ("↻", "loop"),
    "do-while": ("↻", "loop"),
    "workflow": ("⇢", "workflow"),
    "command": ("●", "agent"),
}


def render_brand_logo(bg: str | None = None) -> Text:
    """Two-row solid-block COCKPIT wordmark with horizontal truecolor gradient."""
    bg_hex = _hex6(bg or palette.deck)
    max_len = max(len(line) for line in COMPACT_LOGO)
    grad = Gradient(
        (0.0, Color.parse(palette.signal)),
        (0.55, Color.parse(palette.paper)),
        (1.0, Color.parse(palette.cold)),
    )
    out = Text(no_wrap=True)
    for row_index, line in enumerate(COMPACT_LOGO):
        if row_index:
            out.append("\n")
        for col_index, ch in enumerate(line):
            if ch == " ":
                out.append(" ", Style(bgcolor=bg_hex))
            else:
                color = grad.get_color(col_index / max(1, max_len - 1)).hex6
                out.append(ch, Style(color=color, bgcolor=bg_hex))
    return out


def workflow_counts(definition: WorkflowDefinition) -> tuple[int, int]:
    """Return ``(step_count, gate_count)`` for a resolved workflow definition."""
    steps = len(definition.steps)
    gates = sum(1 for step in definition.steps if step.gate)
    return steps, gates


def render_workflow_option(
    index: int,
    name: str,
    definition: WorkflowDefinition | None,
    failure: str | None,
) -> Text:
    """Compact Hangar sidebar card with leading/trailing blank breathing lines."""
    clean_name = _single_line(name) or "Unnamed workflow"
    if failure is not None:
        subtitle = (f"Unavailable: {_single_line(failure)}", palette.fault)
    else:
        meta = ""
        if definition is not None:
            steps, gates = workflow_counts(definition)
            step_word = "step" if steps == 1 else "steps"
            gate_word = "gate" if gates == 1 else "gates"
            meta = f"{steps} {step_word} · {gates} {gate_word} · "
        subtitle = (f"{meta}Enter to configure", palette.cold)
    return Text.assemble(
        ("\n", palette.fog),
        (f"{index + 1:02d}  ", palette.hold),
        (f"{clean_name}\n", f"bold {palette.paper}"),
        ("    ", palette.fog),
        subtitle,
        ("\n", palette.fog),
    )


def render_briefing_eyebrow(definition: WorkflowDefinition | None, fallback_id: str = "") -> Text:
    wf_id = _single_line(definition.id if definition else fallback_id)
    version = _single_line(definition.version) if definition and definition.version else ""
    parts: list = [("MISSION BRIEFING", f"bold {palette.hold}")]
    if wf_id:
        parts.extend([("   ·   ", palette.rail), (wf_id, palette.cold)])
    if version:
        parts.append((f"  v{version}", palette.fog))
    return Text.assemble(*parts)


def _step_kind_and_tone(step: StepSpec) -> tuple[str, str, str, str]:
    glyph, kind = _STEP_BADGES.get(step.type, ("●", step.type or "step"))
    if step.gate:
        detail = " / ".join(_single_line(opt) for opt in step.options[:3]) if step.options else "gate"
        return glyph, f"bold {palette.hold}", palette.hold, detail
    if step.type == "shell":
        return glyph, palette.fog, palette.fog, kind
    if step.type in ("while", "do-while", "if", "switch", "workflow"):
        return glyph, palette.cold, palette.cold, kind
    return glyph, palette.cold, palette.paper, kind


def render_projected_runway(definition: WorkflowDefinition | None) -> tuple[Text, Text]:
    """Return ``(section_heading, body)`` for the selected workflow's projected steps."""
    if definition is None:
        return Text("PROJECTED RUNWAY", style=f"bold {palette.fog}"), Text(
            "Workflow definition unavailable.", style=palette.fault
        )
    steps = definition.steps
    total, gates = workflow_counts(definition)
    step_word = "step" if total == 1 else "steps"
    gate_word = "gate" if gates == 1 else "gates"
    heading = Text.assemble(
        ("PROJECTED RUNWAY", f"bold {palette.fog}"),
        (f"  ({total} {step_word} · {gates} {gate_word})", palette.fog),
    )
    if not steps:
        return heading, Text("This workflow declares no steps.", style=palette.fog)

    visible = steps[:MAX_PREVIEW_STEPS]
    label_width = min(20, max(len(_single_line(step.label or step.id)) for step in visible))
    parts: list = []
    for idx, step in enumerate(visible, start=1):
        glyph, glyph_tone, name_tone, detail = _step_kind_and_tone(step)
        label = _single_line(step.label or step.id)
        if len(label) > label_width:
            label = label[: max(1, label_width - 1)] + "…"
        padded = label.ljust(label_width)
        is_last = idx == len(visible) and len(steps) <= MAX_PREVIEW_STEPS
        if is_last and not step.gate and step.type == "command":
            glyph_tone = palette.signal
        detail_tone = palette.hold if step.gate else (palette.rail if step.type == "shell" else palette.fog)
        if idx > 1:
            parts.append(("\n", ""))
        parts.extend([
            (f"{idx:02d}  ", palette.fog),
            (f"{glyph} ", glyph_tone),
            (f"{padded}  ", f"bold {name_tone}" if step.gate else name_tone),
            (detail, detail_tone),
        ])
    remaining = len(steps) - len(visible)
    if remaining > 0:
        parts.append((f"\n    … +{remaining} more step{'s' if remaining != 1 else ''}", palette.fog))
    return heading, Text.assemble(*parts)


def _describe_input(spec: InputSpec) -> tuple[str, str]:
    if spec.prompt:
        text = _single_line(spec.prompt)
        if len(text) > 22:
            text = text[:21] + "…"
        return text, palette.fog
    if spec.enum:
        text = " | ".join(str(v) for v in spec.enum[:4])
        if len(text) > 22:
            text = text[:21] + "…"
        return text, palette.fog
    if spec.has_default and str(spec.default) != "":
        text = f"default: {_single_line(str(spec.default))}"
        if len(text) > 22:
            text = text[:21] + "…"
        return text, palette.signal
    if spec.required:
        return "required", palette.hold
    return spec.type, palette.fog


def render_declared_inputs(definition: WorkflowDefinition | None) -> Text:
    """Summarize user-configurable inputs (excluding gate verdict bindings)."""
    if definition is None:
        return Text("Unavailable.", style=palette.fault)
    inputs = definition.presented_inputs
    if not inputs:
        return Text("No launch inputs required.", style=palette.fog)
    visible = inputs[:MAX_PREVIEW_INPUTS]
    name_width = min(13, max(len(spec.name) + (1 if spec.required else 0) for spec in visible))
    parts: list = []
    for idx, spec in enumerate(visible):
        if idx:
            parts.append(("\n", ""))
        display_name = spec.name + ("*" if spec.required else "")
        if len(display_name) > name_width:
            display_name = display_name[: max(1, name_width - 1)] + "…"
        desc, desc_tone = _describe_input(spec)
        parts.extend([
            (display_name.ljust(name_width) + "  ", f"bold {palette.paper}"),
            (desc, desc_tone),
        ])
    remaining = len(inputs) - len(visible)
    if remaining > 0:
        parts.append((f"\n… +{remaining} more input{'s' if remaining != 1 else ''}", palette.fog))
    return Text.assemble(*parts)


def render_preflight_status(branch: str, dirty: bool, adoptable_count: int) -> Text:
    """Compact preflight readiness block for the Mission Briefing."""
    clean_branch = _single_line(branch) or "unknown"
    wt_glyph = "◆" if dirty else "✓"
    wt_tone = palette.hold if dirty else palette.signal
    wt_text = "dirty · confirmation on start" if dirty else "clean · ready"
    own_glyph = "◆" if adoptable_count else "✓"
    own_tone = palette.hold if adoptable_count else palette.signal
    own_text = (
        f"{adoptable_count} adoptable run{'s' if adoptable_count != 1 else ''} ready"
        if adoptable_count
        else "single-run claim free"
    )
    own_value_tone = palette.hold if adoptable_count else palette.paper
    return Text.assemble(
        ("✓ ", palette.signal), ("Branch     ", palette.fog), (f"{clean_branch}\n", palette.paper),
        (f"{wt_glyph} ", wt_tone), ("Worktree   ", palette.fog), (f"{wt_text}\n", wt_tone),
        (f"{own_glyph} ", own_tone), ("Ownership  ", palette.fog), (own_text, own_value_tone),
    )


def render_launch_commands(mode: str) -> Text:
    """Inverted keycap command rail matching Cockpit's CommandRail aesthetic."""
    if mode == "configuring":
        items = [
            ("Tab", "Next field"),
            ("Enter", "Activate"),
            ("Esc", "Workflows"),
            ("?", "Help"),
            ("q", "Quit"),
        ]
    elif mode == "runs":
        items = [
            ("Tab", "Workflows"),
            ("↑/↓", "Choose run"),
            ("Enter", "Adopt / inspect"),
            ("d", "Delete run"),
            ("?", "Help"),
            ("q", "Quit"),
        ]
    elif mode == "workflows":
        items = [
            ("↑/↓", "Workflow"),
            ("Enter", "Configure"),
            ("Tab", "Recent runs"),
            ("d", "Delete run"),
            ("?", "Help"),
            ("q", "Quit"),
        ]
    else:
        items = [("?", "Help"), ("q", "Quit")]

    paper = _hex6(palette.paper)
    raised = _hex6(palette.raised)
    fog = _hex6(palette.fog)
    deck = _hex6(palette.deck)
    out = Text(no_wrap=True)
    for key, label in items:
        out.append(f" {key} ", Style(color=paper, bgcolor=raised, bold=True))
        out.append(f" {label}  ", Style(color=fog, bgcolor=deck))
    return out


class LaunchBriefing(Vertical):
    """Right-hand Mission Briefing surface for the selected workflow."""

    def compose(self) -> ComposeResult:
        with Vertical(id="briefing-hero"):
            yield Static(id="launch-eyebrow")
            yield Static(id="launch-logo")
            yield Static(id="briefing-name")
            yield Static(id="briefing-description")
        with Horizontal(id="briefing-columns"):
            with Vertical(id="briefing-runway-col"):
                yield Static(id="briefing-runway-title", classes="briefing-subhead")
                yield Static(id="briefing-runway")
            with Vertical(id="briefing-meta-col"):
                yield Static("DECLARED INPUTS", id="briefing-inputs-title", classes="briefing-subhead")
                yield Static(id="briefing-inputs")
                yield Static("PREFLIGHT STATUS", id="briefing-preflight-title", classes="briefing-subhead")
                yield Static(id="briefing-preflight")
        with Horizontal(id="briefing-action"):
            button = Button("CONFIGURE & LAUNCH  [enter]", id="configure-btn", variant="primary")
            button.can_focus = False
            yield button
            yield Static(id="briefing-hint")

    def on_mount(self) -> None:
        self.query_one("#launch-logo", Static).update(render_brand_logo(palette.deck))

    def update_preflight(self, branch: str, dirty: bool, adoptable_count: int, first_adoptable_id: str) -> None:
        try:
            preflight = self.query_one("#briefing-preflight", Static)
            hint = self.query_one("#briefing-hint", Static)
        except NoMatches:
            return
        preflight.update(render_preflight_status(branch, dirty, adoptable_count))
        if first_adoptable_id:
            hint.update(
                Text(
                    f"Enter to configure  ·  Tab to adopt run {first_adoptable_id}",
                    style=palette.fog,
                )
            )
        else:
            hint.update(Text("Press Enter to configure inputs in-place. Nothing runs until Start.", style=palette.fog))

    def update_workflow(
        self,
        entry,
        definition: WorkflowDefinition | None,
        *,
        branch: str,
        dirty: bool,
        adoptable_count: int,
        first_adoptable_id: str,
        error: str = "",
    ) -> None:
        self.query_one("#launch-eyebrow", Static).update(render_briefing_eyebrow(definition, entry.id))
        name = definition.name if definition else entry.name
        desc = (definition.description if definition else entry.description) or "No description provided."
        self.query_one("#briefing-name", Static).update(Text(name, style=f"bold {palette.paper}"))
        self.query_one("#briefing-description", Static).update(
            Text(error, style=palette.fault) if error else Text(desc, style=palette.fog)
        )
        runway_title, runway_body = render_projected_runway(definition)
        self.query_one("#briefing-runway-title", Static).update(runway_title)
        self.query_one("#briefing-runway", Static).update(runway_body)
        self.query_one("#briefing-inputs", Static).update(render_declared_inputs(definition))
        self.update_preflight(branch, dirty, adoptable_count, first_adoptable_id)
        self.query_one("#configure-btn", Button).disabled = definition is None
