# Multicloud continuity: two readers, one failover

[Portfolio](https://github.com/wackymartinez07-cmd/cloud-sre-index) · [Runbook](runbook.md) · [Drill](src/drill.py) · [Tests](tests/test_continuity.py) · [Recorded checks](https://github.com/wackymartinez07-cmd/cloud-sre-index/blob/main/verification.json)

Release `r18` has reached Amazon S3, but replication to Azure Blob stalls. The publisher catches up and verifies both copies of `r18`, then stops just before it can announce the release. Now S3 stops answering. **Which configuration should a reader serve?**

Both readers must stay on **`r17`**, the last acknowledged release. They follow `control.json` in Google Cloud Storage. That object names the release they may serve, its SHA-256 digest, the active store and an epoch. If they cannot read it, they return 503 rather than guess.

![The witness moves from aws/1 to azure/2 and back to aws/3. One writer wins the conditional update and the other receives HTTP 412.](architecture/run.png)

## Run locally

Use Linux x86-64, Python 3.11+, rootless Podman with user namespaces and delegated cgroup v2, GNU `patch`, and access to public dependencies. You need read access to both repositories, but no cloud account or existing cluster. The first setup compiles the [local Floci GCP build](https://github.com/wackymartinez07-cmd/cloud-sre-index/blob/main/blockers.md) in a container. Start in an empty parent directory:

```sh
git clone https://github.com/wackymartinez07-cmd/cloud-sre-index.git
git clone https://github.com/wackymartinez07-cmd/multicloud-continuity.git
cd cloud-sre-index
./lab prepare multicloud-continuity
./lab demo multicloud-continuity
./lab verify multicloud-continuity
```

Already have the [operator](https://github.com/wackymartinez07-cmd/cloud-sre-index#requirements)? Clone only the missing repository alongside it. Run one cluster drill at a time. Each `demo` or `verify` creates a fresh kind cluster, checks network isolation and removes the cluster at the end. The screenshot shows selected events from a local demo.

## Follow the acknowledged release

| Witness | What happens | Reader decision |
|---|---|---|
| `aws/1` | Both stores contain verified copies of `r17`. Only S3 has `r18`. | Stay on `r17`. Replication lag must not advance the pointer. |
| `aws/1` | Both stores now have `r18`, but the publisher has not committed it. The standby copy of `r17` fails its checksum. | Refuse promotion. Restore and verify the acknowledged replica first. |
| `azure/2` | Two readers each count three failures of the same active generation. | Verify the standby, then race a conditional update. One succeeds; the other gets 412 and reads the winner’s choice. |
| `aws/3` | An operator requests failback with the current Azure epoch. | Restore the missing S3 copy, verify the bytes and move the pointer conditionally. |

The [fixture](fixtures/releases.json) makes an accidental upgrade easy to spot: `r17` uses a batch size of 4, while `r18` uses 8. Check that both [readers](src/reader.py) agree after the race and after restart. A delayed writer must not undo the promotion. The [controller](src/controller.py) only acknowledges a release once both copies and the witness agree.

**Why not fail back automatically?** A reachable S3 endpoint says nothing about the contents of the object. A corrupt existing object needs investigation, not a blind overwrite. The [runbook](runbook.md) describes when to stop.

## Local architecture

One disposable environment runs all three emulators. OpenTofu creates the [AWS and GCP resources](infra/main.tf) and the [Azure deployment](infra/azure.tf). The application owns the object contents, the Blob container and the promotion protocol. The drill deletes an object and corrupts a copy. It does not disconnect a cloud region.

![Readers use a Cloud Storage witness to choose a verified S3 or Azure Blob release.](architecture/local.svg)

[OpenTofu](infra/main.tf) · [Crossplane composition](platform/composition.yaml) · [Diagram source](architecture/local.architecture.json) · [Interactive HTML](architecture/local.html)

## Production design — not deployed

An ordinary read needs a witness lookup and an object fetch. A write waits for two verified copies and a conditional update. That adds cross-cloud traffic and write latency. The witness is a shared dependency: losing it stops both read paths, even when the bytes are still available. The zero-loss objective applies only to acknowledged releases.

<details>
<summary>View the production architecture</summary>

![Independent serving paths share an authoritative release pointer and verify replicated objects.](architecture/production.svg)

[Diagram source](architecture/production.architecture.json) · [Interactive HTML](architecture/production.html)

</details>

Open the HTML files from the local checkout. The [runbook](runbook.md) covers escalation, recovery targets and the risks that remain.
