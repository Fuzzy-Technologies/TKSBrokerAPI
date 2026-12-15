# ADR 0013 · Keep the terminal interaction layer optional

**Proposed** · [Toolkit comparison #323](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/323) · [Terminal goals #315](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/315)

## Context

The [Linux replay](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/f2a27c9136bbf4272f243a4eeb7be388c658adf1/research/terminal/README.md#linux-observations) measured four isolated adapters against one installed projection implementation. All preserved the same data, blocked command and draft through resize and refresh. The standard library required no added packages. Blessed was the smallest installed alternative at 4.4 MiB, but its process peak reached 46.9 MiB. Both paths left scheduling and redraw logic in application code.

## Decision

**Defer the full-screen toolkit choice.** Keep the [line-oriented fallback](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/f2a27c9136bbf4272f243a4eeb7be388c658adf1/research/terminal/README.md#replay-the-experiment) usable without UI extras. Continue the [REPL work](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/319) against read-only projections. Keep the fixture layout and keys experimental.

## Consequences

The fallback cannot repaint while waiting for a submitted line. A richer interface could justify the cost of prompt_toolkit editing or Textual widgets. Before selecting one, repeat the keyboard and cancellation controls on Windows and macOS, verify assistive access, and measure retained memory and queue behavior under [sustained replay](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/339). Keep packaging, history policy, performance budgets and live execution outside this decision.
