# Inspect terminal timings and resource budgets

Run from the checkout with Python 3.14 or 3.15. The checker uses only the standard library and reads local files. It sets no performance limits. Keep raw samples outside Git.

```bash
python -B -m research.terminal.metrics bench339-Windows-3.15.3.json
python -B -m research.terminal.metrics samples.json --trace session.json --limits limits.json
python -B -m pytest -q --disable-socket research/terminal/test_metrics.py
```

Record one host, Python version, build and workload per invocation. Compare idle and burst runs separately. Save the invocation and raw file locations with the report. SHA-256 digests identify the exact inputs.

## Timing samples

The [component sampler](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/339#issuecomment-7755520871) writes a JSON object of integer nanosecond arrays. Supply all four component series together. Additional measurements may also be analyzed separately.

| Series | Minimum samples | Measurement |
| --- | ---: | --- |
| `cold_process_and_import` | 30 | Process launch through exit after module imports |
| `prefix`, `inline`, `typo` | 1,000 each | Indexed completion, suggestion and spelling correction |
| `first_help` | Exactly 1 | [First help launch](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/338#issuecomment-7755608674) after installation |
| `cold_help`, `first_prompt`, `first_frame` | 30 each | Subsequent fresh CLI processes, first visible prompt and first usable frame |
| `key_to_paint`, `cancellation`, `quote_age`, `resubscription` | 1,000 each | Distinct interactive observations |

The report includes counts, exact median strings, nearest-rank p95 and maxima. A single first launch describes only that observation. Divide nanoseconds by 1,000,000 for milliseconds.

## Optional session trace

Supply an ordered JSON array with one snapshot after each action. Each row has the same fields as this synthetic example.

```json
{"action":"sample","elapsed_ns":1000000,"cpu_ns":10000,"rss_bytes":1048576,"handles":8,"queue":0,"subscriptions":1,"workers":1,"reads":{"quotes":1}}
```

Begin with `start` and finish with `exit`. Intermediate actions are `sample`, `redraw`, `resize`, `switch`, `disconnect` and `reconnect`. Use cumulative wall time, process CPU time and per-topic read counts from zero. Keep retired topics in the counters and use synthetic topic names. Isolate redraws from scheduled background reads. Any read during a redraw or resize is a violation. Workers, subscriptions and queued items must reach zero on exit.

## Optional limits

Pass a nonempty JSON object of inclusive integer ceilings. For example, a fixture with two views sharing one topic can check `{"peak_subscriptions":1,"total_reads":2}`. Use `typo_p95_ns` or `typo_max_ns` for explicitly approved response targets. Counts of timing samples and median strings cannot serve as ceilings. Unknown or absent metrics invalidate the check.

Exit 0 means no observed violation within the supplied scope, 1 means a violation, and 2 means invalid inputs. Sampled resource peaks cannot establish behavior between observations. A virtual replay cannot certify a sustained eight-hour run.
