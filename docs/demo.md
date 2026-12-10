# Ghost Paper demo screens

Run from the repository root and open <http://127.0.0.1:8090>.

```sh
uv run python -m ghostpaper.demo
```

With dependencies installed, `uv run --offline python -m ghostpaper.demo` also works offline. The server binds to loopback by default. Use `--host` and `--port` to change the bind address. With no data directory configured, startup runs the proof pipeline in a temporary directory. The pages use local CSS and work without JavaScript. The fairness table is available in installs without matplotlib.

## What each screen proves

- **Overview** follows the proof chain and links directly to the release, upload, attribution, fairness and checkpoint results.
- **Release** shows which trustees and time-service holders supplied shares, and what happens when either group falls short. The complete share message fits within the 200-byte profile budget, and the 17-word release code opens the sealed paper after decoding.
- **Exam** shows one candidate’s shuffled terminal view and the hub’s 108-byte signed close record. The board accepts the original upload. Select **Show edited upload** to highlight the Merkle root mismatch after one answer changed, even though the edited sheet has a valid terminal signature.
- **Attribution** shows the paper that fits a simulated single-paper sample, its confidence, alternatives and question-level evidence. The unrelated sample returns “no reliable match.” The answer-key sample is checked separately against the standard paper keys.
- **Fairness** shows the spread between the highest and lowest expected paper scores at abilities −1, 0 and +1. Three seeds use normal balancing. A fourth disables balancing and shows what a gate rejection looks like. The demo uses five main papers per seed plus three contingency papers drawn from the [sample question bank](../samples/questions.csv).
- **Log** shows the recorded release and upload events, the latest checkpoint’s size and root, and the verifier’s result. Two internal trustees and one external trustee co-sign the board’s checkpoint.

## Point the demo at a run directory

```sh
GHOSTPAPER_DEMO_DIR=./run-output uv run python -m ghostpaper.demo
uv run python -m ghostpaper.demo --dir ./run-output
```

`--dir` takes precedence. The directory must contain `scenario.json`, the page snapshot written by `ghostpaper.demo.scenario.build_scenario`. Its top-level fields are:

| Field | Expected data |
| --- | --- |
| `release` | Share holders and thresholds per case, payload sizes and limit, and release words |
| `exam` | Shuffled candidate paper, signed close-record hex and length, and both board verification results |
| `attribution` | Question verdicts, attribution results and alternatives, and the answer-key result |
| `fairness` | Gate reports with seed, balancing configuration, ability spreads, limit and failures |
| `log` | Checkpoint size, hex root, signers, verification result, readiness and latest entries |

Issue #10’s end-to-end run will provide the proof outputs for this snapshot. Until that producer is wired up, you can create a synthetic snapshot in the same format.

```sh
uv run python -c 'from pathlib import Path; from ghostpaper.demo.scenario import build_scenario; build_scenario(Path("run-output"))'
```

The app displays the snapshot’s recorded results. Treat the directory as trusted demo input.
