"""Tactical Mission Control launch screen: Hangar sidebar, Mission Briefing, and in-place setup."""

from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.widgets import Button, Checkbox, Input, OptionList, Select, Static
from textual.widgets.option_list import Option

from ...services.definition import InputSpec, WorkflowDefinition
from ...services.registry import RegistryError
from ...services.start_guard import StartGuard
from ..palette import palette
from ..widgets import LaunchHeaderRail, ResizeGuard
from ..widgets.launch_briefing import (
    LaunchBriefing,
    render_launch_commands,
    render_workflow_option,
)
from .base import AdaptiveScreen
from .confirm import ConfirmScreen
from .help import HelpScreen
from .launch_runs import ExistingRunsList, LaunchRunsMixin


class WorkflowList(OptionList):
    """Workflow chooser with terminal-native navigation."""

    BINDINGS = [
        Binding("j", "cursor_down", show=False),
        Binding("k", "cursor_up", show=False),
    ]


class LaunchScreen(LaunchRunsMixin, AdaptiveScreen):
    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("escape", "back", "Workflows"),
        Binding("question_mark", "help", "Help"),
        Binding("d", "delete_run", "Delete run"),
    ]

    def __init__(self, session, report=None) -> None:
        super().__init__()
        self.session = session
        self.report = report
        self.selected = 0
        self.configuring = False
        self._dirty_confirmed = False
        self._pending_adopt: str | None = None
        self._pending_delete: str | None = None
        self._catalog_summary = ""
        self._definition: WorkflowDefinition | None = None
        self._runnable_count = 0
        self._adoptable_count = 0
        self._first_adoptable_id = ""
        self._unavailable = False
        self._branch = "unknown"
        self._dirty = False
        try:
            self._entries = session.list_workflows()
            self._registry_error = ""
        except RegistryError as exc:
            self._entries = ()
            self._registry_error = str(exc)

    def compose(self) -> ComposeResult:
        with Vertical(id="shell"):
            yield LaunchHeaderRail(id="launch-header")
            with Horizontal(id="launch-workspace"):
                with Vertical(id="launch-content"):
                    with Vertical(id="workflow-picker"):
                        yield Static(id="workflows-heading", classes="hangar-heading")
                        yield WorkflowList(id="workflows")
                        yield Static(id="catalog-note")
                    yield Static(id="hangar-divider")
                    with Vertical(id="existing-runs-section"):
                        yield Static(id="runs-heading", classes="hangar-heading")
                        yield ExistingRunsList(id="existing-runs")
                        yield Static(id="existing-runs-note")
                with VerticalScroll(id="launch-stage"):
                    yield LaunchBriefing(id="launch-briefing")
                    yield Static(id="workflow-empty")
                    with Vertical(id="launch-detail"):
                        yield Static("02 / CONFIGURE RUN", id="detail-label", classes="section-label")
                        yield Static(id="detail-name")
                        yield Static(id="detail-description")
                        yield Static(id="detail-flow")
                        yield Vertical(id="config-form")
                        yield Static(id="launch-state")
                        yield Button("START RUN  [enter]", id="start", variant="primary")
                        yield Static(
                            "Baseline commit is captured at Start. Nothing runs until you decide.",
                            id="start-note",
                        )
                    yield Static("", id="validation")
            yield Static(id="launch-commands")
        yield ResizeGuard(id="resize-guard")

    async def on_mount(self) -> None:
        super().on_mount()
        self._refresh_git_state()
        self.query_one("#hangar-divider", Static).update(Text("─" * 40, style=palette.rail))
        self._render_runs_heading()
        self._load_existing_runs()
        listing = self.query_one("#workflows", OptionList)
        if self._registry_error:
            self._unavailable = True
            self._render_workflows_heading(0)
            self._update_header()
            self._show_empty_state(
                "NO WORKFLOWS AVAILABLE",
                self._registry_error,
                "Repair the workflow registry, then restart the cockpit.",
            )
            return
        options = []
        selectable: list[int] = []
        first_failure = ""
        for index, entry in enumerate(self._entries):
            definition, failure = self._probe(entry.id)
            if failure is None:
                selectable.append(index)
            elif not first_failure:
                first_failure = f"{entry.name}: {failure}"
            options.append(
                Option(
                    render_workflow_option(index, entry.name, definition, failure),
                    id=entry.id,
                    disabled=failure is not None,
                )
            )
        listing.add_options(options)
        self._runnable_count = len(selectable)
        self._catalog_summary = (
            f"{len(selectable)} of {len(options)} workflow{'s' if len(options) != 1 else ''} runnable"
            if first_failure
            else f"{len(options)} workflow{'s' if len(options) != 1 else ''} available"
        )
        self._render_workflows_heading(len(selectable))
        if selectable:
            self._unavailable = False
            self.selected = selectable[0]
            listing.highlighted = self.selected
            listing.focus()
            self._set_catalog_note(self._catalog_summary)
            self._update_header()
            await self.update_selection()
        elif options:
            self._unavailable = True
            self._update_header()
            self._show_empty_state(
                "WORKFLOWS UNAVAILABLE",
                first_failure or "Every installed workflow failed to load.",
                "Reinstall with:  specify workflow add <id>",
            )
        else:
            self._unavailable = True
            self._update_header()
            self._show_empty_state(
                "NO WORKFLOWS AVAILABLE",
                "This project has no enabled workflows to run.",
                "Install one with:  specify workflow add <id>",
            )

    def _probe(self, workflow_id: str) -> tuple[WorkflowDefinition | None, str | None]:
        """Resolve one listed workflow up front; failures disable the card with a reason."""
        try:
            return self.session.select(workflow_id), None
        except Exception as exc:  # noqa: BLE001 - any load failure marks the entry unavailable
            return None, str(exc)

    def _refresh_git_state(self) -> None:
        self._branch = self.session.git.branch() or "unknown"
        self._dirty = bool(self.session.git.is_dirty())

    def _engine_label(self) -> str:
        compat = getattr(self.report, "compatibility", None)
        return str(getattr(compat, "raw", "") or "")

    def _update_header(self) -> None:
        root = getattr(getattr(self.session, "project_root", None), "__str__", lambda: "")()
        self.query_one("#launch-header", LaunchHeaderRail).update_launch(
            branch=self._branch,
            dirty=self._dirty,
            project_root=root,
            engine_label=self._engine_label(),
            workflow_count=self._runnable_count,
            adoptable_count=self._adoptable_count,
            unavailable=self._unavailable,
        )

    def _render_workflows_heading(self, runnable: int) -> None:
        self.query_one("#workflows-heading", Static).update(
            Text.assemble(("WORKFLOWS", f"bold {palette.paper}"), (f"   {runnable} ready", palette.fog))
        )

    def _render_runs_heading(self) -> None:
        parts: list = [("RECENT RUNS", f"bold {palette.paper}"), ("   [Tab]", palette.fog)]
        if self._adoptable_count:
            parts.append((f"  {self._adoptable_count} adoptable", palette.hold))
        self.query_one("#runs-heading", Static).update(Text.assemble(*parts))

    def _on_existing_runs_loaded(self, descriptors: tuple) -> None:
        adoptable = [d for d in descriptors if d.adoptable]
        self._adoptable_count = len(adoptable)
        self._first_adoptable_id = adoptable[0].run_id[-8:] if adoptable else ""
        self._render_runs_heading()
        self._update_header()
        self._render_preflight_briefing()

    def _set_catalog_note(self, text: str, *, fault: bool = False) -> None:
        try:
            note = self.query_one("#catalog-note", Static)
        except NoMatches:
            return
        note.update(Text.assemble((text, palette.fault if fault else palette.fog)))

    def _show_empty_state(self, heading: str, detail: str, repair: str) -> None:
        self._definition = None
        self.query_one("#workflow-picker").display = False
        self.query_one("#hangar-divider").display = False
        self.query_one("#launch-briefing").display = False
        self.query_one("#launch-detail").display = False
        self.query_one("#workflow-empty", Static).update(
            Text.assemble(
                (f"[!]  {heading}\n\n", f"bold {palette.hold}"),
                (f"{detail}\n\n", palette.paper),
                (repair, palette.cold),
            )
        )
        self.query_one("#workflow-empty").display = True
        self._render_commands()

    def _entry(self):
        if not self._entries:
            return None
        return self._entries[self.selected]

    def _render_preflight_briefing(self) -> None:
        try:
            briefing = self.query_one("#launch-briefing", LaunchBriefing)
        except NoMatches:
            return
        briefing.update_preflight(self._branch, self._dirty, self._adoptable_count, self._first_adoptable_id)

    def _render_briefing(self, entry, definition: WorkflowDefinition | None, error: str = "") -> None:
        self.query_one("#launch-briefing", LaunchBriefing).update_workflow(
            entry,
            definition,
            branch=self._branch,
            dirty=self._dirty,
            adoptable_count=self._adoptable_count,
            first_adoptable_id=self._first_adoptable_id,
            error=error,
        )

    async def update_selection(self) -> None:
        entry = self._entry()
        if entry is None:
            return
        self._refresh_git_state()
        self._update_header()
        try:
            self._definition = self.session.select(entry.id)
        except Exception as exc:
            self._definition = None
            self._render_briefing(entry, None, error=str(exc))
            self.query_one("#detail-name", Static).update(Text.assemble((entry.name, palette.paper)))
            self.query_one("#detail-description", Static).update(Text.assemble((str(exc), palette.fault)))
            self.query_one("#detail-flow", Static).update("")
            await self.query_one("#config-form", Vertical).remove_children()
            self._apply_start_readiness(str(exc))
            self._set_catalog_note(f"{entry.name} is unavailable: {exc}", fault=True)
            self._render_commands()
            return
        definition = self._definition
        self._set_catalog_note(self._catalog_summary)
        self._render_briefing(entry, definition)
        self.query_one("#detail-name", Static).update(Text.assemble((definition.name, f"bold {palette.paper}")))
        self.query_one("#detail-description", Static).update(Text.assemble((definition.description, palette.fog)))
        flow = " -> ".join(step.id for step in definition.steps)
        self.query_one("#detail-flow", Static).update(Text.assemble((flow, palette.cold)))
        self.query_one("#launch-briefing").display = not self.configuring
        self.query_one("#launch-detail").display = self.configuring
        self.query_one("#launch-workspace").set_class(self.configuring, "configuring")
        await self._build_form(definition.presented_inputs)
        self._apply_start_readiness(self.session.compatibility_error or None)
        self._render_state()
        self._render_commands()

    def _apply_start_readiness(self, reason: str | None) -> None:
        """Keep Start visible; when blocked, disable it and name the reason."""
        button = self.query_one("#start", Button)
        button.display = True
        button.disabled = reason is not None
        self.query_one("#validation", Static).update(Text.assemble((reason, palette.fault)) if reason else "")

    def _render_state(self) -> None:
        detail = "dirty - confirmation required" if self._dirty else "clean"
        tone = palette.hold if self._dirty else palette.signal
        self.query_one("#launch-state", Static).update(
            Text.assemble(
                ("  BRANCH ", palette.fog),
                (self._branch, palette.paper),
                ("   /   WORKTREE ", palette.fog),
                (detail, tone),
            )
        )

    async def _build_form(self, inputs: tuple[InputSpec, ...]) -> None:
        form = self.query_one("#config-form", Vertical)
        await form.remove_children()
        if not inputs:
            await form.mount(Static(Text.assemble(("This workflow declares no inputs.", palette.fog))))
            return
        widgets = []
        for spec in inputs:
            label = spec.label + (" *" if spec.required else "")
            widgets.append(Static(label, classes="field-label"))
            widget_id = f"input-{spec.name}"
            if spec.type == "boolean":
                widgets.append(Checkbox(spec.name, value=bool(spec.default), id=widget_id))
            elif spec.enum:
                choices = [(str(choice), str(choice)) for choice in spec.enum]
                initial = str(spec.default) if spec.has_default else choices[0][1]
                widgets.append(Select(choices, value=initial, allow_blank=False, id=widget_id))
            else:
                value = "" if not spec.has_default else str(spec.default)
                widgets.append(Input(value=value, id=widget_id))
        await form.mount(*widgets)

    def _collect_values(self) -> dict:
        values: dict = {}
        definition = self._definition
        if definition is None:
            return values
        form = self.query_one("#config-form", Vertical)
        for spec in definition.presented_inputs:
            try:
                widget = form.query_one(f"#input-{spec.name}")
            except NoMatches:
                continue
            if isinstance(widget, Checkbox):
                values[spec.name] = widget.value
            elif isinstance(widget, Select):
                values[spec.name] = "" if widget.value is Select.BLANK else widget.value
            else:
                values[spec.name] = widget.value
        return values

    async def configure(self) -> None:
        if self._definition is None:
            return
        self.configuring = True
        await self.update_selection()
        self.query_one("#launch-stage", VerticalScroll).scroll_home(animate=False)
        self._first_field_focus()

    def _render_commands(self) -> None:
        commands = self.query_one("#launch-commands", Static)
        if self.configuring:
            mode = "configuring"
        else:
            focused_runs = False
            try:
                focused_runs = self.query_one("#existing-runs", ExistingRunsList).has_focus
            except NoMatches:
                focused_runs = False
            if focused_runs:
                mode = "runs"
            elif self._entries and not self._registry_error and not self._unavailable:
                mode = "workflows"
            else:
                mode = "empty"
        commands.update(render_launch_commands(mode))

    def on_focus(self, event) -> None:
        self._render_commands()

    def on_blur(self, event) -> None:
        self._render_commands()

    def on_descendant_focus(self, event) -> None:
        self._render_commands()

    def on_descendant_blur(self, event) -> None:
        self._render_commands()

    def _first_field_focus(self) -> None:
        form = self.query_one("#config-form", Vertical)
        for spec in self._definition.presented_inputs if self._definition else ():
            try:
                form.query_one(f"#input-{spec.name}").focus()
                return
            except NoMatches:
                continue
        try:
            button = self.query_one("#start", Button)
        except NoMatches:
            return
        if not button.disabled:
            button.focus()

    def start(self) -> None:
        if self._definition is None:
            return
        if self.query_one("#start", Button).disabled:
            return
        refusal = StartGuard(self.session.project_root).check()
        if refusal is not None:
            self.query_one("#validation", Static).update(Text.assemble((refusal.message, palette.fault)))
            return
        values = self._collect_values()
        _resolved, errors = self.session.validate(values)
        if errors:
            self.query_one("#validation", Static).update(
                Text.assemble((errors[next(iter(errors))], palette.fault))
            )
            self._first_field_focus()
            return
        self.query_one("#validation", Static).update("")
        if self.session.git.is_dirty() and not self._dirty_confirmed:
            self.app.push_screen(
                ConfirmScreen(
                    "Start on a dirty worktree?",
                    "The worktree has uncommitted changes. They are allowed and do not block the run.",
                    confirm_label="Start anyway",
                    note="Start is not blocked. One confirmation only.",
                ),
                self._after_dirty,
            )
            return
        self._do_start(values)

    def _after_dirty(self, confirmed: bool | None) -> None:
        if confirmed:
            self._dirty_confirmed = True
            self._do_start(self._collect_values())

    def _do_start(self, values: dict) -> None:
        resolved, errors = self.session.validate(values)
        if errors:
            self.query_one("#validation", Static).update(
                Text.assemble((errors[next(iter(errors))], palette.fault))
            )
            return
        try:
            self.session.start(resolved)
        except Exception as exc:
            self.query_one("#validation", Static).update(Text.assemble((str(exc), palette.fault)))
            return
        from .cockpit import CockpitScreen

        self.app.switch_screen(CockpitScreen(self.session))

    async def action_back(self) -> None:
        if not self.configuring:
            return
        self.configuring = False
        self.query_one("#validation", Static).update("")
        await self.update_selection()
        self.query_one("#workflows", OptionList).focus()

    def action_help(self) -> None:
        self.app.push_screen(HelpScreen())

    def action_quit(self) -> None:
        self.app.exit()

    async def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option_list.id == "existing-runs":
            self._render_commands()
            return
        if event.option_list.id != "workflows":
            return
        self.selected = event.option_index
        self.configuring = False
        await self.update_selection()

    async def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id == "workflows":
            await self.configure()
        elif event.option_list.id == "existing-runs":
            self._select_existing_run(event.option_index)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "start":
            self.start()
        elif event.button.id == "configure-btn":
            await self.configure()
