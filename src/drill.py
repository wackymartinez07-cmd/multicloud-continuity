import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from azure.core.exceptions import ResourceNotFoundError

from sandbox import GCP, aws, check, event, metrics, output, poll, request, storage
from src.controller import Conflict, Controller, Unavailable, digest, encode
from src.gates import gates

PRIMARY, NEXT = json.loads((Path(__file__).parents[1] / 'fixtures/releases.json').read_text())
GOOD = encode(PRIMARY['config'])
KEY = digest(GOOD)


def witness_url():
    return f"{GCP}/storage/v1/b/{output('witness')}/o/control.json"


def evidence():
    status, data, headers = request('GET', witness_url() + '?alt=media')
    check(status == 200, 'no witness in GCS')
    return json.loads(data), int(headers['x-goog-generation'])


@contextmanager
def reader(port=8200):
    child = subprocess.Popen([sys.executable, '-m', 'src.reader', str(port)])
    url = f'http://127.0.0.1:{port}'
    def ready():
        check(child.poll() is None, 'reader exited before readiness')
        try:
            return request('GET', url + '/ready', timeout=1)[0] == 204
        except OSError:
            return False
    try:
        poll(ready)
        yield url + '/current'
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=5)


def read(url, expected):
    status, data, headers = request('GET', url, timeout=18)
    if expected is None:
        check(status == 503 and not data, 'an unverified read succeeded')
    else:
        check(status == 200 and digest(data) == KEY and data == GOOD, 'wrong release or checksum')
        check((headers['x-active'], int(headers['x-epoch'])) == expected, 'wrong authority')
    return headers, time.monotonic()


def refused(operation, exception, reason):
    try:
        operation()
    except exception as exc:
        check(str(exc) == reason, f'unexpected refusal: {exc}')
        return
    raise AssertionError(f'{reason} was not rejected')


def report(readings, epoch):
    values = {'continuity_epoch': epoch,
              'continuity_promotions_total': sum(h['x-outcome'] == 'promoted' for h in readings),
              'continuity_checksum_failures_total': sum(int(h['x-checksum-failures']) for h in readings)}
    metrics(values)
    return values


def healthy():
    started = time.monotonic()
    storage('blob').create_container('replica')
    with gates() as gate, reader() as url:
        publisher = Controller()
        check(request('GET', witness_url())[0] == 404, 'witness already exists')
        read(url, None)
        committed = publisher.publish(PRIMARY)
        pointer, generation = evidence()
        check(pointer == vars(committed) and generation > 0, 'publication did not reach the witness')
        before = len(gate['gcp'].trace)
        headers, _ = read(url, ('aws', 1))
        check(len(gate['gcp'].trace) == before + 1, 'normal read must make one witness request')
        refused(lambda: publisher.publish(dict(PRIMARY, config=NEXT['config'])), Conflict, 'release_id')
        check(evidence() == (pointer, generation), 'conflict changed the witness')
        report([headers], 1)
        event('acknowledge', 'aws/1', started, replicated_bytes=len(GOOD), witness_reads_per_request=1,
              acknowledged=1, sha256=KEY)
        return pointer


def incident():
    started = time.monotonic()
    original = evidence()
    active, backup = ('aws', 1), ('azure', 2)
    s3, bucket = aws('s3'), output('origin')
    replica = storage('blob').get_container_client('replica')
    readings = []
    def probe(url, expected):
        headers, when = read(url, expected)
        readings.append(headers)
        return when

    with gates() as gate:
        publisher = Controller()
        with reader() as first, reader(8101) as second:
            probe(first, active)
            with gate['azure'].outage():
                refused(lambda: publisher.publish(NEXT), Unavailable, 'azure')
                probe(first, active)
                check(evidence() == original, 'stalled replication became visible')
            event('replication-lag', 'still aws/1', started)
            # Hold this publisher after it has verified both r18 copies, before its CAS.
            pending, old_generation = publisher.stage(NEXT)
            check(old_generation == original[1], 'publisher missed generation 1')
            # Corruption and absence are injected directly, never synthesized by a gate.
            s3.put_object(Bucket=bucket, Key=KEY, Body=b'damaged')
            probe(first, None)
            s3.delete_object(Bucket=bucket, Key=KEY)
            probe(first, None)
            s3.put_object(Bucket=bucket, Key=KEY, Body=GOOD, IfNoneMatch='*')
            probe(first, active)
            replica.upload_blob(KEY, b'damaged', overwrite=True)
            with gate['aws'].outage():
                for _ in range(3):
                    probe(first, None)
                check(evidence() == original, 'corrupt standby took ownership')
            replica.upload_blob(KEY, GOOD, overwrite=True)
            probe(first, active)
            probe(second, active)
            event('standby-check', 'corrupt copy rejected; replica restored', started)

            with gate['aws'].outage():
                detected = probe(first, None)
                probe(first, None)
                probe(second, None)
                probe(second, None)
                check(evidence() == original, 'promoted before three consecutive failures')
                race_start = len(gate['gcp'].trace)
                with gate['gcp'].competing_writes(), ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(pool.map(lambda url: read(url, backup), [first, second]))
                readings.extend(h for h, _ in results)
                recovery_ms = round((min(t for _, t in results) - detected) * 1000, 3)
                trace = gate['gcp'].trace[race_start:]
                writes = sorted(code for method, _, code in trace if method == 'POST')
                check(len(writes) == 2 and writes[0] in (200, 201) and writes[1] == 412, 'no single CAS winner')
                check(sorted(h['x-outcome'] for h, _ in results) == ['followed', 'promoted'], 'loser did not follow')
                check(sum(method == 'GET' for method, _, _ in trace) == 3, 'loser did not read the new witness')
                promoted = evidence()
                check(promoted[0] == dict(original[0], active='azure', epoch=2), 'promotion changed committed bytes')
                event('promotion', 'azure/2', detected, recovery_ms=recovery_ms, conditional_statuses=writes)
                refused(lambda: publisher.publish(NEXT), Unavailable, 'failover in progress')
                refused(lambda: publisher.failback(operator_epoch=2), Unavailable, 'aws')
                probe(first, backup)
                with gate['gcp'].outage():
                    probe(first, None)
                    refused(lambda: publisher.publish(NEXT), Unavailable, 'witness')
                    refused(lambda: publisher.failback(operator_epoch=2), Unavailable, 'witness')
                check(evidence() == promoted, 'lost witness allowed a change')
                # Model loss of primary data. Only explicit failback may repopulate it.
                s3.delete_object(Bucket=bucket, Key=KEY)
                probe(first, backup)
        with reader() as restarted:
            probe(restarted, backup)
            refused(lambda: publisher.commit(pending, old_generation), Conflict, 'generation')
            refused(lambda: publisher.failback(operator_epoch=1), Conflict, 'operator_epoch')
            check(evidence() == promoted, 'a stale writer changed ownership')
            event('restart', 'azure/2; stale writer rejected', started)
            restored = publisher.failback(operator_epoch=2)
            probe(restarted, ('aws', 3))
            final = evidence()
            check(final[0] == vars(restored) and final[1] != promoted[1], 'failback not fenced')
            copies = [publisher.verified(backend, KEY) for backend in ('aws', 'azure')]
            lost = int(final[0]['sha256'] != KEY or any(data != GOOD for data in copies))
            check(lost == 0, 'committed release lost')
            signals = report(readings, final[0]['epoch'])
            event('manual-failback', 'aws/3', started, lost_committed_releases=lost, **signals)
            return {'writes': writes, 'trace': trace, 'recovery_ms': recovery_ms, 'lost': lost,
                    'generations': [original[1], promoted[1], final[1]], 'readings': readings}


def cleanup():
    # Keys are scoped to these two synthetic releases and this run’s resource outputs.
    code = request('DELETE', witness_url())[0]
    check(code in (200, 204, 404), 'witness deletion failed')
    s3 = aws('s3')
    for release in (PRIMARY, NEXT):
        s3.delete_object(Bucket=output('origin'), Key=digest(encode(release['config'])))
    try:
        storage('blob').delete_container('replica')
    except ResourceNotFoundError:
        pass


if __name__ == '__main__':
    {'healthy': healthy, 'incident': incident}[sys.argv[1]]()
