"""Read-only tree of the steps in a single projected snapshot."""

from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static, Tree

from ...services.projection import GraphProjection
from ..palette import palette
from ..view_model import STEP_MARKERS, current_key, format_elapsed
from ..widgets import status_tone


class StepInspector(ModalScreen):
    BINDINGS = [Binding("escape,i", "dismiss", "Back")]

    def __init__(self, projection: GraphProjection) -> None:
        super().__init__()
        self._steps = projection.graph.by_key
        self._step_states = projection.by_key
        self._current = current_key(projection)

    def compose(self) -> ComposeResult:
        with Vertical(id="inspector"):
            yield Static("STEP INSPECTOR  /  snapshot at open", classes="eyebrow")
            yield Tree("Steps", id="steps")
            with VerticalScroll(id="step-info"):
                yield Static(id="step-details")
            yield Static("↑ ↓  Navigate     Space  Expand / collapse     Esc  Back", classes="muted")

    def on_mount(self) -> None:
        tree = self.query_one(Tree)
        tree.show_root = False
        parents = {node.parent_key for node in self._steps.values()}
        branches = {}
        for key, node in self._steps.items():
            state = self._step_states[key]
            label = Text.assemble(
                (STEP_MARKERS.get(state.status, "·") + " ", status_tone(state.status)),
                (node.label, f"bold {palette.cold}" if key == self._current else palette.paper),
                ("  " + state.status, palette.fog),
            )
            parent = branches.get(node.parent_key, tree.root)
            branches[key] = parent.add(
                label, key, allow_expand=key in parents, expand=self._current[:len(key)] == key
            )
        tree.root.expand()
        tree.focus()
        initial = self._current if self._current in branches else next(iter(branches), None)
        if initial is not None:
            self._show_details(initial)
            self.call_after_refresh(tree.move_cursor, branches[initial])

    def _show_details(self, key) -> None:
        if key is None or key not in self._steps:
            return
        node, state = self._steps[key], self._step_states[key]
        duration = format_elapsed(state.duration_seconds) if state.duration_seconds is not None else "—"
        status = state.status + (" (handled)" if state.handled else "")
        parts = Text.assemble(
            (node.display_scope_path + "\n", f"bold {palette.paper}"),
            (status, status_tone(state.status)),
            (f"   {node.type}   Attempts {state.attempts}   Duration {duration}", palette.fog),
        )
        if node.is_call:
            parts.append("\nTarget: " + (node.target if node.target_resolved else "not yet resolved"))
        self.query_one("#step-details", Static).update(parts)
        self.query_one("#step-info", VerticalScroll).scroll_home(animate=False)

    def on_tree_node_highlighted(self, event: Tree.NodeHighlighted) -> None:
        self._show_details(event.node.data)
