# Hub key release on AWS: recorded run

Real output from 10 December 2026, region `ap-south-1`, two `t8i.small` instances with NitroTPM. How it works and how to repeat it: [os/README.md](../os/README.md#hub-key-release-on-aws).

The same KMS key, the same encrypted device key and the same caller were used for all three cases.

```console
$ uv run python scripts/demo_kms_release.py --state data/release.json
Approved hub accepted the device key
Modified hub denied as expected (AccessDeniedException)
Decrypt without attestation denied as expected (AccessDeniedException)
```

| Case | KMS answer |
|---|---|
| Approved hub image | releases the device key, readable only by that hub, which reports the expected key id |
| Same image with one line added to the hub code | `AccessDeniedException` |
| No attestation document | `AccessDeniedException` |

## Why the modified hub was refused

Both hubs sent a genuine document signed by AWS. The boot measurement in each document equals the value calculated from its image before launch. Only the approved value is in the key policy. The values are SHA-384, shortened here.

```text
hub PCR4 in document 8f71d4380a1c2211b1335a30 | calculated 8f71d4380a1c2211b1335a30 | match True | PCR12 match True
hub-modified PCR4 in document 8d0965ea96e0a433e7ab9fa6 | calculated 8d0965ea96e0a433e7ab9fa6 | match True | PCR12 match True
```

## Clean-up

```console
$ uv run python scripts/nitro_aws.py cleanup
instances remaining (none)
images remaining (none)
snapshots remaining (none)
volumes remaining (none)
security-groups remaining (none)
keys remaining (none)
```

The KMS key is disabled and scheduled for deletion after the 7-day minimum wait.

## What this does not show

- It proves which image booted, not that the running machine was never attacked afterwards.
- Anyone who may change the key policy can weaken the rule. In production a separate administrator must own the key.
- The hub loads the released key, but the unlock step does not use it yet.
