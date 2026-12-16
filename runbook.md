# When the current release stops serving

## Detect

A healthy process can still return HTTP 503 for `GET /current`. `/healthz` checks the local runner, not whether the release is safe to serve. Look for `continuity_checksum_failures_total`, `continuity_epoch` and `continuity_promotions_total` on `/metrics`. A checksum failure means the fetched bytes did not match the committed digest. A promotion changes the active backend without changing the acknowledged release.

## Identify the failing path

1. Read `control.json` and its generation together. Check the release ID, digest, epoch and active backend. If GCS is unavailable or the pointer is invalid, stop publishing and promoting. Do not select the newest object from a listing. Return 503 until the authority is readable.
2. Fetch the exact digest-named object from each backend. Recompute SHA-256. Separate a missing or unreachable object from a checksum failure. An interrupted upload may leave a new object on S3 without changing the committed release.
3. Compare both readers’ results with the pointer. Each counts consecutive failed reads against one generation. Two failures do not authorize a switch. On the third, the reader must verify the Azure bytes and condition the change on the generation it observed. A 412 means someone else wrote first. Re-read the witness and verify that writer’s selected bytes.

## Mitigate and verify

Keep the last committed release on Azure while S3 is down. Block publication during failover. If the standby is absent or fails its hash check, refuse promotion. Recover a verified version from retained data; do not overwrite a valid object or advance the pointer to silence the alert.

Failback requires an operator to supply the current Azure epoch. Read a fresh witness, verify the Azure bytes, copy them back to the missing S3 key and check the S3 digest. Only then condition the change back to AWS on that generation. An existing corrupt object needs separate investigation and authorized recovery; a create-only write must not overwrite it. If the epoch or generation changed, stop and reassess.

Run `./lab verify multicloud-continuity` from the index. For one acknowledged release, compare the SHA-256 in the acknowledgement with both stored copies and the served bytes after `aws/1 → azure/2 → aws/3`. Check for exactly one promotion, no missing committed release and no successful read during witness loss. The reported local recovery interval starts at the first observed primary read failure in the promotion race and ends at the first verified good response. It excludes cluster startup and does not measure DNS convergence.

Escalate to the storage and service owners if neither copy matches, GCS remains unavailable, the two readers disagree after a fresh read, or repeated 412s prevent recovery. Preserve the sequence of epochs, generations and hashes. Never distribute raw storage contents, tokens or local state as incident evidence.

## Production design — not deployed

Run readers independently in AWS and Azure. Route traffic by verified end-to-end read health, not process health alone. Keep a versioned S3 origin, a warm Azure Blob copy and a GCS witness in a separate failure domain. Use workload federation, encrypted links and distinct least-privilege identities. Readers fetch bytes and the witness; publishers stage and verify releases; a separate promoter authorizes ownership changes. Retain known-good versions, reconcile checksums on a schedule and rehearse manual failback.

The targets are 99.9% verified reads per month, a five-minute promotion RTO, and RPO zero for **acknowledged** releases only. Each ordinary request makes one witness read plus one object read. A competing promotion adds a conditional write and the loser must read again. The first synthetic release replicates 47 payload bytes from AWS to Azure. For a release of `B` bytes, replication sends `B` payload bytes plus protocol overhead. Verification reads another `B` bytes from each store. Cross-cloud transfer, retained versions, checks and additional witness lookups cost money. Waiting for two verified copies and a conditional update increases write latency. A GCS outage stops both readers, so adding clouds does not guarantee higher availability.

References: [S3 conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html), [Azure Blob concurrency](https://learn.microsoft.com/en-us/azure/storage/blobs/concurrency-manage), [GCS generation preconditions](https://cloud.google.com/storage/docs/request-preconditions).
