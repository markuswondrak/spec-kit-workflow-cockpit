/**
 * Session lifecycle state for the Workflow Cockpit Pi extension.
 *
 * Binds on ``session_start`` or lazily on first use, and releases idempotently
 * in ``session_shutdown``. Never captures an ``ExtensionContext`` across events
 * or sessions: every handler receives and uses only its active ``ctx``.
 */

export type SelfUpdateOutcome = {
  attempted: boolean;
  ok: boolean;
  updated: boolean;
  reload_required: boolean;
  residual_incompatibility: boolean;
  skipped_already_attempted: boolean;
  output: string;
  error?: string;
};

export type SelfUpdateRunResult = {
  outcome: SelfUpdateOutcome;
  alreadyAttempted: boolean;
};

export type SessionLifecycleState = {
  readonly bound: boolean;
  readonly selfUpdateAttempted: boolean;
  readonly lastSelfUpdate: SelfUpdateOutcome | null;
  start(): void;
  ensureBound(): void;
  runSelfUpdateOnce(execute: () => Promise<SelfUpdateOutcome>): Promise<SelfUpdateRunResult>;
  release(): void;
};

export function createSessionLifecycleState(): SessionLifecycleState {
  let bound = false;
  let generation = 0;
  let selfUpdateAttempted = false;
  let lastSelfUpdate: SelfUpdateOutcome | null = null;
  let inFlightSelfUpdate: Promise<SelfUpdateOutcome> | null = null;

  return {
    get bound() {
      return bound;
    },
    get selfUpdateAttempted() {
      return selfUpdateAttempted;
    },
    get lastSelfUpdate() {
      return lastSelfUpdate;
    },
    start() {
      generation += 1;
      bound = true;
      selfUpdateAttempted = false;
      lastSelfUpdate = null;
      inFlightSelfUpdate = null;
    },
    ensureBound() {
      if (!bound) {
        bound = true;
      }
    },
    async runSelfUpdateOnce(
      execute: () => Promise<SelfUpdateOutcome>,
    ): Promise<SelfUpdateRunResult> {
      if (selfUpdateAttempted && lastSelfUpdate !== null) {
        return { outcome: lastSelfUpdate, alreadyAttempted: true };
      }
      if (inFlightSelfUpdate !== null) {
        const outcome = await inFlightSelfUpdate;
        return { outcome, alreadyAttempted: true };
      }
      const runGeneration = generation;
      const pending = execute();
      inFlightSelfUpdate = pending;
      try {
        const outcome = await pending;
        if (generation === runGeneration) {
          selfUpdateAttempted = true;
          lastSelfUpdate = outcome;
          inFlightSelfUpdate = null;
        }
        return { outcome, alreadyAttempted: false };
      } catch (err) {
        if (generation === runGeneration) {
          inFlightSelfUpdate = null;
        }
        throw err;
      }
    },
    release() {
      if (!bound && !selfUpdateAttempted && lastSelfUpdate === null && inFlightSelfUpdate === null) {
        return;
      }
      generation += 1;
      bound = false;
      selfUpdateAttempted = false;
      lastSelfUpdate = null;
      inFlightSelfUpdate = null;
    },
  };
}
