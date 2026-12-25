/**
 * Shared test fixtures mirroring ``workflow_cockpit/services/file_view.py``
 * and lightweight mock Pi 1.3.x contexts.
 */

import type {
  ExtensionAPI,
  ExtensionCommandContext,
  ExtensionContext,
  ExtensionToolContext,
  Theme,
  ToolDefinition,
} from "@earendil-works/pi-coding-agent";
import type { ReadEnvelope } from "../../../workflow_cockpit/integrations/pi/envelope.ts";
import type { CockpitToolRenderContext } from "../../../workflow_cockpit/integrations/pi/renderers.ts";
import type { CommandRunOptions, CommandRunner, ExecOutcome } from "../../../workflow_cockpit/integrations/pi/reader.ts";

export function liveFlatEnvelope(): ReadEnvelope {
  return {
    schema_version: 1,
    pointer: { state: "ok", run_id: "cockpit-20261225-001", detail: "" },
    run: {
      run_id: "cockpit-20261225-001",
      workflow_id: "spec-kit-extended-flow",
      branch: "feat/37-pi-scaffold",
      status: "running",
      owner: "owned",
    },
    step: {
      step_id: "prepare",
      runtime_step_id: "prepare",
      label: "Prepare Spec",
      scope_path: [],
      status: "running",
      active: true,
    },
    gate: null,
    projection: {
      nodes: [
        {
          id: "prepare",
          label: "Prepare Spec",
          key: ["prepare"],
          parent_key: null,
          depth: 0,
          branch: null,
          gate: false,
          is_call: false,
          workflow_id: "spec-kit-extended-flow",
          order: 0,
        },
        {
          id: "review-gate",
          label: "Review Gate",
          key: ["review-gate"],
          parent_key: null,
          depth: 0,
          branch: null,
          gate: true,
          is_call: false,
          workflow_id: "spec-kit-extended-flow",
          order: 1,
        },
      ],
      states: [
        {
          id: "prepare",
          key: ["prepare"],
          status: "running",
          active: true,
          attempts: 1,
          duration_seconds: 12.5,
          handled: false,
        },
        {
          id: "review-gate",
          key: ["review-gate"],
          status: "pending",
          active: false,
          attempts: 0,
          duration_seconds: null,
          handled: false,
        },
      ],
      current_node_id: "prepare",
      current_node_key: ["prepare"],
      next_node_id: "review-gate",
    },
    feature_files: {
      entries: [
        {
          path: "specs/037-pi-scaffold/spec.md",
          display: "spec.md",
          size: 4096,
          truncated: false,
        },
        {
          path: "specs/037-pi-scaffold/plan.md",
          display: "plan.md",
          size: 102400,
          truncated: true,
        },
      ],
      truncated: false,
    },
    conditions: [],
    file: null,
  };
}

export function composedPausedGateEnvelope(): ReadEnvelope {
  const base = liveFlatEnvelope();
  return {
    ...base,
    run: { ...base.run!, status: "paused" },
    step: {
      step_id: "approval",
      runtime_step_id: "review-release:approval",
      label: "Release Approval",
      scope_path: ["review-release"],
      status: "paused",
      active: true,
    },
    gate: {
      id: "approval",
      runtime_step_id: "review-release:approval",
      kind: "structured",
      message: "Approve the release plan before implementation?",
      options: ["approve", "revise", "reject"],
      on_reject: "retry",
      scope_path: ["review-release"],
      token: null,
      ledger: { state: "open", attempts: 1 },
      blocked: false,
      reason: "",
      reason_kind: "",
    },
  };
}

export function blockedGateEnvelope(): ReadEnvelope {
  const base = composedPausedGateEnvelope();
  return {
    ...base,
    gate: {
      ...base.gate!,
      kind: "blocked",
      ledger: { state: "blocked", attempts: 2 },
      blocked: true,
      reason: "Undecidable gate in 'fanout > approval': runs under fan-out. Only Abort is available.",
      reason_kind: "undecidable",
    },
  };
}

export function missingStateEnvelope(): ReadEnvelope {
  return {
    schema_version: 1,
    pointer: { state: "ok", run_id: "cockpit-20261225-001", detail: "" },
    run: {
      run_id: "cockpit-20261225-001",
      workflow_id: "spec-kit-extended-flow",
      branch: "feat/37-pi-scaffold",
      status: null,
      owner: "none",
    },
    step: null,
    gate: null,
    projection: null,
    feature_files: { entries: [], truncated: false },
    conditions: [
      { source: "state.json", kind: "missing", detail: "state.json is missing." },
    ],
    file: null,
  };
}

export function noRunEnvelope(): ReadEnvelope {
  return {
    schema_version: 1,
    pointer: { state: "empty", run_id: null, detail: "" },
    run: null,
    step: null,
    gate: null,
    projection: null,
    feature_files: { entries: [], truncated: false },
    conditions: [],
    file: null,
  };
}

export function fileReadEnvelope(overrides: Partial<NonNullable<ReadEnvelope["file"]>> = {}): ReadEnvelope {
  const base = liveFlatEnvelope();
  return {
    ...base,
    file: {
      path: "specs/037-pi-scaffold/spec.md",
      content: "# Spec\n\nDetails here.\n",
      truncated: false,
      binary: false,
      note: "",
      error: "",
      total_bytes: 23,
      ...overrides,
    },
  };
}

export type RecordedCall = {
  executable: string;
  args: string[];
  options: CommandRunOptions;
};

export function createStubRunner(
  responder: (call: RecordedCall, index: number) => ExecOutcome | Promise<ExecOutcome>,
): { runner: CommandRunner; calls: RecordedCall[] } {
  const calls: RecordedCall[] = [];
  const runner: CommandRunner = async (executable, args, options) => {
    const call: RecordedCall = { executable, args: [...args], options };
    const index = calls.length;
    calls.push(call);
    return responder(call, index);
  };
  return { runner, calls };
}

export type RecordedNotification = {
  message: string;
  type: "info" | "warning" | "error" | undefined;
};

export function createMockContext(options: {
  cwd?: string;
  mode?: ExtensionContext["mode"];
  hasUI?: boolean;
  ui?: Record<string, unknown>;
} = {}): {
  ctx: ExtensionToolContext & ExtensionCommandContext;
  notifications: RecordedNotification[];
  uiCalls: string[];
} {
  const notifications: RecordedNotification[] = [];
  const uiCalls: string[] = [];
  const mode = options.mode ?? "tui";
  const hasUI = options.hasUI ?? (mode === "tui" || mode === "rpc");
  const defaultUi = {
    notify(message: string, type?: "info" | "warning" | "error") {
      uiCalls.push("notify");
      notifications.push({ message, type });
    },
    setWidget() {
      uiCalls.push("setWidget");
    },
    confirm: async () => {
      uiCalls.push("confirm");
      return false;
    },
    select: async () => {
      uiCalls.push("select");
      return undefined;
    },
    input: async () => {
      uiCalls.push("input");
      return undefined;
    },
    setStatus() {
      uiCalls.push("setStatus");
    },
    custom: async () => {
      uiCalls.push("custom");
      return undefined;
    },
  };

  const ctx = {
    cwd: options.cwd ?? "/tmp/project",
    mode,
    hasUI,
    ui: options.ui ?? defaultUi,
  } as unknown as ExtensionToolContext & ExtensionCommandContext;

  return { ctx, notifications, uiCalls };
}

export function createStubTheme(): Theme {
  return {
    fg: (_color: string, text: string) => text,
    bg: (_color: string, text: string) => text,
    bold: (text: string) => text,
    italic: (text: string) => text,
    underline: (text: string) => text,
    inverse: (text: string) => text,
    strikethrough: (text: string) => text,
  } as unknown as Theme;
}

export function createStubRenderContext<TArgs>(args: TArgs, overrides: Record<string, unknown> = {}) {
  return {
    args,
    toolCallId: "tc-1",
    invalidate: () => {},
    lastComponent: undefined,
    state: {},
    cwd: "/tmp/project",
    executionStarted: true,
    argsComplete: true,
    isPartial: false,
    expanded: false,
    showImages: false,
    isError: false,
    durationMs: 12,
    outputPad: 0,
    ...overrides,
  } as unknown as Omit<CockpitToolRenderContext, "args"> & { args: TArgs };
}

export type MockSentMessage = {
  message: {
    customType: string;
    content: unknown;
    display: boolean;
    details?: unknown;
  };
  options?: {
    triggerTurn?: boolean;
    deliverAs?: "steer" | "followUp" | "nextTurn";
  };
};

export type MockExtensionHarness = {
  api: ExtensionAPI;
  tools: Map<string, ToolDefinition<any, any, any>>;
  commands: Map<string, { description?: string; handler: (args: string, ctx: ExtensionCommandContext) => Promise<void> }>;
  shortcuts: Map<string, { description?: string; handler: (ctx: ExtensionContext) => Promise<void> | void }>;
  handlers: Map<string, Array<(event: any, ctx: ExtensionContext) => any>>;
  sentMessages: MockSentMessage[];
};

export function createMockExtensionAPI(): MockExtensionHarness {
  const tools = new Map<string, ToolDefinition<any, any, any>>();
  const commands = new Map<
    string,
    { description?: string; handler: (args: string, ctx: ExtensionCommandContext) => Promise<void> }
  >();
  const shortcuts = new Map<
    string,
    { description?: string; handler: (ctx: ExtensionContext) => Promise<void> | void }
  >();
  const handlers = new Map<string, Array<(event: any, ctx: ExtensionContext) => any>>();
  const sentMessages: MockSentMessage[] = [];

  const api = {
    on(event: string, handler: (event: any, ctx: ExtensionContext) => any) {
      const list = handlers.get(event) ?? [];
      list.push(handler);
      handlers.set(event, list);
      return () => {};
    },
    registerTool(tool: ToolDefinition<any, any, any>) {
      tools.set(tool.name, tool);
    },
    registerCommand(
      name: string,
      options: { description?: string; handler: (args: string, ctx: ExtensionCommandContext) => Promise<void> },
    ) {
      commands.set(name, options);
    },
    registerShortcut(
      shortcut: string,
      options: { description?: string; handler: (ctx: ExtensionContext) => Promise<void> | void },
    ) {
      shortcuts.set(shortcut, options);
    },
    sendMessage(message: MockSentMessage["message"], options?: MockSentMessage["options"]) {
      sentMessages.push({ message, options });
    },
  } as unknown as ExtensionAPI;

  return { api, tools, commands, shortcuts, handlers, sentMessages };
}
