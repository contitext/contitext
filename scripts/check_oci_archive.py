#!/usr/bin/env python3
"""Verify OCI digests, both platforms, wheel identity and attached attestations."""
import argparse
import hashlib
import json
from pathlib import Path
import tarfile


def check(path, *, version, revision, wheel_sha256):
    with tarfile.open(path) as archive:
        members = {member.name: member for member in archive.getmembers()}
        def read(name):
            member = members[name]
            assert member.isfile(), 'expected a regular OCI member'
            return archive.extractfile(member).read()
        def blob(descriptor):
            algorithm, digest = descriptor['digest'].split(':')
            assert algorithm == 'sha256'
            data = read('blobs/sha256/' + digest)
            assert len(data) == descriptor['size'] and hashlib.sha256(data).hexdigest() == digest
            return data
        index = json.loads(read('index.json'))
        assert len(index['manifests']) == 1
        root = index['manifests'][0]
        manifests = json.loads(blob(root))['manifests']
        images = {}
        attestations = {}
        for descriptor in manifests:
            manifest = json.loads(blob(descriptor))
            config = json.loads(blob(manifest['config']))
            platform = descriptor.get('platform', {})
            # Verify every compressed layer without extracting its filesystem.
            for layer in manifest['layers']:
                blob(layer)
            if platform.get('os') == 'linux':
                arch = platform['architecture']
                assert arch not in images and arch in {'amd64', 'arm64'}
                assert config['architecture'] == arch and config['os'] == 'linux'
                labels = config['config']['Labels']
                assert labels['org.opencontainers.image.version'] == version
                assert labels['org.opencontainers.image.revision'] == revision
                assert labels['io.contitext.wheel.sha256'] == wheel_sha256
                assert config['config']['User'] == '10001:10001'
                images[arch] = descriptor['digest']
            else:
                target = descriptor.get('annotations', {}).get('vnd.docker.reference.digest')
                predicates = set()
                for layer in manifest['layers']:
                    statement = json.loads(blob(layer))
                    predicates.add(statement['predicateType'])
                    assert any('sha256:' + item['digest'].get('sha256', '') == target for item in statement['subject'])
                attestations[target] = predicates
        assert set(images) == {'amd64', 'arm64'}
        for digest in images.values():
            predicates = attestations[digest]
            assert 'https://spdx.dev/Document' in predicates
            assert any(value.startswith('https://slsa.dev/provenance/') for value in predicates)
        return {'digest': root['digest'], 'platforms': images, 'version': version,
                'revision': revision, 'wheel_sha256': wheel_sha256}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--version', required=True)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--wheel-sha256', required=True)
    args = parser.parse_args()
    print(json.dumps(check(args.archive, version=args.version, revision=args.revision,
                           wheel_sha256=args.wheel_sha256), sort_keys=True))
