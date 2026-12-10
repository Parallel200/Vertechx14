# Ghost Paper

Secure, resilient and traceable examination paper system: per-centre balanced papers, dual-quorum time-bound release that works offline, verifiable assignments, and leak attribution with uncertainty.

## Quick start

```bash
uv sync                 # Python 3.12 + dependencies
uv run pytest           # tests
scripts/e2e.sh          # the whole exam loop with the network off (Linux, no root needed)
uv run uvicorn ghostpaper.board.app:app --port 8000   # board (exam authority)
uv run python -m ghostpaper.sealing.tls os/tls
uv run uvicorn ghostpaper.hub.app:app --port 8001 \
  --ssl-certfile os/tls/hub.pem --ssl-keyfile os/tls/hub.key
```

The terminal uses the board CA to verify the hub. For a local run, pass `--ca os/tls/board-ca.pem`.

## Layout

| Path | What lives there |
|---|---|
| `profiles/` | Exam profiles: every fixed condition (centres, bank, paper rules, release thresholds, payload limit) |
| `ghostpaper/profile.py` | Loads and validates a profile |
| `ghostpaper/bank/` | Synthetic question bank |
| `ghostpaper/generator/` | Per-centre paper generation and the fairness gate |
| `ghostpaper/integrity/` | Merkle trees, assignment commitment, transparency log, upload checks |
| `ghostpaper/sealing/` | Package encryption, signed manifests, hub device keys |
| `ghostpaper/release/` | Dual-quorum release, offline payload formats, hub unlock |
| `ghostpaper/attribution/` | Leak matching, confidence/abstention, leak simulator |
| `ghostpaper/board/` | Board web app (exam authority side) |
| `ghostpaper/hub/` | Hub web app (centre side); never imports board code |
| `ghostpaper/terminal/` | Exam terminal: answers the hub's integrity challenge, shows the paper and signs the final sheet |
| `deploy/` | Docker Compose and Terraform |
| `os/` | Terminal OS image |
| `docs/` | Data formats, architecture notes and [benchmark results](docs/benchmark.md) |
| `scripts/` | Demo and benchmark scripts |

Architecture, threat model and limits: to be completed (#19).

## Credits

- `ghostpaper/release/wordlist.txt`: BIP39 English word list, from trezor/python-mnemonic (MIT licence).
