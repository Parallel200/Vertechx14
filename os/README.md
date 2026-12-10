# Terminal OS

Minimal verified terminal image built with mkosi (see #16). The image is not built yet; the file check below is what runs today.

## Terminal file check

The hub serves a paper only to a terminal that proves it runs the approved client:

1. The board hashes every file of the terminal client and signs the list (the approved manifest).
2. The hub sends a registered terminal a fresh 32-byte challenge. It works once and expires after 60 seconds.
3. The terminal hashes its own files and signs the challenge together with that measurement, using its registered key.
4. The hub checks the challenge, the signature and the measurement, and refuses the paper if any of them is wrong.

Demo, with a real hub and separate terminal processes on localhost:

```bash
uv run python scripts/demo_terminal_check.py
```

It shows an unmodified terminal receiving the paper, then three refusals: one changed byte, a replayed answer and an unregistered key.

**Limit:** the terminal reports its own measurement. This catches changed or added client files, but not an attacker who controls the terminal and its key and rewrites the client to report the approved value. Closing that gap needs a verified boot measured by a TPM, which is the purpose of the image.
