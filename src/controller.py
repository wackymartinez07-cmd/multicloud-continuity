"""A GCS generation, not a local file or an object listing, selects the release."""
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from urllib.parse import urlencode

from azure.core.exceptions import AzureError, ResourceExistsError
from botocore.exceptions import BotoCoreError, ClientError

from sandbox import GATES, aws, output, request, storage


class Unavailable(Exception):
    pass


class Conflict(Exception):
    pass


class Corrupt(Unavailable):
    pass


def encode(config):
    return json.dumps(config, sort_keys=True, separators=(',', ':')).encode()


def digest(data):
    return sha256(data).hexdigest()


@dataclass(frozen=True)
class Pointer:
    epoch: int
    active: str
    release_id: str
    sha256: str

    def __post_init__(self):
        if (type(self.epoch) is not int or self.epoch < 1 or self.active not in ('aws', 'azure')
                or not re.fullmatch('[a-z0-9-]{1,64}', self.release_id)
                or not re.fullmatch('[0-9a-f]{64}', self.sha256)):
            raise ValueError('invalid witness')

    def switch(self, target):
        return Pointer(self.epoch + 1, target, self.release_id, self.sha256)


class Controller:
    def __init__(self):
        self.bucket = output('origin')
        self.witness = output('witness')
        self.s3 = aws('s3', endpoint=GATES['aws'])
        self.replica = storage('blob', endpoint=GATES['azure']).get_container_client('replica')
        self.failing_generation = None
        self.failures = 0

    def observe(self, *, initialize=False):
        url = f"{GATES['gcp']}/storage/v1/b/{self.witness}/o/control.json?alt=media"
        try:
            status, body, headers = request('GET', url)
            if initialize and status == 404:
                return None, 0
            if status != 200:
                raise Unavailable('witness')
            # Body and version must belong to the same GET, even during a switch.
            generation = int(headers['x-goog-generation'])
            if generation <= 0:
                raise Unavailable('witness')
            return Pointer(**json.loads(body)), generation
        except (OSError, KeyError, ValueError, TypeError) as exc:
            raise Unavailable('witness') from exc

    def commit(self, pointer, generation):
        params = urlencode({'uploadType': 'media', 'name': 'control.json', 'ifGenerationMatch': generation})
        url = f"{GATES['gcp']}/upload/storage/v1/b/{self.witness}/o?{params}"
        try:
            status, _, _ = request('POST', url, encode(vars(pointer)), {'Content-Type': 'application/json'})
        except OSError as exc:
            raise Unavailable('witness') from exc
        if status == 412:
            raise Conflict('generation')
        if status not in (200, 201):
            raise Unavailable('witness')

    def verified(self, backend, key):
        try:
            if backend == 'aws':
                stream = self.s3.get_object(Bucket=self.bucket, Key=key)['Body']
                try:
                    data = stream.read()
                finally:
                    stream.close()
            else:
                data = self.replica.download_blob(key).readall()
        except (ClientError, BotoCoreError, AzureError, OSError) as exc:
            raise Unavailable(backend) from exc
        if digest(data) != key:
            raise Corrupt(backend)
        return data

    def origin(self, key, data):
        try:
            self.s3.put_object(Bucket=self.bucket, Key=key, Body=data, IfNoneMatch='*')
        except ClientError as exc:
            if exc.response['ResponseMetadata']['HTTPStatusCode'] != 412:
                raise Unavailable('aws') from exc
        except (BotoCoreError, OSError) as exc:
            raise Unavailable('aws') from exc
        return self.verified('aws', key)

    def stage(self, release):
        previous, generation = self.observe(initialize=True)
        data = encode(release['config'])
        key = digest(data)
        if previous and previous.active != 'aws':
            raise Unavailable('failover in progress')
        if previous and previous.release_id == release['release_id'] and previous.sha256 != key:
            raise Conflict('release_id')
        candidate = Pointer(previous.epoch if previous else 1, 'aws', release['release_id'], key)
        verified = self.origin(key, data)
        try:
            self.replica.upload_blob(key, verified, overwrite=False)
        except ResourceExistsError:
            pass  # Only the verified read below can turn a duplicate into success.
        except (AzureError, OSError) as exc:
            raise Unavailable('azure') from exc
        self.verified('azure', key)
        return candidate, generation

    def publish(self, release):
        candidate, generation = self.stage(release)
        self.commit(candidate, generation)
        return candidate

    def current(self):
        try:
            pointer, generation = self.observe()
        except Unavailable:
            self.failures = 0
            raise
        if self.failing_generation != generation:
            self.failing_generation = generation
            self.failures = 0
        try:
            data = self.verified(pointer.active, pointer.sha256)
        except Unavailable as exc:
            if pointer.active != 'aws':
                raise
            self.failures += 1
            if self.failures < 3:
                raise
            data = self.verified('azure', pointer.sha256)
            promoted = pointer.switch('azure')
            try:
                self.commit(promoted, generation)
            except Conflict:
                winner, _ = self.observe()
                data = self.verified(winner.active, winner.sha256)
                return winner, data, 'followed', isinstance(exc, Corrupt)
            return promoted, data, 'promoted', isinstance(exc, Corrupt)
        self.failures = 0
        return pointer, data, 'read', False

    def failback(self, *, operator_epoch):
        pointer, generation = self.observe()
        if pointer.active != 'azure' or operator_epoch != pointer.epoch:
            raise Conflict('operator_epoch')
        data = self.verified('azure', pointer.sha256)
        self.origin(pointer.sha256, data)
        restored = pointer.switch('aws')
        self.commit(restored, generation)
        return restored
