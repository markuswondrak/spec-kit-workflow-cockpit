"""The run cockpit: Runway, state-driven Focus, review, output, command rail."""

from __future__ import annotations

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Input, Static

from ...services.context_index import SKILL_GUIDANCE
from ...services.review import ReviewDocument
from ...services.snapshot import RunSnapshot
from ..editor import default_editor_launcher, editor_environment
from ..palette import palette
from ..view_model import OutputCursor, active_call, current_key, default_focus_mode, format_elapsed, gate_decision
from ..widgets import (
    TRUNCATION_MARKER,
    CommandRail,
    EngineOutput,
    ErrorStrip,
    FeatureFileList,
    FeatureFileSelect,
    GateDecisionBar,
    HeaderRail,
    MarkdownDocumentView,
    ResizeGuard,
    ReviewDocumentView,
    Runway,
)
from .aborting import AbortingScreen
from .base import AdaptiveScreen
from .commands import CommandsMixin
from .confirm import ConfirmScreen
from .help import HelpScreen
from .resume_mixin import ResumeMixin
from .review_mixin import ReviewMixin
from .run_poll_mixin import BRANCH_REFRESH_SECONDS, RunPollMixin
from .summary import outcome_summary


class CockpitScreen(RunPollMixin, ReviewMixin, ResumeMixin, CommandsMixin, AdaptiveScreen):
    ALLOW_SELECT = False
    BINDINGS = [
        Binding("x", "abort", "Abort"),
        Binding("r", "resume", "Resume"),
        Binding("q", "quit", "Exit"),
        Binding("l", "expand_output", "Output"),
        Binding("e", "collapse_output", "Back", show=False),
        Binding("escape", "back", "Back", show=False),
        Binding("z", "zoom", "Focus output"),
        Binding("i", "inspect_steps", "Inspect steps"),
        Binding("ctrl+p", "commands", "Commands", priority=True),
        Binding("s", "state", "State"),
        Binding("g", "gate", "Gate", show=False),
        Binding("c", "changes", "Files", show=False),
        Binding("o", "open_editor", show=False),
        Binding("f", "full_file", show=False),
        Binding("slash", "filter", show=False),
        *[Binding(str(number), f"choose({number})", show=False) for number in range(1, 10)],
        Binding("end", "tail", show=False),
        Binding("y", "copy_output", "Copy output", show=False),
        Binding("enter", "acknowledge", show=False, priority=True),
        Binding("question_mark", "help", "Help"),
    ]

    def __init__(self, session, *, editor_launcher=None, editor_env=None) -> None:
        super().__init__()
        self._init_run_poll(session)
        self._editor_launcher = editor_launcher or default_editor_launcher
        self._editor_env = editor_env or editor_environment
        self._output_cursor = OutputCursor(EngineOutput.MAX_COPY_LINES)
        self._output_expanded = False
        self._held_mode: str | None = None
        self._before_zoom: str | None = None
        self._focus_mode: str | None = None
        self._last_default: tuple | None = None
        self._selected_review_path: str | None = None
        self._filter = ""
        self._review_loaded = False
        self._review_tick = 0
        self._review_pending = False
        self._full_file = False
        self._current_document: ReviewDocument | None = None
        self._rendered_document_path: str | None = None
        self._document_key: tuple | None = None
        self._document_pending_key: tuple | None = None
        self._diagnostic = ""
        self._pending_decision: tuple[str, str | None, str | None] | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="shell"):
            yield HeaderRail(id="header")
            with Horizontal(id="workspace"):
                with Vertical(id="runway"):
                    yield Static(id="run-progress")
                    yield Static(id="workflow-name")
                    yield Runway(id="runway-graph")
                with Vertical(id="focus"):
                    with Horizontal(id="view-tabs"):
                        yield Static(id="view-label")
                        yield Static(id="review-status")
                    with VerticalScroll(id="overview"):
                        yield Static(id="overview-content")
                    with Vertical(id="review-panel"):
                        with Horizontal(id="review-picker"):
                            yield FeatureFileSelect(id="review-file-select")
                            yield Input(placeholder="filter paths", id="review-filter")
                        with Horizontal(id="review-body"):
                            with Vertical(id="review-index"):
                                yield FeatureFileList(id="feature-files")
                            with VerticalScroll(id="review-scroll"):
                                yield ReviewDocumentView(id="review-document")
                                yield MarkdownDocumentView(id="review-markdown")
                    with Horizontal(id="decide-bar"):
                        yield Static("DECIDE", id="decide-label")
                        yield GateDecisionBar(id="gate-decision")
                        yield Static(id="decide-hint")
                    yield EngineOutput(id="output")
            yield ErrorStrip(id="error-strip")
            yield CommandRail(id="command-rail")
        yield ResizeGuard(id="resize-guard")

    def on_mount(self) -> None:
        super().on_mount()
        self._refresh()
        # The timer only requests a poll; snapshot production runs in a
        # single-exclusive worker so rendering is never blocked by Git or I/O.
        self.set_interval(0.25, self._request_poll)
        self.set_interval(BRANCH_REFRESH_SECONDS, self._request_branch)

    def _refresh(self) -> None:
        self._request_poll(force=True)

    def _apply_snapshot(self, snapshot: RunSnapshot) -> None:
        if snapshot is None:
            return
        definition = getattr(self.session, "definition", None)
        projection = snapshot.graph_projection
        scope = active_call(projection) if projection else None
        name = snapshot.workflow_name or (definition.name if definition else snapshot.workflow_id)
        scope_path = scope.display_scope_path if scope else ""
        done = sum(1 for node in projection.nodes if node.status == "completed") if projection else 0
        total = len(projection.nodes) if projection else len(definition.steps) if definition else 0
        self.query_one(HeaderRail).update_snapshot(snapshot, done=done, total=total, scope=scope_path)
        label = self.query_one("#workflow-name", Static)
        label.update(Text(scope_path or name, style=palette.paper))
        label.tooltip = Text(f"{name}\n{scope_path}" if scope_path else name)
        self.query_one(Runway).update_projection(projection)
        self.query_one("#run-progress", Static).update(
            Text.assemble(("Runway   ", f"bold {palette.paper}"), (f"{done}/{total} done", palette.fog))
        )
        self._maybe_load_review(snapshot)
        self._update_output(snapshot)
        self._update_focus(snapshot)

    def _update_output(self, snapshot) -> None:
        update = self._output_cursor.advance(snapshot, TRUNCATION_MARKER)
        if update is not None:
            self.query_one(EngineOutput).append_lines(list(update.lines), reset=update.reset)

    def _update_focus(self, snapshot) -> None:
        definition = getattr(self.session, "definition", None)
        default_mode = default_focus_mode(snapshot)
        gate = snapshot.gate
        default = (default_mode, (gate.scope_path, gate.runtime_step_id) if gate else None)
        if default != self._last_default:
            self._held_mode = None
            self._output_expanded = False
            self._full_file = False
            self._last_default = default
        mode = self._held_mode or default_mode
        self._focus_mode = mode
        self._set_focus_mode(mode)
        step_label = self._step_label(snapshot, definition)
        if mode == "outcome":
            self._render_outcome(snapshot)
        elif mode == "gate":
            self._render_gate(snapshot, step_label)
        elif mode == "changes":
            self._render_changes(snapshot)
        elif mode == "state":
            self._render_state(snapshot, step_label)
        else:
            self._render_output_mode(snapshot, step_label)
        self._update_commands(snapshot)
        self._render_error_strip(snapshot)

    def _set_focus_mode(self, mode: str) -> None:
        snapshot = self._snapshot_now()
        overview = self.query_one("#overview", VerticalScroll)
        review = self.query_one("#review-panel")
        decide = self.query_one("#decide-bar")
        output = self.query_one(EngineOutput)
        full = mode in ("output", "zoom")
        self.query_one(HeaderRail).set_status_visible(mode != "outcome" or snapshot.stale)
        self.set_class(mode == "zoom", "zoom")
        output.display = True
        expanded = full or self._output_expanded
        output.set_state(snapshot, expanded, full)
        overview.display = mode not in ("changes", "zoom")
        overview.set_class(full, "compact-summary")
        overview.set_class(mode == "gate", "gate-summary")
        review.display = mode in ("gate", "changes")
        # The decide bar follows the unified gate snapshot: selectable while
        # ready, visible-but-disabled while submitted, unverified, or blocked
        # when the gate still declares options.
        decision = gate_decision(snapshot) if mode == "gate" else None
        decide.display = decision is not None and bool(decision.options)

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        # The picker combobox owns Enter while it (or its overlay list) is
        # focused; otherwise the global acknowledge binding swallows the key
        # and a narrow-viewport file choice can never be confirmed.
        if action == "acknowledge" and self._file_picker_focused():
            return False
        return super().check_action(action, parameters)

    def _file_picker_focused(self) -> bool:
        focused = self.app.focused
        if focused is None:
            return False
        return any(isinstance(node, FeatureFileSelect) for node in focused.ancestors_with_self)

    def _render_state(self, snapshot, step_label) -> None:
        self.query_one("#review-status", Static).update("")
        self.query_one("#view-label", Static).update(Text.assemble(("STATE", f"bold {palette.paper}")))
        parts: list = [
            (f"{step_label}\n\n", f"bold {palette.paper}"),
            (f"branch {snapshot.branch or 'unknown'}\n", palette.paper),
            (f"workflow {snapshot.workflow_name or snapshot.workflow_id}\n", palette.fog),
            (f"run {snapshot.run_id}\n", palette.cold),
            (f"status {snapshot.status}\n", palette.fog),
        ]
        if snapshot.adopted:
            parts.append(("ownership ADOPTED existing run\n", f"bold {palette.hold}"))
        parts.extend(self._context_lines(snapshot))
        self.query_one("#overview-content", Static).update(Text.assemble(*parts))

    @staticmethod
    def _context_lines(snapshot) -> list:
        if snapshot.context_error:
            return [(f"\n{snapshot.context_error}\n", palette.fault)]
        if snapshot.context_path:
            return [
                ("\ncontext ", palette.fog),
                (snapshot.context_path + "\n", palette.cold),
                (SKILL_GUIDANCE + "\n", palette.fog),
            ]
        return []

    def _render_output_mode(self, snapshot, step_label) -> None:
        projection = snapshot.graph_projection
        node = projection.by_key.get(current_key(projection)) if projection else None
        meta = f"Attempt {node.attempts or 1}" if node else ""
        if node and node.duration_seconds is not None:
            meta += f"   Step {format_elapsed(node.duration_seconds)}"
        self.query_one("#review-status", Static).update(Text(meta, palette.fog))
        self.query_one("#view-label", Static).update(Text(step_label, style=f"bold {palette.paper}"))
        next_step = "—" if snapshot.terminal else self._next_step(snapshot)
        self.query_one("#overview-content", Static).update(
            Text.assemble(("Next  ", palette.fog), (next_step, palette.paper))
        )

    def _step_label(self, snapshot, definition) -> str:
        selected = snapshot.current_step_id
        projection = snapshot.graph_projection
        if projection is not None:
            key = current_key(projection)
            node = projection.graph.by_key.get(key) if key else projection.graph.by_id.get(selected)
            if node is not None:
                return node.label
        if definition is not None:
            for step in definition.steps:
                if step.id == selected:
                    return step.label
        return selected or "—"

    @staticmethod
    def _next_step(snapshot) -> str:
        if snapshot.graph_projection is None:
            return "—"
        node = snapshot.graph_projection.next_node
        return node.label if node else "—"

    def _render_outcome(self, snapshot) -> None:
        self.query_one("#review-status", Static).update("")
        heading, content = outcome_summary(snapshot, self._resume_closing(snapshot))
        self.query_one("#view-label", Static).update(heading)
        self.query_one("#overview-content", Static).update(content)

    def action_zoom(self) -> None:
        if self._held_mode == "zoom":
            self._held_mode = self._before_zoom
        else:
            self._before_zoom = self._held_mode
            self._held_mode = "zoom"
        self._update_focus(self._snapshot_now())

    def action_expand_output(self) -> None:
        snapshot = self._snapshot_now()
        at_gate = snapshot.gate is not None
        if at_gate:
            if not self._output_expanded:
                self._output_expanded = True
                self._held_mode = "gate"
            elif self._held_mode != "output":
                self._held_mode = "output"
            else:
                self._output_expanded = False
                self._held_mode = None
        else:
            self._output_expanded = True
            self._held_mode = "output"
        self._update_focus(snapshot)
        self.query_one(EngineOutput).log().scroll_end(animate=False)

    def action_back(self) -> None:
        if isinstance(self.focused, Input):
            self.set_focus(None)
            return
        self.action_collapse_output()

    def action_collapse_output(self) -> None:
        snapshot = self._snapshot_now()
        self._output_expanded = False
        self._held_mode = None
        self._update_focus(snapshot)

    def action_tail(self) -> None:
        self.query_one(EngineOutput).log().scroll_end(animate=False)

    def action_copy_output(self) -> None:
        text = self.query_one(EngineOutput).output_text()
        if not text:
            self._show_transient("No engine output to copy")
            return
        self.app.copy_to_clipboard(text)
        self._show_transient("Engine output copied")

    def action_state(self) -> None:
        self._held_mode = "state"
        self._update_focus(self._snapshot_now())

    def action_gate(self) -> None:
        snapshot = self._snapshot_now()
        if snapshot.gate is not None:
            self._held_mode = "gate"
            self._update_focus(snapshot)

    def action_changes(self) -> None:
        snapshot = self._snapshot_now()
        if snapshot.gate is None and snapshot.review is None:
            return
        self._held_mode = "changes"
        if snapshot.gate is not None:
            self._reload_review()
        self._update_focus(snapshot)

    def action_choose(self, index: str | None = None) -> None:
        snapshot = self._snapshot_now()
        decision = gate_decision(snapshot)
        if self._focus_mode != "gate" or not decision.selectable:
            return
        if index is not None:
            try:
                number = int(index)
            except (TypeError, ValueError):
                return
            if not 1 <= number <= len(decision.options):
                return
            self._confirm_choice(decision.options[number - 1])
            return
        selected = self.query_one(GateDecisionBar).selected_option()
        if selected is not None:
            self._confirm_choice(selected)

    def on_gate_decision_bar_choice_activated(self, message: GateDecisionBar.ChoiceActivated) -> None:
        self._confirm_choice(message.choice)

    def _confirm_choice(self, choice: str) -> None:
        snapshot = self._snapshot_now()
        gate = snapshot.gate
        if gate is None or not gate.selectable:
            return
        prior = self.query_one(GateDecisionBar).selected_option()
        self._pending_decision = (choice, gate.token, prior)
        title = f"Submit {choice!r}?"
        effect = "The confirmed choice is submitted once. Persisted engine state stays authoritative."
        if gate.on_reject and choice.lower() in ("reject", "abort"):
            effect = f"This gate declares on_reject: {gate.on_reject}. " + effect
        self.app.push_screen(
            ConfirmScreen(
                title,
                effect,
                confirm_label=choice,
                note="Persisted engine state stays authoritative after submission.",
            ),
            self._after_choice,
        )

    def _after_choice(self, confirmed: bool | None) -> None:
        pending = self._pending_decision
        self._pending_decision = None
        if pending is None:
            return
        choice, token, prior = pending
        bar = self.query_one(GateDecisionBar)
        if not confirmed:
            bar.select(prior)
            return
        bar.select(choice)
        self._submit_decision(choice, token)

    @work(thread=True)
    def _submit_decision(self, choice: str, token: str | None) -> None:
        error = ""
        try:
            self.session.submit_decision(choice, token)
        except Exception as exc:  # noqa: BLE001 - refusal stays diagnostic
            error = str(exc)
        self.app.call_from_thread(self._after_submission, error)

    def _after_submission(self, error: str) -> None:
        if error:
            self._diagnostic = error
        else:
            self._show_transient("Choice submitted once.")
        self._review_loaded = False
        self._refresh()

    def on_option_list_option_highlighted(self, event) -> None:
        if event.option.id is None:
            return
        if event.option_list.id in ("feature-files", "changed-files"):
            self._select_review_path(str(event.option.id))
            event.stop()

    def on_feature_file_select_file_chosen(self, message: FeatureFileSelect.FileChosen) -> None:
        message.stop()
        self._select_review_path(message.path)

    def _select_review_path(self, path: str) -> None:
        """Route both the list and the combobox through one selection path."""
        self._selected_review_path = path
        self._full_file = False
        self._load_document(self._selected_review_path)

    def action_abort(self) -> None:
        snapshot = self._snapshot_now()
        if snapshot.terminal or snapshot.read_only:
            self.app.exit()
            return
        self.app.push_screen(
            ConfirmScreen(
                "Abort this run?",
                "The engine process group will be interrupted and stopped. This run cannot resume in this session.",
                confirm_label="Abort run",
                note="Worktree changes are preserved.",
                destructive=True,
            ),
            self._after_abort,
        )

    def _after_abort(self, confirmed: bool | None) -> None:
        if not confirmed:
            return
        self.app.push_screen(AbortingScreen())
        self._run_abort()

    @work(thread=True)
    def _run_abort(self) -> None:
        try:
            self.session.abort()
        finally:
            self.app.call_from_thread(self.app.exit)

    def action_quit(self) -> None:
        snapshot = self._snapshot_now()
        if snapshot.terminal or snapshot.read_only:
            self.app.exit()
            return
        self.action_abort()

    def action_acknowledge(self) -> None:
        snapshot = self._snapshot_now()
        if snapshot.terminal:
            self.app.exit()
            return
        if self._focus_mode != "gate":
            return
        if not gate_decision(snapshot).selectable:
            return
        selected = self.query_one(GateDecisionBar).selected_option()
        if selected is not None:
            self._confirm_choice(selected)

    def action_help(self) -> None:
        self.app.push_screen(HelpScreen())
