# Offline terminal comparison

[Issue #323](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/323) asks how much UI machinery a read-only session needs. The [proposed decision](../../docs/adr/0013-terminal-prototypes.md) follows this comparison. These experiments live outside the package. They require no account, token or server.

## Replay the experiment

Use Linux with a PTY, procfs, Bash, Git, uv and CPython 3.14 and 3.15. Run from the checkout root with the project's build tools installed. The preparation step may download wheels. Use a populated uv cache and `UV_OFFLINE=1` for offline preparation. The replay itself uses local data only.

```bash
set -euo pipefail
scratch=$(mktemp -d)
base=fb1aec19c63cf5b940d7e207d4d55e54b16b5e14
mkdir "$scratch/base"
git archive "$base" | tar -xf - -C "$scratch/base"
TKS_SOURCE_REVISION="$base" python -m build --wheel --no-isolation --outdir "$scratch" "$scratch/base"
for version in 3.14 3.15
do
    root="$scratch/$version"
    bash research/terminal/prepare.sh "python$version" "$scratch"/*.whl "$root"
    "$root/observer/bin/python" -IB research/terminal/replay.py "$root" --rounds 8
done
```

[Preparation](prepare.sh) creates an empty environment for each adapter and a separate observer with pyte 0.8.2. The same 2.0.dev0 wheel supplies the standard-library-only money, projection and serialization modules. The experiment deliberately omits unrelated client dependencies. This isolates toolkit costs and cannot establish full client startup time or packaging compatibility. The [constraints](constraints.txt) apply only here.

For portable checks in each project test environment run `python -B -m pytest -q --disable-socket research/terminal tests/test_projections.py tests/test_projection_serialization.py tests/test_architecture.py`. These checks need no terminal library. Performance runs stay separate.

Try `"$root/plain/bin/python" -IB research/terminal/prototype.py repl` in a terminal for the line fallback. Type one exact key and Enter. Blank input never repeats a command. Refreshes are applied at the next input. For immediate keys, replace `plain` in the path and `repl` in the command with the same adapter name from the table. Raw key modes can process pasted text as multiple keys. No adapter can place an order.

## Windows startup check

The [initial Windows replay](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/435#issuecomment-7755189837) stopped both asynchronous adapters before their first frame. The Windows event loop creates a local socket pair for wakeups. The [standard-library runner](https://docs.python.org/3/library/asyncio-runner.html#runner-context-manager) now initializes this pair before the process installs its audit hook. The hook remains active during toolkit imports, rendering and shutdown. It rejects bind, connect, address resolution and sendto events even on loopback. This diagnostic covers those Python audit events only.

On native Windows, use separate Python 3.14 and 3.15 environments with the common wheel installed. Run the portable tests above in the project test environments. In the matching adapter environments, run the following commands in an interactive console or ConPTY from the checkout root.

```powershell
python -IB research/terminal/prototype.py prompt
python -IB research/terminal/prototype.py textual
```

For each run, verify the first portfolio frame, press `x` and `d`, then resize from 80×24 to 120×32 and back. The draft must remain `x`. Press `r` then `c` within 250 ms. After 350 ms press `b` and expect the blocked message with revision 0 still stale. Press `r` and wait for revision 1, then `q` for exit code 0. Record the interpreter, adapter version, terminal and any exception. A synthetic wakeup-pair check alone cannot establish a Windows result.

## What the prototypes exercise

| Adapter | Distribution, license and Python metadata | Role and limits |
| --- | --- | --- |
| `plain` | CPython 3.14/3.15 standard library, PSF | POSIX cbreak and select loop, explicit ANSI repaint. The program owns resize polling, editing and cleanup. |
| `keys` | [Blessed 1.53.0](https://pypi.org/project/blessed/1.53.0/), MIT, Python >=3.9 | Lightweight key decoder and terminal modes. Provides a line editor but leaves frame scheduling to the caller. Its jinxed dependency carries MPL 2.0 and ncurses notices. |
| `prompt` | [prompt_toolkit 3.0.53](https://pypi.org/project/prompt_toolkit/3.0.53/), BSD-3-Clause, Python >=3.10 and [Rich 15.0.0](https://pypi.org/project/rich/15.0.0/), MIT, Python >=3.9 | prompt_toolkit owns full-screen input and invalidation and can edit lines. Rich lays out text. Neither completion nor persistent history enters the test. |
| `textual` | [Textual 8.2.8](https://pypi.org/project/textual/8.2.8/), MIT, Python >=3.9 and <4 | One static widget, event loop, timers and resize events. Focus management and editable widgets require a larger example. |

The linked releases date from November, July, April and June 2026 respectively. Blessed advertises Python 3.15 in its classifiers. The other three list through 3.14. Both tested interpreters ran every candidate. Local success cannot establish future upstream support.

The [prototype](prototype.py) exposes one synthetic portfolio, AAA depth, open orders, two posted deals and a SHA-256 digest of the in-memory JSON export. The [observer](replay.py) compares literal expected rows, including the digest, independently of application output construction. The [portable tests](test_prototype.py) check the [posted-deals control](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/254) of a −100 RUB purchase and −1 RUB fee, one operation. No trade or report is dispatched.

The observer cycles `d o h e p` five times, keeps an `x` draft through selection and 80×24 → 120×32 → 80×24, and cancels a 250 ms update. After another 350 ms, `b` must report a blocked command at the old, stale revision. A second refresh advances the bid from 99 to 100 and clears the stale flag. The observer requires a clean quit and identical terminal modes. The session coalesces pending refreshes into one deadline. Cancellation covers scheduled work only.

## Linux observations

The measured scripts have Git blob IDs `7d7d898ff6234acd6f34c812927e130ca6ae105b` and `102a2684b33ed6fa7e631b5145f88bc398fcccc7` for the prototype and observer respectively. Linux x86-64, CPython 3.14.10 and 3.15.2, uv 0.13.13, `TERM=xterm-256color`, `NO_COLOR=1`. Eight rounds rotated the first adapter. All 64 sessions matched the expected frames.

| Python | Adapter | Added bytes | First prompt ms | Paint p50 ms | Paint p95 ms | Peak MiB | Cancel ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 3.14 | plain | 0 | 53.0 | 0.72 | 1.23 | 18.2 | 0.77 |
| 3.14 | keys | 4,609,467 | 290.3 | 0.79 | 1.40 | 45.9 | 0.90 |
| 3.14 | prompt | 11,304,813 | 525.5 | 1.52 | 3.58 | 46.4 | 1.55 |
| 3.14 | textual | 10,110,738 | 565.3 | 16.66 | 18.68 | 42.7 | 15.26 |
| 3.15 | plain | 0 | 47.0 | 0.71 | 1.06 | 19.4 | 0.72 |
| 3.15 | keys | 4,609,467 | 297.3 | 0.77 | 1.33 | 46.9 | 0.75 |
| 3.15 | prompt | 11,304,813 | 387.3 | 1.68 | 4.64 | 39.3 | 1.52 |
| 3.15 | textual | 10,110,738 | 524.5 | 16.77 | 18.52 | 42.9 | 14.99 |

Added bytes sum installed manifest entries including transitive dependencies, excluding bytecode and the common wheel. First prompt measures process launch through a complete decoded screen with `key>`. Processes start fresh with bytecode writes disabled. OS caches remain warm. Prompt and cancellation times are medians. Paint covers key write through screen verification, including PTY and emulator overhead, with 200 samples per row and nearest-rank p95. Peak is the largest child VmHWM before quit. These are shared-host observations. For example, 3.14 prompt_toolkit cold starts spanned 466–784 ms. Do not set budgets from this run.

With `NO_COLOR`, Blessed suppressed cursor movement as well as color, so the prototype supplies a monochrome clear sequence. Textual needed the geometry carried by the resize event. The separate `TERM=dumb` line fallback passed depth, denial, empty input and quit on both interpreters without escape codes. Keyboard-only ASCII labels expose scope, access and staleness without relying on color. Real displays, screen readers, mixed-width text, Windows ConPTY, macOS, interrupted I/O and sustained update streams remain unverified.
