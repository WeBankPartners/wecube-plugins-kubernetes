from copy import deepcopy
import sys
from types import SimpleNamespace

import pytest

from test_statefulset_pod_failures import plugin_api


sidecar = plugin_api.log_sidecar
EXPORTER_IMAGE = 'registry.example.test/monitor/node-exporter:1.0'


class WorkloadClient:
    def __init__(self):
        self.workload = None
        self.services = []
        self.secrets = {}

    def ensure_namespace(self, namespace):
        pass

    def get_deployment(self, name, namespace):
        return self.workload

    get_statefulset = get_deployment

    def create_deployment(self, namespace, body):
        self.body = deepcopy(body)
        spec = self.body['spec']
        self.workload = SimpleNamespace(
            metadata=SimpleNamespace(uid='workload-uid', resource_version='3', name=body['metadata']['name'],
                                     annotations=body['metadata']['annotations']),
            spec=SimpleNamespace(
                template=SimpleNamespace(metadata=SimpleNamespace(**spec['template']['metadata']),
                                         spec=spec['template']['spec']),
                selector=SimpleNamespace(match_labels=spec['selector']['matchLabels']),
                service_name=spec.get('serviceName'), pod_management_policy='OrderedReady',
                volume_claim_templates=spec.get('volumeClaimTemplates'),
            ),
        )
        return self.workload

    create_statefulset = create_deployment

    def replace_deployment(self, name, namespace, body):
        assert body['metadata']['resourceVersion'] == self.workload.metadata.resource_version
        return self.create_deployment(namespace, body)

    replace_statefulset = replace_deployment

    def get_service(self, name, namespace):
        return None

    def create_service(self, namespace, body):
        self.services.append(deepcopy(body))

    def get_secret(self, name, namespace):
        return self.secrets.get((namespace, name))

    def ensure_registry_secret(self, name, namespace, registry, username, password):
        self.secrets[namespace, name] = SimpleNamespace(type='kubernetes.io/dockerconfigjson')


@pytest.fixture(params=[plugin_api.Deployment, plugin_api.StatefulSet])
def apply(request, monkeypatch):
    workload = request.param()
    client = WorkloadClient()
    cluster = {'api_server': 'https://cluster.example.test', 'token': 'test-token', 'private_registry': ''}
    monkeypatch.setattr(plugin_api.db_resource, 'Cluster',
                        lambda: SimpleNamespace(list=lambda filters: [cluster]), raising=False)
    monkeypatch.setattr(plugin_api.k8s, 'AuthToken', lambda *args: None, raising=False)
    monkeypatch.setattr(plugin_api.k8s, 'Client', lambda auth: client, raising=False)
    monkeypatch.setattr(plugin_api.k8s_utils, 'get_token', lambda: None)
    monkeypatch.setattr(plugin_api.CONF, 'log_sidecar_image', EXPORTER_IMAGE, raising=False)
    monkeypatch.setattr(plugin_api.CONF, 'log_sidecar_image_pull_secret', '', raising=False)
    monkeypatch.setattr(plugin_api.CONF, 'elk_address', '', raising=False)
    monkeypatch.setattr(plugin_api.CONF, 'elk_ca_s3_uri', '', raising=False)
    monkeypatch.setattr(plugin_api.CONF, 'elk_ca_sha256', '', raising=False)
    monkeypatch.setattr(plugin_api.CONF, 'elk_username', '', raising=False)
    monkeypatch.setattr(plugin_api.CONF, 'elk_password', '', raising=False)
    monkeypatch.setattr(plugin_api.CONF, 's3_access_key', '', raising=False)
    monkeypatch.setattr(plugin_api.CONF, 's3_secret_key', '', raising=False)
    monkeypatch.setattr(plugin_api.CONF, 'enable_host_path', 'false', raising=False)
    monkeypatch.setattr(workload, '_delete_stuck_pods_blocking_rollout', lambda *args, **kwargs: None)
    monkeypatch.setattr(workload, '_ensure_port_services', lambda *args, **kwargs: [])
    monkeypatch.setattr(workload, '_sync_services_to_cmdb', lambda *args: None)
    monkeypatch.setattr(workload, '_collect_sync_and_mark_pods', lambda *args, **kwargs: ([], ''))
    kubernetes = SimpleNamespace(client=SimpleNamespace(ApiClient=lambda: SimpleNamespace(
        sanitize_for_serialization=deepcopy)))
    monkeypatch.setitem(sys.modules, 'kubernetes', kubernetes)
    data = {
        'cluster': 'test', 'namespace': 'test', 'name': 'sample-app',
        'correlation_id': 'Deployment_ci.1', 'image_name': 'sample-app:1.0', 'image_port': '8080',
        'replicas': '1', 'affinity': '', 'wait_for_ready': 'false',
        'packageUrl': 'https://packages.example.test/config.tar.gz',
    }

    def apply_with(**parameters):
        workload.apply(dict(data, **parameters))
        return deepcopy(client.body['spec']['template'])

    return apply_with, client, workload


def test_sidecar_lifecycle_leaves_selector_and_package_unchanged(apply):
    apply_with, client, _ = apply
    original = apply_with()
    selector = deepcopy(client.body['spec']['selector'])
    assert [item['name'] for item in original['spec']['containers']] == ['sample-app']

    enabled = apply_with(enable_log_sidecar='true')
    assert enabled == apply_with() == apply_with(enable_log_sidecar=True)
    assert client.body['spec']['selector'] == selector
    for service in client.services:
        assert sidecar.DISCOVERY_LABEL not in service['spec']['selector']
        assert service['spec']['ports'][0]['port'] != 9100
    assert enabled['metadata']['labels'][sidecar.DISCOVERY_LABEL] == 'enabled'
    assert enabled['metadata']['annotations'][sidecar.WORKLOAD_ID_ANNOTATION] == 'Deployment_ci.1'
    assert enabled['spec']['initContainers'] == original['spec']['initContainers']
    app, exporter = enabled['spec']['containers']
    assert app['readinessProbe'] == original['spec']['containers'][0]['readinessProbe']
    assert exporter['image'] == EXPORTER_IMAGE
    assert exporter['ports'] == [{'name': 'log-metrics', 'containerPort': 9100, 'protocol': 'TCP'}]
    assert exporter['volumeMounts'][0] == {'name': sidecar.SHARED_VOLUME_NAME, 'mountPath': '/logs', 'readOnly': True}
    assert exporter['volumeMounts'][1] == {'name': sidecar.CACHE_VOLUME_NAME, 'mountPath': '/app/monitor/data'}
    assert exporter['env'] == [{'name': '__FILE_LOG_PATH__', 'value': '/logs/*.log'}]
    assert not any(item['name'] == 'ELK_ADDRESS' for item in exporter['env'])
    assert {'name': sidecar.SHARED_VOLUME_NAME, 'emptyDir': {}} in enabled['spec']['volumes']
    assert len(enabled['spec']['volumes']) == 3

    disabled = apply_with(enable_log_sidecar=False)
    assert disabled == apply_with() == apply_with(enable_log_sidecar=False)
    assert disabled['metadata'] == original['metadata']
    assert disabled['spec']['containers'] == [app]
    assert len(disabled['spec']['volumes']) == 2
    assert {'name': sidecar.SHARED_VOLUME_NAME, 'emptyDir': {}} in disabled['spec']['volumes']


def test_reuses_writable_parent_mount_and_keeps_subpath_expression(apply, monkeypatch):
    apply_with, _, _ = apply
    monkeypatch.setattr(plugin_api.CONF, 'enable_host_path', 'true')
    volumes = [{'name': 'app-logs', 'type': 'persistentVolumeClaim', 'mountPath': '/data',
                'typeSpec': {'name': 'app-claim'}, 'subPathExpr': '$(POD_NAME)'}]
    pod = apply_with(enable_log_sidecar=True, volumes=volumes, log_path='/data/logs', deployment_path='/legacy')
    app, exporter = pod['spec']['containers']
    assert app['volumeMounts'][0]['subPathExpr'] == '$(POD_NAME)'
    assert exporter['volumeMounts'][0] == {'name': 'app-logs', 'mountPath': '/data/logs', 'readOnly': True,
                                           'subPathExpr': '$(POD_NAME)/logs'}
    assert [item['name'] for item in exporter['env']] == ['POD_NAME', '__FILE_LOG_PATH__']
    assert {'name': '__FILE_LOG_PATH__', 'value': '/data/logs/*.log'} in exporter['env']
    assert not any('hostPath' in item for item in pod['spec']['volumes'])


def test_reuses_legacy_hostpath(apply, monkeypatch):
    apply_with, _, _ = apply
    monkeypatch.setattr(plugin_api.CONF, 'enable_host_path', 'true')
    apply_with(deployment_path='/legacy')
    pod = apply_with(enable_log_sidecar=True)
    assert {'name': 'instance-logs', 'hostPath': {'path': '/legacy/logs', 'type': 'DirectoryOrCreate'}} in pod['spec']['volumes']
    assert pod['spec']['containers'][1]['volumeMounts'][0]['name'] == 'instance-logs'
    assert pod == apply_with(enable_log_sidecar=True)


def test_uses_default_sidecar_path_without_creating_hostpath(apply, monkeypatch):
    apply_with, _, _ = apply
    monkeypatch.setattr(plugin_api.CONF, 'enable_host_path', 'true')
    deployment_path = '/data/app/aim-backen/'
    path = '/logs'
    pod = apply_with(enable_log_sidecar=True, deployment_path=deployment_path)
    app, exporter = pod['spec']['containers']
    app_mount = {'name': sidecar.SHARED_VOLUME_NAME, 'mountPath': path, 'readOnly': False}
    assert app_mount in app['volumeMounts']
    assert exporter['volumeMounts'][0] == dict(app_mount, readOnly=True)
    assert {'name': '__FILE_LOG_PATH__', 'value': path + '/*.log'} in app['env']
    assert {'name': '__FILE_LOG_PATH__', 'value': path + '/*.log'} in exporter['env']
    assert {'name': sidecar.SHARED_VOLUME_NAME, 'emptyDir': {}} in pod['spec']['volumes']
    assert not any('hostPath' in volume for volume in pod['spec']['volumes'])
    disabled = apply_with(enable_log_sidecar=False)
    assert app_mount in disabled['spec']['containers'][0]['volumeMounts']
    assert disabled == apply_with(enable_log_sidecar=False, deployment_path=deployment_path)


@pytest.mark.parametrize('deployment_path', [None, '/data/app/aim-backen'])
def test_sidecar_mounts_explicit_log_path(apply, monkeypatch, deployment_path):
    apply_with, _, _ = apply
    monkeypatch.setattr(plugin_api.CONF, 'enable_host_path', 'true')
    pod = apply_with(enable_log_sidecar=True, log_path='/custom/logs', deployment_path=deployment_path)
    app, exporter = pod['spec']['containers']
    app_mount = {'name': sidecar.SHARED_VOLUME_NAME, 'mountPath': '/custom/logs', 'readOnly': False}
    assert app_mount in app['volumeMounts']
    assert exporter['volumeMounts'][0] == dict(app_mount, readOnly=True)
    assert {'name': '__FILE_LOG_PATH__', 'value': '/custom/logs/*.log'} in app['env']
    assert {'name': '__FILE_LOG_PATH__', 'value': '/custom/logs/*.log'} in exporter['env']
    assert not any('hostPath' in volume for volume in pod['spec']['volumes'])
    assert pod == apply_with(enable_log_sidecar=True, deployment_path='/different/deployment')


def test_reuses_volume_covering_explicit_log_path(apply):
    apply_with, _, _ = apply
    pod = apply_with(enable_log_sidecar=True, log_path='/data/app/aim-backen/logs',
                     volumes=[{'name': 'shared-data', 'type': 'emptyDir', 'mountPath': '/data/app'}])
    app, exporter = pod['spec']['containers']
    assert app['volumeMounts'][0]['mountPath'] == '/data/app'
    assert exporter['volumeMounts'][0] == {
        'name': 'shared-data', 'mountPath': '/data/app/aim-backen/logs', 'subPath': 'aim-backen/logs', 'readOnly': True,
    }
    assert not any(volume['name'] == sidecar.SHARED_VOLUME_NAME for volume in pod['spec']['volumes'])


def test_legacy_hostpath_keeps_original_mount_when_explicit_path_differs(apply, monkeypatch):
    apply_with, _, _ = apply
    monkeypatch.setattr(plugin_api.CONF, 'enable_host_path', 'true')
    deployment_path = '/data/app/aim-backen'
    legacy = apply_with(enable_log_sidecar=False, deployment_path=deployment_path)['spec']['containers'][0]
    legacy_mount = {'name': 'instance-logs', 'mountPath': '/logs', 'readOnly': False}
    assert legacy_mount in legacy['volumeMounts']
    assert {'name': '__FILE_LOG_PATH__', 'value': '/logs/*.log'} in legacy['env']
    enabled = apply_with(enable_log_sidecar=True, log_path='/custom/logs', deployment_path=deployment_path)
    app, exporter = enabled['spec']['containers']
    assert legacy_mount in app['volumeMounts']
    assert {'name': 'instance-logs', 'hostPath': {'path': deployment_path + '/logs', 'type': 'DirectoryOrCreate'}} in enabled['spec']['volumes']
    assert exporter['volumeMounts'][0]['name'] == sidecar.SHARED_VOLUME_NAME
    assert exporter['volumeMounts'][0]['mountPath'] == '/custom/logs'
    assert enabled == apply_with(deployment_path=deployment_path)


@pytest.mark.parametrize('apply', [plugin_api.StatefulSet], indirect=True)
def test_statefulset_applies_sidecar_after_pvc_reconciliation(apply):
    apply_with, client, _ = apply
    old_pvc = {'metadata': {'name': 'old-logs'}, 'spec': {}}
    new_pvc = {'metadata': {'name': 'new-logs'}, 'spec': {}}
    apply_with(volumeClaimTemplates=[old_pvc], volumeClaimMounts=[{'name': 'old-logs', 'mountPath': '/logs'}])
    pod = apply_with(enable_log_sidecar=True, volumeClaimTemplates=[new_pvc],
                     volumeClaimMounts=[{'name': 'new-logs', 'mountPath': '/logs'}])
    assert client.body['spec']['volumeClaimTemplates'] == [old_pvc]
    assert pod['spec']['containers'][1]['volumeMounts'][0]['name'] == 'old-logs'
    assert [m['name'] for m in pod['spec']['containers'][0]['volumeMounts']] == ['package-shared-volume', 'old-logs']


@pytest.mark.parametrize('parameters, message', [
    ({'image_port': '9100'}, '9100/TCP'),
    ({'image_name': 'log-exporter:1.0'}, 'container name already in use'),
    ({'volumes': [{'name': sidecar.CACHE_VOLUME_NAME, 'type': 'emptyDir', 'mountPath': '/other'}]},
     sidecar.CACHE_VOLUME_NAME),
    ({'volumes': [{'name': 'read-only', 'type': 'emptyDir', 'mountPath': '/logs', 'readOnly': True}]}, 'read-only'),
    ({'volumes': [{'name': 'nested', 'type': 'emptyDir', 'mountPath': '/logs/nested'}]}, 'nested'),
    ({'log_path': 'relative/app'}, 'expected an absolute log directory'),
])
def test_invalid_sidecar_configuration_is_rejected_before_workload_write(apply, parameters, message):
    apply_with, client, _ = apply
    with pytest.raises(plugin_api.exceptions.ValidationError, match=message):
        apply_with(enable_log_sidecar=True, **parameters)
    assert client.workload is None
    assert not client.services


def test_private_sidecar_registry_secret(apply, monkeypatch):
    apply_with, client, _ = apply
    monkeypatch.setattr(plugin_api.CONF, 'log_sidecar_image_pull_secret', 'exporter-auth')
    with pytest.raises(plugin_api.exceptions.ValidationError, match='missing or invalid in namespace test'):
        apply_with(enable_log_sidecar=True)
    client.secrets['test', 'exporter-auth'] = SimpleNamespace(type='kubernetes.io/dockerconfigjson')
    first = apply_with(enable_log_sidecar=True)
    assert first['spec']['imagePullSecrets'] == [{'name': 'exporter-auth'}]
    assert first == apply_with(enable_log_sidecar=True)
    assert 'imagePullSecrets' not in apply_with(enable_log_sidecar=False)['spec']


def test_sidecar_preserves_existing_registry_secrets(apply, monkeypatch):
    apply_with, client, _ = apply
    cluster = plugin_api.db_resource.Cluster().list({})[0]
    cluster.update(image_pull_username='test-user', image_pull_password='test-password')
    image_name = 'registry.example.test/samples/sample-app:1.0'
    baseline = apply_with(image_name=image_name)['spec']['imagePullSecrets']
    monkeypatch.setattr(plugin_api.CONF, 'log_sidecar_image_pull_secret', baseline[0]['name'])
    enabled = apply_with(image_name=image_name, enable_log_sidecar=True)['spec']
    assert enabled['imagePullSecrets'] == baseline
    client.secrets['test', 'exporter-auth'] = SimpleNamespace(type='kubernetes.io/dockerconfigjson')
    monkeypatch.setattr(plugin_api.CONF, 'log_sidecar_image_pull_secret', 'exporter-auth')
    enabled = apply_with(image_name=image_name, enable_log_sidecar=True)['spec']
    assert enabled['imagePullSecrets'] == [*baseline, {'name': 'exporter-auth'}]
    assert apply_with(image_name=image_name, enable_log_sidecar=False)['spec']['imagePullSecrets'] == baseline


@pytest.mark.parametrize('reference', [
    'wecube/monitor-exporter-sidecar:v1.0.0',
    'wecube/monitor-exporter-sidecar@sha256:' + 'a' * 64,
])
def test_resolves_relative_image_against_target_cluster_registry(apply, monkeypatch, reference):
    apply_with, _, _ = apply
    registry = '10.200.16.10:8443'
    cluster = plugin_api.db_resource.Cluster().list({})[0]
    cluster.update(private_registry=registry, image_pull_username='test-user', image_pull_password='test-password')
    monkeypatch.setattr(plugin_api.CONF, 'log_sidecar_image', reference)
    baseline = apply_with()['spec']['imagePullSecrets']
    enabled = apply_with(enable_log_sidecar=True)['spec']
    assert enabled['containers'][1]['image'] == registry + '/' + reference
    assert len(baseline) == 1
    assert enabled['imagePullSecrets'] == baseline


@pytest.mark.parametrize('reference', [EXPORTER_IMAGE, 'other.example.test/tree/monitor@sha256:' + 'b' * 64])
def test_uses_complete_image_without_prefixing_target_registry(apply, monkeypatch, reference):
    apply_with, _, _ = apply
    plugin_api.db_resource.Cluster().list({})[0]['private_registry'] = '10.200.16.10:8443'
    monkeypatch.setattr(plugin_api.CONF, 'log_sidecar_image', reference)
    assert apply_with(enable_log_sidecar=True)['spec']['containers'][1]['image'] == reference


def test_requires_target_cluster_registry_for_relative_image(apply, monkeypatch):
    apply_with, client, _ = apply
    monkeypatch.setattr(plugin_api.CONF, 'log_sidecar_image', 'wecube/monitor-exporter-sidecar:v1.0.0')
    with pytest.raises(plugin_api.exceptions.ValidationError, match='requires private_registry on the target cluster'):
        apply_with(enable_log_sidecar=True)
    assert client.workload is None
    assert not client.services


@pytest.mark.parametrize('value, expected', [(False, False), (' False ', False), ('TRUE', True), ('', None), (None, None)])
def test_parse_enabled(value, expected):
    assert sidecar.parse_enabled(value) is expected


def test_parse_enabled_rejects_invalid_values():
    with pytest.raises(plugin_api.exceptions.ValidationError, match='expected true or false'):
        sidecar.parse_enabled('yes')


@pytest.mark.parametrize('elk_address', ['', '   '])
def test_empty_elk_address_keeps_sidecar_without_elk_env(apply, monkeypatch, elk_address):
    apply_with, _, _ = apply
    monkeypatch.setattr(plugin_api.CONF, 'elk_address', elk_address)
    pod = apply_with(enable_log_sidecar=True, log_path='/custom/logs')
    app, exporter = pod['spec']['containers']
    assert exporter['name'] == sidecar.CONTAINER_NAME
    assert exporter['ports'] == [{'name': 'log-metrics', 'containerPort': 9100, 'protocol': 'TCP'}]
    assert {'name': '__FILE_LOG_PATH__', 'value': '/custom/logs/*.log'} in app['env']
    assert {'name': '__FILE_LOG_PATH__', 'value': '/custom/logs/*.log'} in exporter['env']
    assert not any(item['name'] == 'ELK_ADDRESS' for item in exporter['env'])
    assert not any(item['name'] == 'ELK_ADDRESS' for item in app['env'])


def test_injects_elk_address_and_log_path_into_sidecar(apply, monkeypatch):
    apply_with, _, _ = apply
    monkeypatch.setattr(plugin_api.CONF, 'elk_address', ' http://elk.example.test:9200 ')
    initial = apply_with(log_path='   ')
    assert [item['name'] for item in initial['spec']['containers']] == ['sample-app']

    first = apply_with(log_path='/custom/logs')
    app, exporter = first['spec']['containers']
    assert {'name': '__FILE_LOG_PATH__', 'value': '/custom/logs/*.log'} in exporter['env']
    assert {'name': 'ELK_ADDRESS', 'value': 'http://elk.example.test:9200'} in exporter['env']
    assert not any(item['name'] == 'ELK_ADDRESS' for item in app['env'])
    assert first == apply_with(enable_log_sidecar='', log_path='/custom/logs') == apply_with()

    monkeypatch.setattr(plugin_api.CONF, 'elk_address', 'http://elk-new.example.test:9200')
    updated = apply_with(enable_log_sidecar=True)
    assert {'name': 'ELK_ADDRESS', 'value': 'http://elk-new.example.test:9200'} in updated['spec']['containers'][1]['env']
    assert {'name': '__FILE_LOG_PATH__', 'value': '/custom/logs/*.log'} in updated['spec']['containers'][1]['env']

    disabled = apply_with(enable_log_sidecar=False, log_path='/custom/logs')
    assert [item['name'] for item in disabled['spec']['containers']] == ['sample-app']
    assert not any(item['name'] == 'ELK_ADDRESS' for item in disabled['spec']['containers'][0]['env'])
    assert disabled == apply_with()
    assert updated == apply_with(log_path='/custom/logs')


def test_injects_elk_ca_and_credentials_and_applies_credential_rotation(apply, monkeypatch):
    apply_with, _, _ = apply
    monkeypatch.setattr(plugin_api.CONF, 'elk_address', 'https://elk.example.test:9200')
    monkeypatch.setattr(plugin_api.CONF, 'elk_ca_s3_uri', 'http://minio.example.test:9000/certificates/elk-ca.pem')
    monkeypatch.setattr(plugin_api.CONF, 'elk_ca_sha256', ' AB' + 'CD' * 31 + ' ')
    monkeypatch.setattr(plugin_api.CONF, 's3_access_key', 'test-s3-access-key')
    monkeypatch.setattr(plugin_api.CONF, 's3_secret_key', 'test-s3-secret-key')
    monkeypatch.setattr(plugin_api.CONF, 'elk_username', 'elk-writer')
    monkeypatch.setattr(plugin_api.CONF, 'elk_password', ' pass$(ELK_ADDRESS) ')

    pod = apply_with(enable_log_sidecar=True)
    app, exporter = pod['spec']['containers']
    assert exporter['env'] == [
        {'name': '__FILE_LOG_PATH__', 'value': '/logs/*.log'},
        {'name': 'ELK_ADDRESS', 'value': 'https://elk.example.test:9200'},
        {'name': 'ELK_CA_S3_URI', 'value': 'http://minio.example.test:9000/certificates/elk-ca.pem'},
        {'name': 'ELK_CA_SHA256', 'value': 'ab' + 'cd' * 31},
        {'name': 'AWS_ACCESS_KEY_ID', 'value': 'test-s3-access-key'},
        {'name': 'AWS_SECRET_ACCESS_KEY', 'value': 'test-s3-secret-key'},
        {'name': 'ELK_USERNAME', 'value': 'elk-writer'},
        {'name': 'ELK_PASSWORD', 'value': ' pass$$(ELK_ADDRESS) '},
    ]
    assert not any(item['name'].startswith(('ELK_', 'AWS_')) for item in app['env'])
    assert {'name': 'PACKAGE_USERNAME', 'value': 'test-s3-access-key'} in pod['spec']['initContainers'][0]['env']
    assert {'name': 'PACKAGE_PASSWORD', 'value': 'test-s3-secret-key'} in pod['spec']['initContainers'][0]['env']
    assert pod == apply_with()

    monkeypatch.setattr(plugin_api.CONF, 'elk_password', 'new-password')
    rotated = apply_with()
    assert rotated['spec']['containers'][1]['env'] == [
        *exporter['env'][:-1], {'name': 'ELK_PASSWORD', 'value': 'new-password'},
    ]

    disabled = apply_with(enable_log_sidecar=False)
    assert disabled['spec']['containers'] == [app]


@pytest.mark.parametrize('settings, expected_error', [
    ({'elk_address': 'http://elk.example.test', 'elk_username': 'elk-writer', 'elk_password': 'test-password'},
     'valid https URL'),
    ({'elk_ca_s3_uri': 'http://minio.example.test/bucket'}, 'expected http://endpoint/bucket/key'),
    ({'elk_ca_sha256': 'ab' * 32}, 'configure the CA object URI'),
    ({'elk_ca_s3_uri': 's3://certificates/elk-ca.pem', 'elk_ca_sha256': 'not-a-sha256'}, '64 hexadecimal digits'),
    ({'elk_ca_s3_uri': 's3://certificates/elk-ca.pem', 's3_access_key': 'test-access-key'},
     'configure both S3_ACCESS_KEY and S3_SECRET_KEY'),
    ({'elk_username': 'elk-writer'}, 'configure both the ELK username and password'),
    ({'elk_password': 'test-password'}, 'configure both the ELK username and password'),
])
def test_rejects_invalid_elk_configuration_before_workload_write(apply, monkeypatch, settings, expected_error):
    apply_with, client, _ = apply
    monkeypatch.setattr(plugin_api.CONF, 'elk_address', 'https://elk.example.test:9200')
    for name, value in settings.items():
        monkeypatch.setattr(plugin_api.CONF, name, value)

    with pytest.raises(plugin_api.exceptions.ValidationError, match=expected_error):
        apply_with(enable_log_sidecar=True)
    assert client.workload is None
