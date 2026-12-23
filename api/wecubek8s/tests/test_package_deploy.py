import os
import subprocess
import sys
from types import SimpleNamespace as Model

import pytest

from test_statefulset_pod_failures import plugin_api


def pvc(name, mode='ReadWriteOnce'):
    return Model(metadata=Model(name=name, uid='uid-' + name, deletion_timestamp=None),
                 spec=Model(access_modes=[mode]))


def pod_on(node, claim_name):
    return Model(
        metadata=Model(name='pod-' + claim_name),
        status=Model(phase='Running'),
        spec=Model(node_name=node, volumes=[Model(persistent_volume_claim=Model(claim_name=claim_name))]),
    )


def statefulset(name, templates, replicas, start=0):
    return Model(metadata=Model(name=name), spec=Model(
        replicas=replicas, ordinals=Model(start=start),
        volume_claim_templates=[Model(metadata=Model(name=template)) for template in templates]))


class ClusterClient:
    def __init__(self):
        self.pvcs = {}
        self.statefulsets = []
        self.pods = []
        self.manifests = {}
        self.failed = set()

    def ensure_namespace(self, namespace):
        assert namespace == 'test'

    def get_pvc(self, name, namespace):
        return self.pvcs.get(name)

    def list_pvc(self, namespace):
        return Model(items=list(self.pvcs.values()))

    def list_statefulset(self, namespace):
        return Model(items=self.statefulsets)

    def list_pod(self, namespace, label_selector=None):
        return Model(items=self.pods if label_selector is None else [])

    def create_job(self, namespace, manifest):
        claim = manifest['spec']['template']['spec']['volumes'][0]['persistentVolumeClaim']['claimName']
        self.manifests[claim] = manifest
        return Model(metadata=Model(uid='job-' + manifest['metadata']['name']))

    def get_job(self, name, namespace):
        for claim, manifest in self.manifests.items():
            if manifest['metadata']['name'] == name:
                condition = Model(type='Failed' if claim in self.failed else 'Complete', status='True')
                return Model(metadata=Model(uid='job-' + name), status=Model(conditions=[condition]))
        return None


@pytest.fixture
def package_deploy(monkeypatch):
    class K8sCallError(plugin_api.exceptions.PluginError):
        def __init__(self, cluster, msg):
            super().__init__(message=msg)

    monkeypatch.setattr(plugin_api.exceptions, 'K8sCallError', K8sCallError, raising=False)
    monkeypatch.setattr(plugin_api.const.Tag, 'PVC_ID_TAG', 'wecube-pvc-id', raising=False)
    monkeypatch.setattr(plugin_api.CONF, 'wecube', Model(base_url='https://wecube.example.test'), raising=False)
    wecube = Model(WeCubeClient=lambda *args: Model(login_subsystem=lambda **kwargs: 'test-token'))
    monkeypatch.setattr(sys.modules['wecubek8s.common'], 'wecube', wecube, raising=False)
    client = ClusterClient()
    deploy = plugin_api.PackageDeploy()
    cluster = {'api_server': 'https://cluster.example.test'}
    monkeypatch.setattr(deploy, '_get_k8s_client', lambda data: (client, cluster))
    data = {
        'namespace': 'test', 'correlation_id': 'release-1', 'pvc_name': 'shared-0',
        'package_url': 'https://packages.example.test/rules.tar.gz?key=path/part', 'target_path': 'rules',
    }
    return deploy, client, cluster, data


def test_shared_pvc_keeps_one_job_and_existing_job_name(package_deploy):
    deploy, client, _, data = package_deploy
    name = data['pvc_name']
    client.pvcs[name] = pvc(name, 'ReadWriteMany')
    client.pods = [pod_on('node-a', name), pod_on('node-b', name)]

    result = deploy.apply(data)

    assert list(client.manifests) == [name]
    assert result['job_name'] == result['job_names'] == deploy._build_job_name(data['correlation_id'])
    assert result['pvc_names'] == name
    assert 'affinity' not in client.manifests[name]['spec']['template']['spec']


def configure_statefulset(client, data):
    data['pvc_name'] = 'rule-data-engine-sts-4'
    client.statefulsets = [statefulset('engine-sts', ['rule-data', 'logs'], 2, start=3)]
    names = ['rule-data-engine-sts-3', 'rule-data-engine-sts-4']
    client.pvcs = {name: pvc(name) for name in names + ['rule-data-engine-sts-5', 'logs-engine-sts-4']}
    client.pods = [pod_on('node-a', names[0]), pod_on('node-b', names[1])]
    return names


def test_statefulset_fans_out_to_current_claims_of_one_template(package_deploy):
    deploy, client, _, data = package_deploy
    names = configure_statefulset(client, data)

    result = deploy.apply(data)

    assert list(client.manifests) == names
    assert result['pvc_names'].split(',') == names
    job_names = result['job_names'].split(',')
    assert len(set(job_names)) == 2
    assert result['job_name'] == job_names[1]
    for name, node in zip(names, ['node-a', 'node-b']):
        spec = client.manifests[name]['spec']['template']['spec']
        terms = spec['affinity']['nodeAffinity']['requiredDuringSchedulingIgnoredDuringExecution']['nodeSelectorTerms']
        assert terms == [{'matchFields': [{'key': 'metadata.name', 'operator': 'In', 'values': [node]}]}]
        assert spec['volumes'][0]['persistentVolumeClaim']['claimName'] == name


def test_missing_sibling_stops_before_creating_jobs(package_deploy):
    deploy, client, _, data = package_deploy
    names = configure_statefulset(client, data)
    del client.pvcs[names[0]]

    with pytest.raises(plugin_api.exceptions.ValidationError, match=names[0]):
        deploy.apply(data)

    assert not client.manifests


def test_busy_read_write_once_pod_stops_before_creating_jobs(package_deploy):
    deploy, client, _, data = package_deploy
    names = configure_statefulset(client, data)
    client.pvcs[names[1]] = pvc(names[1], 'ReadWriteOncePod')

    with pytest.raises(plugin_api.exceptions.ValidationError, match='ReadWriteOncePod PVC ' + names[1]):
        deploy.apply(data)

    assert not client.manifests


def test_partial_failure_identifies_successful_and_failed_claims(package_deploy):
    deploy, client, _, data = package_deploy
    names = configure_statefulset(client, data)
    client.failed.add(names[1])

    with pytest.raises(plugin_api.exceptions.K8sCallError) as error:
        deploy.apply(data)

    assert 'Succeeded PVCs: ' + names[0] in str(error.value)
    assert 'Failures: ' + names[1] in str(error.value)
    assert ': Failed.' in str(error.value)


@pytest.mark.parametrize('wget_exit', [0, 1])
@pytest.mark.parametrize('presigned', [False, True])
def test_download_only_replaces_existing_package_after_success(package_deploy, tmp_path, wget_exit, presigned):
    deploy, client, cluster, data = package_deploy
    if presigned:
        data['package_url'] += '&X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=fixture'
    manifest, _ = deploy.to_resource(data, client, cluster)
    job = manifest['spec']['template']['spec']['containers'][0]
    root = tmp_path / 'pvc'
    rules = root / 'rules'
    rules.mkdir(parents=True)
    package = rules / 'rules.tar.gz'
    package.write_text('previous package')
    wget = tmp_path / 'wget'
    wget.write_text(
        '#!/bin/sh\n'
        'if [ "$PRESIGNED" = yes ]; then\n'
        '  test "$1" = -O || exit 2\n'
        'else\n'
        '  test "$1" = "--header=Authorization: Bearer test-token" || exit 2\n'
        '  shift\n'
        'fi\n'
        'printf "new package" > "$2"\n'
        'exit %d\n' % wget_exit)
    wget.chmod(0o755)

    env = {**os.environ, **{item['name']: item['value'] for item in job['env']},
           'PATH': str(tmp_path) + os.pathsep + os.environ['PATH'], 'EXTRACT_DIR': str(rules),
           'PRESIGNED': 'yes' if presigned else 'no'}
    command = job['args'][0].replace('/mnt/pvc/', str(root) + '/')
    result = subprocess.run(['/bin/sh', '-c', command], env=env, capture_output=True, text=True)

    assert result.returncode == wget_exit, result.stderr
    assert not list(rules.glob('.package-download.*'))
    if wget_exit == 0:
        assert package.read_text() == 'new package'
        backup, = rules.glob('bak_*/rules.tar.gz')
        assert backup.read_text() == 'previous package'
    else:
        assert package.read_text() == 'previous package'
        assert not list(rules.glob('bak_*'))
