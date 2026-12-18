"""Contextual shortcuts and the run-local command palette."""

from __future__ import annotations

from functools import partial

from ..view_model import gate_decision, resume_decision
from ..widgets import CommandRail
from .inspector import StepInspector


class CommandsMixin:
    def action_inspect_steps(self) -> None:
        projection = self._snapshot_now().graph_projection
        if projection and projection.nodes:
            self.app.push_screen(StepInspector(projection))

    def action_commands(self) -> None:
        snapshot = self._snapshot_now()
        commands = [
            ("Show run state", self.action_state, "s"),
            ("Focus Engine Output" if self._focus_mode != "zoom" else "Leave focus mode", self.action_zoom, "z"),
            ("Show Engine Output", self.action_expand_output, "l"),
            ("Follow output tail", self.action_tail, "End"),
            ("Copy Engine Output", self.action_copy_output, "y"),
            ("Show help", self.action_help, "?"),
        ]
        if snapshot.graph_projection and snapshot.graph_projection.nodes:
            commands.append(("Inspect steps", self.action_inspect_steps, "i"))
        if self._held_mode or self._output_expanded:
            commands.append(("Return to run", self.action_collapse_output, "e"))
        if snapshot.gate and not snapshot.terminal:
            commands.append(("Show gate", self.action_gate, "g"))
            if self._focus_mode == "gate" and snapshot.gate.selectable and not snapshot.read_only:
                for index, choice in enumerate(snapshot.gate.options, 1):
                    choose = partial(self._palette_choice, snapshot.gate.token, choice)
                    commands.append((f"Decide: {choice}", choose, str(index) if index <= 9 else ""))
        if snapshot.gate or snapshot.review:
            commands.append(("Show Feature Files", self.action_changes, "c"))
        if self._focus_mode in ("gate", "changes"):
            commands.append(("Filter files", self.action_filter, "/"))
            if self._selected_review_path:
                commands.append(("Read full file", self.action_full_file, "f"))
            if not snapshot.read_only and self._editor_available():
                commands.append(("Open file in editor", self.action_open_editor, "o"))
        if resume_decision(snapshot).available:
            commands.append(("Resume failed run", self.action_resume, "r"))
        if snapshot.terminal or snapshot.read_only:
            commands.append(("Close run", self.action_quit, "q"))
        else:
            commands.append(("Abort run", self.action_abort, "x"))
        self.app.search_commands(commands, placeholder="Search cockpit actions…")

    def _palette_choice(self, token, choice) -> None:
        snapshot = self._snapshot_now()
        gate = snapshot.gate
        if (
            not snapshot.read_only
            and not snapshot.terminal
            and gate
            and gate.token == token
            and choice in gate.options
        ):
            self._confirm_choice(choice)

    def _update_commands(self, snapshot) -> None:
        actions = []
        mode = self._focus_mode
        decision = gate_decision(snapshot)
        if mode == "gate" and decision.selectable and not snapshot.read_only:
            count = min(9, len(decision.options))
            actions.append(("1" if count == 1 else f"1-{count}", "Decide"))
        if mode == "zoom":
            actions.append(("z", "Restore"))
        elif mode == "output" and not snapshot.awaiting_decision and not snapshot.terminal:
            actions.append(("z", "Focus"))
        elif mode in ("state", "changes", "output"):
            actions.append(("e", "Back"))
        if mode in ("zoom", "output"):
            actions.extend([("End", "Follow"), ("y", "Copy")])
        else:
            actions.append(("l", "Output"))
        if mode in ("gate", "changes"):
            actions.append(("/", "Filter"))
        if resume_decision(snapshot).available:
            actions.append(("r", "Resume"))
        if snapshot.graph_projection and snapshot.graph_projection.nodes:
            actions.append(("i", "Steps"))
        actions.append(("Ctrl+P", "Commands"))
        actions.append(("?", "Help"))
        if snapshot.terminal:
            actions.append(("Enter", "Close"))
        elif snapshot.read_only:
            actions.append(("q", "Close"))
        else:
            actions.append(("x", "Abort run"))
        self.query_one(CommandRail).set_actions(actions)
