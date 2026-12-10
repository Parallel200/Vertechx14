# Run a centre hub

One computer per centre runs the hub. It needs only its own folder from
[`python -m ghostpaper.setup`](formats.md#exam-folder), and no network until the answers are sent.

```sh
uv run python -m ghostpaper.hub --centre exam/centres/C042 --board https://board.example
```

This starts two servers:

- **Terminals** use TLS on port 8001. Add `--host 0.0.0.0` so that exam PCs on the centre's network can connect.
- **The operator** uses `http://127.0.0.1:8003`. This page opens only on the hub itself.

Without `--board`, the hub sends answers to `http://127.0.0.1:8000`. Any other computer needs an `https` address.

| Step | On the page | As a command in a second shell |
|---|---|---|
| Unlock | Paste the release message (hex or base64) or type the 17 words. Each officer types a PIN | `python -m ghostpaper.hub unlock` asks for the same three |
| Start | Press Start. Approved terminals can now fetch the paper | `python -m ghostpaper.hub start` |
| Close | Press Close. No more answers are stored, and the hub signs the close record | `python -m ghostpaper.hub close` |
| Send | Press Send. The page shows the board's reply. It is safe to send again | `python -m ghostpaper.hub send` |

`python -m ghostpaper.hub status` shows the current step and how many candidates have submitted.

Start a candidate's screen with that candidate's key, then open `http://127.0.0.1:8002` on the terminal:

```sh
uv run python -B -X pycache_prefix=/nonexistent -m ghostpaper.terminal.exam --hub 127.0.0.1:8001 \
  --id C042-001 --key exam/terminals/C042/C042-001.key --ca exam/centres/C042/tls/board-ca.pem
```

## If something goes wrong

- **A PIN is wrong.** From the third wrong attempt in a row the hub waits before the next one: 5 seconds, doubling
  to at most 60. Restarting does not reset the wait. Attempts are recorded in `audit.jsonl` in the centre folder.
- **The hub restarts during the exam.** Start it again, unlock with the same release and press Start. Submitted
  answers are kept and each candidate sees the same question order.
- **The board cannot be reached.** The signed record and answers stay in `upload.json` in the centre folder.
- **The centre needs the reserve paper.** Unlock with the contingency release before starting. The hub picks the
  reserve package by itself.

## Limits

- Setup creates all keys, so run it on an offline machine. Give each candidate key only to its own exam PC,
  then delete the key from the setup machine.
- The app checks the PINs. They are not part of the encryption key, so a stolen hub folder together with the
  release opens that centre's paper. The wait after wrong PINs is also a check in the app, and someone who can
  edit the centre folder can reset it.
- The operator page has no login. Anyone using the hub computer can start, close or send.
- The open paper stays in memory, but the answers and `upload.json` are stored unencrypted in the centre folder.
- The hub does not check the start time. The time services do, before they release their shares.
