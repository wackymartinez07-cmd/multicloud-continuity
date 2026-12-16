import hashlib
import json
import os
from pathlib import Path

from sandbox import GCP, WORK, api, aws, output, request, storage
from src import drill


def test_service_after_drill():
    phase = os.environ['LAB_PHASE']
    result = {'healthy': drill.healthy, 'incident': drill.incident}[phase]()
    initial, candidate = json.loads(Path('fixtures/releases.json').read_text())
    def packet(release):
        return json.dumps(release['config'], sort_keys=True, separators=(',', ':')).encode()
    expected = packet(initial)
    key = hashlib.sha256(expected).hexdigest()
    epoch = 1 if phase == 'healthy' else 3
    control = f"{GCP}/storage/v1/b/{output('witness')}/o/control.json"
    metadata = api('GET', control)
    status, body, headers = request('GET', control + '?alt=media')
    assert status == 200 and str(metadata['generation']) == headers['x-goog-generation']
    assert json.loads(body) == {'epoch': epoch, 'active': 'aws', 'release_id': initial['release_id'], 'sha256': key}
    s3 = aws('s3')
    bucket = output('origin')
    replica = storage('blob').get_container_client('replica')
    assert s3.get_object(Bucket=bucket, Key=key)['Body'].read() == expected
    assert replica.download_blob(key).readall() == expected
    health, raw, _ = request('GET', 'http://127.0.0.1:8080/healthz')
    assert (health, raw) == (200, b'ok\n')
    code, raw, _ = request('GET', 'http://127.0.0.1:8080/metrics')
    assert code == 200
    counters = {name: int(value) for name, value in (line.split() for line in raw.decode().splitlines())}
    assert counters == {'continuity_epoch': epoch, 'continuity_promotions_total': int(epoch == 3),
                        'continuity_checksum_failures_total': 2 if epoch == 3 else 0}
    events = [json.loads(line) for line in (WORK / 'events.jsonl').read_text().splitlines()]
    assert events[0]['sha256'] == key and events[0]['replicated_bytes'] == len(expected)
    assert events[0]['witness_reads_per_request'] == 1
    if phase == 'incident':
        assert [event['outcome'] for event in events if event['phase'] in ('acknowledge', 'promotion', 'manual-failback')] == ['aws/1', 'azure/2', 'aws/3']
        assert events[-1]['lost_committed_releases'] == result['lost'] == 0
        assert next(e for e in events if e['phase'] == 'promotion')['recovery_ms'] == result['recovery_ms'] > 0
        assert len(set(result['generations'])) == 3
        assert result['generations'][-1] == int(metadata['generation'])
        assert result['writes'] in ([200, 412], [201, 412])
        assert sum(h['x-outcome'] == 'corrupt' for h in result['readings']) == 2
        assert sum(h['x-outcome'] == 'followed' for h in result['readings']) == 1
        uncommitted = hashlib.sha256(packet(candidate)).hexdigest()
        assert uncommitted != key
        assert s3.get_object(Bucket=bucket, Key=uncommitted)['Body'].read() == packet(candidate)
        assert replica.download_blob(uncommitted).readall() == packet(candidate)
