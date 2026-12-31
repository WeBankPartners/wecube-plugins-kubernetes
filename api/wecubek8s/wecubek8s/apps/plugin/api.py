# coding=utf-8

from __future__ import absolute_import

import logging
import time
import hashlib
from copy import deepcopy
from pathlib import PurePosixPath
from urllib.parse import parse_qs, urlsplit

from talos.core import config
from talos.core.i18n import _
from wecubek8s.common import k8s
from wecubek8s.common import exceptions
from wecubek8s.common import const
from wecubek8s.common import utils as k8s_utils
from wecubek8s.db import resource as db_resource
from wecubek8s.apps.plugin import log_sidecar
from wecubek8s.apps.plugin import utils as api_utils

CONF = config.CONF
LOG = logging.getLogger(__name__)

# Waiting reasons that mean a Pod will never become Ready.
# StatefulSet OrderedReady RollingUpdate waits for the current Pod to be Ready
# before applying a new template, so these states deadlock the rollout until
# the stuck Pod is deleted and recreated from the latest spec. A Running-but-
# not-Ready Pod on the previous image / conf PACKAGE_URL is handled the same
# way by _stale_not_ready_template (OrderedReady will not replace it either).
STUCK_WAITING_REASONS = frozenset((
    'ImagePullBackOff',
    'ErrImagePull',
    'CrashLoopBackOff',
    'CreateContainerConfigError',
    'InvalidImageName',
    'ImageInspectError',
    'ErrImageNeverPull',
))


# ==================== 健康检查探针辅助函数 ====================

def _generate_liveness_probe(container, process_name=None, process_keyword=None, probe_type='auto'):
    """
    智能生成 Liveness Probe 配置
    
    Args:
        container: 容器配置字典（包含 name、ports、image 等信息）
        process_name: 进程名称
        process_keyword: 进程关键字
        probe_type: 探针类型 ('auto', 'tcp', 'exec', 'pidof', 'none')
    
    Returns:
        dict: Liveness Probe 配置，如果返回 None 则不添加探针
    
    简化逻辑：
        - 有端口 → TCP 探针
        - 无端口 → 进程检测（pidof 或 exec）
    """
    
    # 如果明确指定不使用探针
    if probe_type == 'none':
        return None
    
    container_name = container.get('name', '')
    ports = container.get('ports', [])
    image = container.get('image', '')
    
    # 添加调试日志：查看容器的端口配置
    LOG.info('[PROBE DEBUG] Container: %s, Ports: %s, Image: %s, ProbeType: %s', 
             container_name, ports, image, probe_type)
    
    # 自动模式：智能选择最合适的探针类型
    if probe_type == 'auto':
        probe_type = _auto_detect_probe_type(container_name, ports, process_name, image)
        LOG.info('[PROBE DEBUG] Auto-detected probe type for %s: %s', container_name, probe_type)
    
    # 根据探针类型生成配置（仅支持 TCP 和进程检测）
    if probe_type == 'tcp':
        return _generate_tcp_probe(ports)
    elif probe_type == 'pidof':
        return _generate_pidof_probe(process_name, process_keyword)
    elif probe_type == 'exec':
        return _generate_ps_probe(process_name, process_keyword)
    else:
        LOG.warning('Unknown probe type: %s, fallback to pidof', probe_type)
        return _generate_pidof_probe(process_name, process_keyword)


def _auto_detect_probe_type(container_name, ports, process_name, image=None):
    """
    自动检测最合适的探针类型
    
    简化逻辑：
    1. 如果有端口配置 → TCP 探针（检查端口连接性，最可靠）
    2. 如果没有端口，但有进程名 → pidof 探针（进程检测）
    3. 其他情况 → pidof 探针（兜底方案）
    """
    
    # 如果配置了端口，直接使用 TCP 探针
    if ports and len(ports) > 0:
        LOG.info('Detected service ports (%d port(s)), using TCP probe', len(ports))
        return 'tcp'
    
    # 没有端口配置，使用进程检测
    if process_name:
        LOG.info('No ports configured, using pidof probe for process: %s', process_name)
        return 'pidof'
    
    # 兜底：没有端口也没有进程名，使用 pidof 探针
    LOG.warning('No ports or process_name configured, using pidof probe as fallback')
    return 'pidof'


# ============================================================================
# HTTP 探针相关函数（已弃用，保留代码以备将来使用）
# 原因：HTTP 探针依赖应用实现健康检查接口，容易出现 404 等问题
# 当前策略：有端口用 TCP 探针，无端口用进程检测
# ============================================================================

# def _generate_http_probe(ports, image=None):
#     """
#     生成 HTTP 探针（最可靠，适用于 Web 服务）
#     
#     【已弃用】改用 TCP 探针，避免 HTTP 404 等问题
#     
#     如果没有配置端口，会尝试从镜像名推断默认端口
#     """
#     port = None
#     
#     # 1. 优先使用配置的端口
#     if ports and len(ports) > 0:
#         # 智能选择最合适的 HTTP 端口
#         port = _select_best_http_port(ports)
#         LOG.info('[HTTP PROBE] Selected port %s from %d available ports', port, len(ports))
#     
#     # 2. 如果没有配置端口，从镜像名推断
#     if not port and image:
#         port = _infer_default_port_from_image(image)
#     
#     # 3. 仍然没有端口，使用默认的 80
#     if not port:
#         LOG.warning('No port configured for HTTP probe, using default port 80')
#         port = 80
#     
#     LOG.info('Using HTTP probe on port %s (image: %s)', port, image or 'unknown')
#     
#     return {
#         'httpGet': {
#             'path': '/',
#             'port': port,
#             'scheme': 'HTTP'
#         },
#         'initialDelaySeconds': 60,      # 增加到60秒，给足启动时间
#         'periodSeconds': 10,             # 每10秒检查一次
#         'timeoutSeconds': 5,             # 5秒超时
#         'successThreshold': 1,           # 成功1次即认为健康
#         'failureThreshold': 6            # 失败6次才重启（60秒容错窗口）
#     }


# def _infer_default_port_from_image(image):
#     """
#     从镜像名称推断默认端口
#     
#     【已弃用】改用 TCP 探针，避免 HTTP 404 等问题
#     
#     Args:
#         image: 镜像名称（例如：nginx, tomcat:9.0, registry.io/apache:latest）
#     
#     Returns:
#         int: 推断的端口号，如果无法推断则返回 None
#     """
#     if not image:
#         return None
#     
#     image_lower = image.lower()
#     
#     # 常见服务的默认端口映射
#     PORT_MAPPINGS = {
#         'nginx': 80,
#         'httpd': 80,
#         'apache': 80,
#         'tomcat': 8080,
#         'jetty': 8080,
#         'wildfly': 8080,
#         'jboss': 8080,
#         'caddy': 80,
#         'traefik': 80,
#         'haproxy': 80,
#         'lighttpd': 80,
#         'redis': 6379,
#         'mysql': 3306,
#         'mariadb': 3306,
#         'postgres': 5432,
#         'postgresql': 5432,
#         'mongodb': 27017,
#         'mongo': 27017
#     }
#     
#     for service_name, default_port in PORT_MAPPINGS.items():
#         if service_name in image_lower:
#             LOG.info('Inferred port %d for image containing "%s"', default_port, service_name)
#             return default_port
#     
#     return None


# def _select_best_http_port(ports):
#     """
#     从多个端口中智能选择最适合 HTTP 探针的端口
#     
#     【已弃用】改用 TCP 探针，避免 HTTP 404 等问题
#     
#     优先级：
#     1. 常见的 Web 服务端口 (80, 443, 8080, 8000, 3000, 5000, 9000 等)
#     2. 8xxx 系列端口（通常是 Web 应用）
#     3. 3xxx、5xxx、9xxx 系列端口
#     4. 第一个大于 1024 的端口
#     5. 第一个端口
#     
#     Args:
#         ports: 端口配置列表，每个元素是 {'containerPort': xxx, 'protocol': 'TCP'}
#     
#     Returns:
#         int: 选中的端口号
#     """
#     if not ports:
#         return None
#     
#     # 提取所有端口号
#     port_numbers = [p.get('containerPort') for p in ports if p.get('containerPort')]
#     
#     if not port_numbers:
#         return None
#     
#     LOG.info('[PORT SELECTION] Available ports for HTTP probe: %s', port_numbers)
#     
#     # 常见的 HTTP 服务端口（按优先级排序）
#     HTTP_PRIORITY_PORTS = [8080, 80, 8000, 8008, 443, 3000, 5000, 9000, 8888]
#     
#     # 1. 优先选择常见的 HTTP 端口
#     for priority_port in HTTP_PRIORITY_PORTS:
#         if priority_port in port_numbers:
#             LOG.info('[PORT SELECTION] Selected priority HTTP port: %d', priority_port)
#             return priority_port
#     
#     # 2. 选择 8xxx 系列端口（8000-8999，通常是 Web 应用）
#     for port in port_numbers:
#         if 8000 <= port <= 8999:
#             LOG.info('[PORT SELECTION] Selected 8xxx series port: %d', port)
#             return port
#     
#     # 3. 选择其他常见 Web 端口范围（3000-3999, 5000-5999, 9000-9999）
#     for port in port_numbers:
#         if 3000 <= port <= 3999 or 5000 <= port <= 5999 or 9000 <= port <= 9999:
#             LOG.info('[PORT SELECTION] Selected common web port: %d', port)
#             return port
#     
#     # 4. 选择第一个大于 1024 的端口（非特权端口）
#     for port in port_numbers:
#         if port > 1024:
#             LOG.info('[PORT SELECTION] Selected first non-privileged port: %d', port)
#             return port
#     
#     # 5. 默认返回第一个端口
#     selected_port = port_numbers[0]
#     LOG.info('[PORT SELECTION] Selected first available port: %d', selected_port)
#     return selected_port


def _select_best_tcp_port(ports):
    """
    从多个端口中智能选择最适合 TCP 探针的端口
    
    对于 TCP 探针，我们更倾向于选择应用的主服务端口，而不是依赖服务端口（如数据库）
    
    优先级：
    1. 应用服务端口 (8xxx, 3xxx, 5xxx, 9xxx)
    2. 排除已知的依赖服务端口（Redis 6379, MySQL 3306, PostgreSQL 5432, MongoDB 27017）
    3. 第一个大于 1024 的端口
    4. 第一个端口
    
    Args:
        ports: 端口配置列表
    
    Returns:
        int: 选中的端口号
    """
    if not ports:
        return None
    
    port_numbers = [p.get('containerPort') for p in ports if p.get('containerPort')]
    
    if not port_numbers:
        return None
    
    LOG.info('[PORT SELECTION] Available ports for TCP probe: %s', port_numbers)
    
    # 已知的依赖服务端口（通常不应该作为应用探针的目标）
    DEPENDENCY_PORTS = {
        6379,   # Redis
        3306,   # MySQL
        5432,   # PostgreSQL
        27017,  # MongoDB
        5672,   # RabbitMQ
        9092,   # Kafka
        2181,   # Zookeeper
        11211,  # Memcached
        9200,   # Elasticsearch
        6380,   # Redis Sentinel
    }
    
    # 1. 优先选择常见的应用服务端口（排除依赖服务端口）
    APPLICATION_PRIORITY_PORTS = [8080, 8000, 8008, 8888, 3000, 5000, 9000]
    
    for priority_port in APPLICATION_PRIORITY_PORTS:
        if priority_port in port_numbers:
            LOG.info('[PORT SELECTION] Selected priority application port: %d', priority_port)
            return priority_port
    
    # 2. 选择应用服务端口范围，排除依赖服务端口
    for port in port_numbers:
        if port not in DEPENDENCY_PORTS:
            if 8000 <= port <= 8999 or 3000 <= port <= 3999 or 5000 <= port <= 5999 or 9000 <= port <= 9999:
                LOG.info('[PORT SELECTION] Selected application port (non-dependency): %d', port)
                return port
    
    # 3. 选择第一个非依赖服务端口
    for port in port_numbers:
        if port not in DEPENDENCY_PORTS and port > 1024:
            LOG.info('[PORT SELECTION] Selected first non-dependency port: %d', port)
            return port
    
    # 4. 实在没有，选择第一个端口（即使是依赖服务端口）
    selected_port = port_numbers[0]
    if selected_port in DEPENDENCY_PORTS:
        LOG.warning('[PORT SELECTION] Selected dependency service port %d - this may not be ideal for application health checks', selected_port)
    else:
        LOG.info('[PORT SELECTION] Selected first available port: %d', selected_port)
    return selected_port


def _generate_tcp_probe(ports):
    """生成 TCP 探针（通用，只检查端口是否开放）"""
    LOG.info('[TCP PROBE DEBUG] Generating TCP probe, ports: %s', ports)
    
    if not ports:
        LOG.warning('[TCP PROBE DEBUG] No ports provided, returning None')
        return None
    
    # 智能选择最合适的端口
    port = _select_best_tcp_port(ports)
    LOG.info('[TCP PROBE DEBUG] Selected port %s from %d available ports', port, len(ports))
    
    return {
        'tcpSocket': {
            'port': port
        },
        'initialDelaySeconds': 60,      # 增加到60秒，给足启动时间
        'periodSeconds': 10,             # 每10秒检查一次
        'timeoutSeconds': 5,             # 5秒超时
        'successThreshold': 1,           # 成功1次即认为健康
        'failureThreshold': 6            # 失败6次才重启（60秒容错窗口）
    }


def _generate_pidof_probe(process_name, process_keyword):
    """
    生成 pidof 探针（轻量级，大多数镜像都支持）
    
    pidof 命令比 ps 更轻量，几乎所有 Linux 发行版都内置
    """
    if not process_name:
        return None
    
    # pidof 在大多数镜像中都可用（busybox、alpine 等）
    # 如果 pidof 不可用，尝试使用 pgrep（也很常见）
    # 最后备用方案：检查 /proc 目录（最兼容）
    
    command = (
        f"pidof {process_name} || "
        f"pgrep -f '{process_keyword}' || "
        f"ps aux | grep '{process_keyword}' | grep -v grep"
    )
    
    return {
        'exec': {
            'command': [
                '/bin/sh',
                '-c',
                command
            ]
        },
        'initialDelaySeconds': 60,      # 增加到60秒，给足启动时间
        'periodSeconds': 10,             # 每10秒检查一次
        'timeoutSeconds': 5,             # 5秒超时
        'successThreshold': 1,           # 成功1次即认为健康
        'failureThreshold': 6            # 失败6次才重启（60秒容错窗口）
    }


def _generate_ps_probe(process_name, process_keyword):
    """
    生成 ps 探针（原有逻辑，仅用于明确指定的场景）
    
    注意：很多轻量级镜像没有 ps 命令，不推荐使用
    """
    if not process_name or not process_keyword:
        return None
    
    return {
        'exec': {
            'command': [
                '/bin/sh',
                '-c',
                f"ps -eo 'pid,comm,pcpu,rsz,args' | awk '($2 == \"{process_name}\" || $0 ~ /{process_keyword}/) && NR > 1 {{exit 0}} END {{if (NR <= 1) exit 1; exit 1}}'"
            ]
        },
        'initialDelaySeconds': 60,      # 增加到60秒，给足启动时间
        'periodSeconds': 10,             # 每10秒检查一次
        'timeoutSeconds': 5,             # 5秒超时
        'successThreshold': 1,           # 成功1次即认为健康
        'failureThreshold': 6            # 失败6次才重启（60秒容错窗口）
    }

# ==================== End of 健康检查探针辅助函数 ====================


class Cluster:
    def apply(self, data):
        cluster_name = data.get('name')
        LOG.info('Applying cluster: %s', cluster_name)
        
        # 注意：如果客户端发送的 token 是加密格式 {cipher_a}xxx，
        # controller 层已经解密处理过了，这里接收到的应该是明文
        
        cluster_info = db_resource.Cluster().list({'name': cluster_name})
        result = None
        if not cluster_info:
            LOG.info('Creating new cluster: %s', cluster_name)
            data['id'] = 'cluster-' + cluster_name
            result = db_resource.Cluster().create(data)
        else:
            LOG.info('Updating existing cluster: %s', cluster_name)
            cluster_info = cluster_info[0]
            # for token decryption
            data['id'] = cluster_info['id']
            
            # 记录哪些字段会被更新
            update_fields = list(data.keys())
            LOG.info('Fields to update for cluster %s: %s', cluster_name, update_fields)
            if 'token' in data:
                LOG.info('Token field will be updated and re-encrypted with guid: %s', data['id'])
            else:
                LOG.info('Token field not in update data, existing token will be kept')
            
            result_before, result = db_resource.Cluster().update(cluster_info['id'], data)
            LOG.info('Successfully updated cluster: %s', cluster_name)
        return result

    def remove(self, data):
        cluster_info = db_resource.Cluster().list({'name': data['name']})
        result = {'id': '', 'name': '', 'correlation_id': ''}
        if cluster_info:
            cluster_info = cluster_info[0]
            ref_count, refs = db_resource.Cluster().delete(cluster_info['id'])
            result = refs[0]
        return result


class WorkloadPodOps:
    """Shared wait / health / CMDB / watcher logic for Deployment and StatefulSet."""
    workload_kind = 'Workload'
    apply_source = 'workload_apply'
    use_ordinal_pod_placeholders = False

    def _query_host_resource_guid(self, cmdb_client, pod_host_ip):
        """根据 IP 地址查询 CMDB 中对应的 host_resource 的 GUID
        
        Args:
            cmdb_client: CMDB 客户端
            pod_host_ip: Pod 所在 Node 的 IP 地址
        
        Returns:
            str: host_resource 的 GUID，如果查询失败或未找到则返回 None
        """
        if not pod_host_ip:
            return None
        
        try:
            query_data = {
                "criteria": {
                    "attrName": "ip_address",
                    "op": "eq",
                    "condition": pod_host_ip
                }
            }
            
            LOG.debug('Querying CMDB for host_resource with ip_address: %s', pod_host_ip)
            response = cmdb_client.query('wecmdb', const.CmdbCI.HOST_RESOURCE, query_data)
            
            if response and response.get('data'):
                if len(response['data']) > 0:
                    host_resource_guid = response['data'][0].get('guid')
                    if host_resource_guid:
                        LOG.info('Found host_resource GUID: %s for IP: %s', host_resource_guid, pod_host_ip)
                        return host_resource_guid
                    else:
                        LOG.warning('host_resource record found but no guid field for IP: %s', pod_host_ip)
                else:
                    LOG.warning('No host_resource found in CMDB for IP: %s', pod_host_ip)
            else:
                LOG.warning('CMDB query for host_resource returned no data for IP: %s', pod_host_ip)
        except Exception as e:
            LOG.error('Failed to query host_resource from CMDB for IP %s: %s', pod_host_ip, str(e))
        
        return None

    def _fill_pod_cmdb_runtime_fields(self, cmdb_client, payload, pod_name, pod_ip, pod_host_ip):
        """Write Pod IP and host_resource onto a CMDB create/update payload."""
        if pod_ip:
            payload['ip_address'] = pod_ip
        if pod_host_ip:
            host_resource_guid = self._query_host_resource_guid(cmdb_client, pod_host_ip)
            if host_resource_guid:
                payload[const.CmdbAttr.HOST_RESOURCE] = host_resource_guid
                LOG.info('Pod %s will write %s GUID: %s (node IP: %s, pod IP: %s)',
                         pod_name, const.CmdbAttr.HOST_RESOURCE, host_resource_guid,
                         pod_host_ip, pod_ip or 'N/A')
            else:
                LOG.warning('Pod %s has host_ip %s but no matching host_resource found in CMDB',
                            pod_name, pod_host_ip)
    
    def _validate_pod_health(self, k8s_client, statefulset_name, namespace, expected_replicas):
        """验证 Pod 的健康状态
        
        Args:
            k8s_client: Kubernetes 客户端
            statefulset_name: StatefulSet 名称
            namespace: 命名空间
            expected_replicas: 预期的副本数
        
        Returns:
            bool: 如果所有 Pod 都健康则返回 True，否则返回 False
        """
        try:
            # 获取 StatefulSet 的所有 Pod
            label_selector = f'{const.Tag.POD_AUTO_TAG}={statefulset_name}'
            pod_list = k8s_client.list_pod(namespace, label_selector=label_selector)
            
            if not pod_list or not pod_list.items:
                LOG.warning('No pods found for StatefulSet %s', statefulset_name)
                return False
            
            ready_count = 0
            for pod in pod_list.items:
                pod_name = pod.metadata.name
                phase = pod.status.phase if pod.status else 'Unknown'
                
                # 检查 Pod 的 Ready condition
                is_ready = False
                if pod.status and pod.status.conditions:
                    for condition in pod.status.conditions:
                        if condition.type == 'Ready' and condition.status == 'True':
                            is_ready = True
                            break
                
                if phase == 'Running' and is_ready:
                    ready_count += 1
                    LOG.info('Pod %s is Running and Ready', pod_name)
                else:
                    LOG.warning('Pod %s - Phase: %s, Ready: %s', pod_name, phase, is_ready)
                    
                    # 记录容器状态
                    if pod.status and pod.status.container_statuses:
                        for container_status in pod.status.container_statuses:
                            if container_status.state.waiting:
                                LOG.warning('  Container %s waiting: %s - %s',
                                          container_status.name,
                                          container_status.state.waiting.reason,
                                          container_status.state.waiting.message or '')
                            elif container_status.state.terminated:
                                LOG.error('  Container %s terminated: %s (exit code %d)',
                                        container_status.name,
                                        container_status.state.terminated.reason or 'Unknown',
                                        container_status.state.terminated.exit_code or 0)
            
            return ready_count >= expected_replicas
        
        except Exception as e:
            LOG.error('Failed to validate pod health: %s', str(e))
            return False

    _RECOVERABLE_FAILED_POD_REASONS = {
        'Evicted',
        'NodeLost',
        'Shutdown',
        'Preempting',
    }

    def _get_pod_ready_timeout(self, data):
        raw_timeout = data.get('pod_ready_timeout')
        if raw_timeout is None or str(raw_timeout).strip() == '':
            raw_timeout = getattr(CONF, 'pod_ready_timeout', '') or 480

        try:
            timeout = int(raw_timeout)
        except (TypeError, ValueError):
            LOG.warning('Invalid pod_ready_timeout value %s, using default 480 seconds', raw_timeout)
            return 480

        if timeout <= 0:
            LOG.warning('pod_ready_timeout must be positive, got %s, using default 480 seconds', raw_timeout)
            return 480

        return timeout

    def _is_recoverable_failed_pod(self, pod):
        """判断 Failed Pod 是否属于可等待恢复的调度/节点类失败。"""
        status = getattr(pod, 'status', None)
        phase = getattr(status, 'phase', None) if status else None
        reason = getattr(status, 'reason', None) if status else None
        return phase == 'Failed' and reason in self._RECOVERABLE_FAILED_POD_REASONS

    def _build_pod_failure_detail(self, pod):
        """构造简短的 Pod 失败详情，避免界面只看到 Failed state。"""
        pod_name = getattr(getattr(pod, 'metadata', None), 'name', 'Unknown')
        status = getattr(pod, 'status', None)
        phase = getattr(status, 'phase', 'Unknown') if status else 'Unknown'
        reason = getattr(status, 'reason', None) if status else None
        message = getattr(status, 'message', None) if status else None

        details = [f"Pod {pod_name}: phase={phase}"]
        if reason:
            details.append(f"reason={reason}")
        if message:
            details.append(f"message={message[:200]}")

        for attr_name, status_type in (
                ('init_container_statuses', 'init container'),
                ('container_statuses', 'container')):
            for container_status in (getattr(status, attr_name, None) or []):
                container_name = getattr(container_status, 'name', 'Unknown')
                restart_count = getattr(container_status, 'restart_count', 0) or 0
                state = getattr(container_status, 'state', None)
                if not state:
                    continue
                waiting = getattr(state, 'waiting', None)
                terminated = getattr(state, 'terminated', None)
                if waiting:
                    wait_reason = getattr(waiting, 'reason', None) or 'Unknown'
                    wait_message = getattr(waiting, 'message', None) or ''
                    detail = (f"{container_name}: waiting - {wait_reason} "
                              f"(restarts {restart_count})")
                    if wait_message:
                        detail += f" - {wait_message[:200]}"
                    details.append(detail)
                elif terminated:
                    term_reason = getattr(terminated, 'reason', None) or 'Unknown'
                    exit_code = getattr(terminated, 'exit_code', 0) or 0
                    term_message = getattr(terminated, 'message', None) or ''
                    detail = (f"{container_name}: terminated - {term_reason} "
                              f"(exit {exit_code})")
                    if restart_count:
                        detail += f", restarts {restart_count}"
                    if term_message:
                        detail += f" - {term_message[:200]}"
                    if status_type == 'init container':
                        detail = 'init ' + detail
                    details.append(detail)

        return '; '.join(details)

    @staticmethod
    def _is_pod_terminating(pod):
        metadata = getattr(pod, 'metadata', None)
        return bool(getattr(metadata, 'deletion_timestamp', None))

    @staticmethod
    def _is_pod_ready(pod):
        """True when the Pod Ready condition is True (fallback: all containers ready)."""
        status = getattr(pod, 'status', None)
        if not status:
            return False
        for condition in getattr(status, 'conditions', None) or []:
            if isinstance(condition, dict):
                cond_type = condition.get('type')
                cond_status = condition.get('status')
            else:
                cond_type = getattr(condition, 'type', None)
                cond_status = getattr(condition, 'status', None)
            if cond_type == 'Ready':
                return cond_status in (True, 'True')
        container_statuses = getattr(status, 'container_statuses', None) or []
        if not container_statuses:
            return False
        for container_status in container_statuses:
            if isinstance(container_status, dict):
                ready = container_status.get('ready')
            else:
                ready = getattr(container_status, 'ready', False)
            if not ready:
                return False
        return True

    @staticmethod
    def _iter_container_statuses(pod):
        status = getattr(pod, 'status', None)
        if not status:
            return
        for container_status in getattr(status, 'init_container_statuses', None) or []:
            yield container_status
        for container_status in getattr(status, 'container_statuses', None) or []:
            yield container_status

    @classmethod
    def _find_stuck_waiting(cls, pod):
        """Return (container_name, reason, restart_count) if the Pod is stuck."""
        for container_status in cls._iter_container_statuses(pod):
            state = getattr(container_status, 'state', None)
            waiting = getattr(state, 'waiting', None) if state else None
            reason = getattr(waiting, 'reason', None) if waiting else None
            if reason in STUCK_WAITING_REASONS:
                return (
                    getattr(container_status, 'name', '') or '',
                    reason,
                    getattr(container_status, 'restart_count', 0) or 0,
                )
        return None

    @staticmethod
    def _env_name_value(item):
        if isinstance(item, dict):
            return item.get('name'), item.get('value')
        return getattr(item, 'name', None), getattr(item, 'value', None)

    @classmethod
    def _package_urls_from_containers(cls, containers):
        urls = set()
        for container in containers or []:
            if isinstance(container, dict):
                env_list = container.get('env') or []
            else:
                env_list = getattr(container, 'env', None) or []
            for item in env_list:
                name, value = cls._env_name_value(item)
                if name == 'PACKAGE_URL' and value:
                    urls.add(value)
        return urls

    @classmethod
    def _pod_init_package_urls(cls, pod):
        spec = getattr(pod, 'spec', None)
        if not spec:
            return set()
        if isinstance(spec, dict):
            inits = spec.get('initContainers') or spec.get('init_containers') or []
        else:
            inits = (getattr(spec, 'init_containers', None)
                     or getattr(spec, 'initContainers', None)
                     or [])
        return cls._package_urls_from_containers(inits)

    @classmethod
    def _template_init_package_urls(cls, resource_template):
        try:
            inits = (((resource_template or {}).get('spec') or {})
                     .get('template', {}).get('spec', {}).get('initContainers')) or []
        except AttributeError:
            return set()
        return cls._package_urls_from_containers(inits)

    @classmethod
    def _stale_not_ready_template(cls, pod, desired_images=None, desired_package_urls=None):
        """Reason string if a NotReady Pod is still on the previous apply template.

        OrderedReady RollingUpdate will not replace an unhealthy Pod, even when
        the StatefulSet spec already points at a new image / conf package.
        """
        if cls._is_pod_ready(pod):
            return None
        return cls._previous_template_reason(
            pod, desired_images=desired_images,
            desired_package_urls=desired_package_urls)

    @classmethod
    def _previous_template_reason(cls, pod, desired_images=None, desired_package_urls=None):
        """Why this Pod is still on the previous apply, or None if it matches.

        A Ready Pod on the old image is left running by Deployment RollingUpdate
        until the new Pod is Available. It must not be treated as a failure of
        the new apply, and it also must not satisfy the new apply's readiness.
        """
        if desired_images:
            pod_images = cls._pod_main_images(pod)
            desired = set(desired_images)
            if pod_images and pod_images != desired:
                return 'image %s != %s' % (
                    ','.join(sorted(pod_images)),
                    ','.join(sorted(desired)),
                )
        if desired_package_urls:
            pod_urls = cls._pod_init_package_urls(pod)
            desired_urls = set(desired_package_urls)
            if pod_urls and pod_urls != desired_urls:
                return 'PACKAGE_URL mismatch'
        return None

    def _is_previous_or_terminating_pod(self, pod, desired_images=None,
                                        desired_package_urls=None):
        if not pod or self._is_pod_terminating(pod):
            return True
        return self._previous_template_reason(
            pod, desired_images=desired_images,
            desired_package_urls=desired_package_urls) is not None

    def _retain_current_pod_infos(self, pod_infos, pods, desired_images,
                                  desired_package_urls):
        """Drop terminating and previous-template Pods from a readiness/CMDB list."""
        items = getattr(pods, 'items', None) if pods else None
        if not items:
            return pod_infos
        by_name = {}
        for pod in items:
            name = getattr(getattr(pod, 'metadata', None), 'name', None)
            if name:
                by_name[name] = pod
        kept = []
        for info in pod_infos:
            pod = by_name.get(info.get('name'))
            if pod is not None and self._is_previous_or_terminating_pod(
                    pod, desired_images, desired_package_urls):
                LOG.info('Ignoring Pod %s during readiness check '
                         '(terminating or previous template)', info.get('name'))
                continue
            kept.append(info)
        return kept

    @staticmethod
    def _container_image(container):
        if isinstance(container, dict):
            return container.get('image') or ''
        return getattr(container, 'image', None) or ''

    @classmethod
    def _pod_main_images(cls, pod):
        spec = getattr(pod, 'spec', None)
        containers = getattr(spec, 'containers', None) if spec else None
        return {cls._container_image(container) for container in (containers or [])
                if cls._container_image(container)}

    @classmethod
    def _template_main_images(cls, resource_template):
        try:
            containers = (((resource_template or {}).get('spec') or {})
                          .get('template', {}).get('spec', {}).get('containers')) or []
        except AttributeError:
            return set()
        return {cls._container_image(container) for container in containers
                if cls._container_image(container)}

    def _delete_stuck_pods_blocking_rollout(self, k8s_client, resource_name, namespace,
                                            replicas, desired_images=None,
                                            desired_package_urls=None):
        """Delete never-Ready / stale-template Pods so OrderedReady can roll.

        ImagePullBackOff / CrashLoopBackOff (and similar waiting reasons) never
        become Ready. A Running-but-not-Ready Pod on the *previous* image or
        conf PACKAGE_URL also deadlocks OrderedReady: the controller waits for
        Ready before applying the new template. Delete once; it recreates from
        the latest spec. Ready Pods and NotReady Pods already on the new
        template are left alone.
        """
        deleted = []
        pods = []
        label_selector = '%s=%s' % (const.Tag.POD_AUTO_TAG, resource_name)
        try:
            pod_list = k8s_client.list_pod(namespace, label_selector=label_selector)
            if pod_list and pod_list.items:
                pods = list(pod_list.items)
        except Exception as exc:
            LOG.warning('[RollingUpdate] Failed to list pods for %s: %s',
                        resource_name, str(exc))
        if not pods:
            for index in range(int(replicas or 1)):
                pod_name = '%s-%d' % (resource_name, index)
                try:
                    pod = k8s_client.get_pod(pod_name, namespace)
                    if pod:
                        pods.append(pod)
                except Exception as exc:
                    LOG.warning('[RollingUpdate] Failed to check Pod %s: %s',
                                pod_name, str(exc))
        for pod in pods:
            pod_name = getattr(getattr(pod, 'metadata', None), 'name', '') or ''
            try:
                if not pod or self._is_pod_terminating(pod):
                    continue
                stuck = self._find_stuck_waiting(pod)
                stale = self._stale_not_ready_template(
                    pod, desired_images=desired_images,
                    desired_package_urls=desired_package_urls)
                if stuck:
                    container_name, reason, restart_count = stuck
                    LOG.warning(
                        '[RollingUpdate] Pod %s/%s container "%s" is in %s '
                        '(restarts=%d), deleting to unblock RollingUpdate.',
                        namespace, pod_name, container_name, reason, restart_count,
                    )
                elif stale:
                    LOG.warning(
                        '[RollingUpdate] Pod %s/%s is not Ready and still on '
                        'old template (%s), deleting to unblock RollingUpdate.',
                        namespace, pod_name, stale,
                    )
                else:
                    continue
                k8s_client.delete_pod(pod_name, namespace)
                deleted.append(pod_name)
            except Exception as exc:
                LOG.warning('[RollingUpdate] Failed to check/delete Pod %s: %s',
                            pod_name, str(exc))
        if deleted:
            LOG.info('[RollingUpdate] Deleted %d stuck pod(s): %s. '
                     '%s will recreate them with the new template.',
                     len(deleted), deleted, self.workload_kind)
        else:
            LOG.info('[RollingUpdate] No stuck never-Ready pods found, '
                     'RollingUpdate proceeds normally.')
        return deleted
    
    def _check_pod_failures(self, k8s_client, statefulset_name, namespace, desired_images=None):
        """检查 Pod 是否有创建失败的情况
        
        Args:
            k8s_client: Kubernetes 客户端
            statefulset_name: StatefulSet 名称
            namespace: 命名空间
            desired_images: 本次 apply 的主容器镜像集合。若 Pod 仍使用旧镜像，
                视为滚动更新尚未完成，不把旧错误当成本次部署的致命失败。
        
        Returns:
            tuple: (has_fatal_error: bool, error_message: str or None)
        """
        try:
            label_selector = f'{const.Tag.POD_AUTO_TAG}={statefulset_name}'
            pod_list = k8s_client.list_pod(namespace, label_selector=label_selector)
            
            if not pod_list or not pod_list.items:
                LOG.warning('No pods found for StatefulSet %s, may still be creating', statefulset_name)
                return False, None
            
            # 定义致命错误状态（需要立即退出的）
            FATAL_REASONS = {
                'ImagePullBackOff': 'Image cannot be pulled',
                'ErrImagePull': 'Failed to pull image',
                'CreateContainerConfigError': 'Container configuration error',
                'InvalidImageName': 'Invalid image name',
            }
            
            # CrashLoopBackOff 需要检查重启次数（避免误判暂时性失败）
            CRASH_THRESHOLD = 3  # 重启3次以上才判定为致命错误
            
            for pod in pod_list.items:
                pod_name = pod.metadata.name
                if self._is_pod_terminating(pod):
                    LOG.info('Skipping terminating Pod %s during failure check', pod_name)
                    continue
                if desired_images:
                    pod_images = self._pod_main_images(pod)
                    if pod_images and pod_images != set(desired_images):
                        LOG.warning(
                            'Skipping stale Pod %s during failure check '
                            '(pod images %s != desired %s)',
                            pod_name, pod_images, desired_images)
                        continue
                phase = pod.status.phase if pod.status else 'Unknown'
                
                # 检查 Pod Phase 失败状态
                if phase == 'Failed':
                    error_msg = self._build_pod_failure_detail(pod)
                    if self._is_recoverable_failed_pod(pod):
                        LOG.warning('Recoverable Failed Pod detected, keep waiting: %s', error_msg)
                        continue
                    LOG.error('❌ %s - exiting immediately', error_msg)
                    return True, error_msg
                
                # 检查容器状态
                if pod.status and pod.status.container_statuses:
                    for container_status in pod.status.container_statuses:
                        container_name = container_status.name
                        
                        # 检查 Waiting 状态
                        if container_status.state and container_status.state.waiting:
                            reason = container_status.state.waiting.reason
                            message = container_status.state.waiting.message or ''
                            
                            # 检查是否是致命错误（镜像拉取失败、配置错误等）
                            if reason in FATAL_REASONS:
                                error_msg = (f"Pod {pod_name}, Container {container_name}: "
                                           f"{reason} - {message}")
                                LOG.error('❌ %s - exiting immediately', error_msg)
                                return True, error_msg
                            
                            # 检查 CrashLoopBackOff（需要验证重启次数）
                            if reason == 'CrashLoopBackOff':
                                restart_count = container_status.restart_count or 0
                                LOG.error('❌ Pod %s, Container %s: %s (restarts: %d) - %s',
                                        pod_name, container_name, reason, restart_count, message)
                                
                                # 重启次数达到阈值，判定为致命错误
                                if restart_count >= CRASH_THRESHOLD:
                                    error_msg = (f"Pod {pod_name}, Container {container_name}: "
                                               f"CrashLoopBackOff with {restart_count} restarts - {message}")
                                    LOG.error('🔥 Fatal: %s - exiting immediately', error_msg)
                                    return True, error_msg
        
        except Exception as e:
            LOG.warning('Failed to check pod failures: %s', str(e))
            return False, None
        
        return False, None  # 没有致命错误
    
    def _get_pod_failure_details(self, k8s_client, statefulset_name, namespace):
        """获取 Pod 失败的详细信息
        
        Args:
            k8s_client: Kubernetes 客户端
            statefulset_name: StatefulSet 名称
            namespace: 命名空间
        
        Returns:
            str: Pod 失败的详细描述
        """
        try:
            label_selector = f'{const.Tag.POD_AUTO_TAG}={statefulset_name}'
            pod_list = k8s_client.list_pod(namespace, label_selector=label_selector)
            
            if not pod_list or not pod_list.items:
                return "No pods found"
            
            errors = []
            for pod in pod_list.items:
                pod_name = pod.metadata.name
                phase = pod.status.phase if pod.status else 'Unknown'
                
                if phase != 'Running':
                    errors.append(self._build_pod_failure_detail(pod))
                
                if pod.status and pod.status.container_statuses:
                    for container_status in pod.status.container_statuses:
                        if container_status.state:
                            if container_status.state.waiting:
                                reason = container_status.state.waiting.reason or 'Unknown'
                                message = container_status.state.waiting.message or ''
                                errors.append(f"{pod_name}/{container_status.name}: {reason} - {message[:100]}")
                            elif container_status.state.terminated:
                                reason = container_status.state.terminated.reason or 'Unknown'
                                exit_code = container_status.state.terminated.exit_code or 0
                                errors.append(f"{pod_name}/{container_status.name}: terminated - {reason} (exit {exit_code})")
            
            return '; '.join(errors) if errors else "Unknown error"
        
        except Exception as e:
            return f"Failed to get details: {str(e)}"

    def _get_pod_logs_summary(self, k8s_client, statefulset_name, namespace, tail_lines=50):
        """
        获取 StatefulSet 下各 Pod 的最近日志（包含当前和上一次容器实例），
        等价于对每个 Pod 执行：
            kubectl logs -n <namespace> <pod> --tail=<tail_lines>
            kubectl logs -n <namespace> <pod> --previous --tail=<tail_lines>

        只在出现故障时调用，结果拼入错误信息供快速定位。
        日志拉取失败不影响主流程，直接跳过对应 Pod。
        """
        try:
            label_selector = f'{const.Tag.POD_AUTO_TAG}={statefulset_name}'
            pod_list = k8s_client.list_pod(namespace, label_selector=label_selector)
            if not pod_list or not pod_list.items:
                return ''

            log_parts = []
            for pod in pod_list.items:
                pod_name = pod.metadata.name
                phase = pod.status.phase if pod.status else 'Unknown'

                # Succeeded 的 Pod 不拉日志（正常退出，无需诊断）
                # Running 但 not-ready（健康检查持续失败）也需要拉当前日志
                if phase == 'Succeeded':
                    continue

                # 判断是否有重启记录，决定是否同时拉 previous 日志
                has_restarts = False
                if pod.status and pod.status.container_statuses:
                    has_restarts = any(
                        (cs.restart_count or 0) > 0
                        for cs in pod.status.container_statuses
                    )

                # 当前容器日志（始终拉取）
                current_log = k8s_client.get_pod_log(
                    pod_name, namespace, previous=False, tail_lines=tail_lines
                )
                # 上一次容器实例日志（仅在有重启记录时有意义）
                previous_log = None
                if has_restarts:
                    previous_log = k8s_client.get_pod_log(
                        pod_name, namespace, previous=True, tail_lines=tail_lines
                    )

                pod_log_lines = [f'--- Pod: {pod_name} (phase={phase}) ---']
                if current_log:
                    pod_log_lines.append(f'[Current logs (last {tail_lines} lines)]:\n{current_log.strip()}')
                if previous_log:
                    pod_log_lines.append(f'[Previous logs (last {tail_lines} lines)]:\n{previous_log.strip()}')
                if not current_log and not previous_log:
                    pod_log_lines.append('[No logs available]')

                log_parts.append('\n'.join(pod_log_lines))

            return '\n\n'.join(log_parts)
        except Exception as e:
            LOG.warning('[StatefulSet] Failed to collect pod logs: %s', str(e))
            return ''

    def _sync_pods_to_cmdb(self, k8s_client, namespace, pod_list, instance_id):
        """同步 Pod 信息到 CMDB"""
        if not instance_id:
            LOG.warning('No instanceId provided, skipping CMDB sync')
            return
        
        try:
            cmdb_client = self._cmdb_entity_client()
            if not cmdb_client:
                return
            
            # 1. 查询 CMDB 中该 instanceId 下的所有 Pod
            query_data = {
                "criteria": {
                    "attrName": const.CmdbAttr.APP_INSTANCE,
                    "op": "eq",
                    "condition": instance_id
                }
            }
            
            LOG.info('Querying CMDB for pods with %s: %s', const.CmdbAttr.APP_INSTANCE, instance_id)
            cmdb_response = cmdb_client.query('wecmdb', const.CmdbCI.POD, query_data)
            
            # 记录 CMDB 响应（用于调试）
            if cmdb_response:
                LOG.info('CMDB response status: %s', cmdb_response.get('status', 'unknown'))
                if cmdb_response.get('data'):
                    LOG.info('CMDB query returned %d pod records', len(cmdb_response['data']))
                else:
                    LOG.warning('CMDB query returned empty data for instanceId: %s', instance_id)
            else:
                LOG.warning('CMDB query returned None for instanceId: %s', instance_id)
            
            # 解析 CMDB 返回的 Pod 列表
            cmdb_pods = {}
            if cmdb_response and cmdb_response.get('data'):
                for idx, pod_data in enumerate(cmdb_response['data']):
                    # 记录第一个 pod 的所有字段（用于调试字段名问题）
                    if idx == 0:
                        LOG.info('CMDB pod record fields: %s', ', '.join(pod_data.keys()) if pod_data else 'empty')
                    
                    pod_code = pod_data.get('code')  # CMDB 字段名：code（Pod 名称）
                    if pod_code:
                        cmdb_pods[pod_code] = {
                            'guid': pod_data.get('guid'),  # CMDB 字段名：guid（记录标识符）
                            'asset_id': pod_data.get('asset_id')  # CMDB 字段名：asset_id（K8s Pod UID）
                        }
                        LOG.info('Found CMDB pod [%d]: code=%s, guid=%s, asset_id=%s', 
                                idx + 1, pod_code, pod_data.get('guid'), pod_data.get('asset_id'))
                    else:
                        LOG.warning('CMDB pod record [%d] has no "code" field: %s', idx + 1, list(pod_data.keys()))
                LOG.info('Total CMDB pod names found: [%s]', ', '.join(cmdb_pods.keys()) if cmdb_pods else 'None')
            
            # 2. 对比 K8s 实际的 Pod 列表，找出需要创建和更新的 Pod
            LOG.info('K8s running pods: %s', ', '.join([p['name'] for p in pod_list]) if pod_list else 'None')
            
            creates = []  # 需要创建的 Pod
            updates = []  # 需要更新的 Pod
            
            for pod_info in pod_list:
                pod_name = pod_info['name']
                pod_id = pod_info['id']
                pod_host_ip = pod_info.get('host_ip', '')  # Pod 所在 Node 的 IP
                pod_ip = (pod_info.get('ip_address') or '').strip()
                
                # 如果 Pod ID 为空，说明 Pod 还没有创建，跳过
                if not pod_id:
                    LOG.info('Pod %s has no ID yet (not created), skipping CMDB sync', pod_name)
                    continue
                
                if pod_name in cmdb_pods:
                    # Pod 已存在于 CMDB，检查是否需要更新
                    cmdb_pod = cmdb_pods[pod_name]
                    update_data = {
                        'guid': cmdb_pod['guid'],  # CMDB 字段名：guid（记录标识符）
                    }
                    if cmdb_pod['asset_id'] != pod_id:
                        update_data['asset_id'] = pod_id  # CMDB 字段名：asset_id（新的 K8s Pod UID）
                    self._fill_pod_cmdb_runtime_fields(
                        cmdb_client, update_data, pod_name, pod_ip, pod_host_ip)
                    if len(update_data) > 1:
                        updates.append(update_data)
                        LOG.info('Pod %s will update CMDB (asset_id: %s -> %s, ip_address: %s, host_ip: %s)',
                                 pod_name, cmdb_pod['asset_id'], pod_id, pod_ip or 'N/A', pod_host_ip or 'N/A')
                    else:
                        LOG.debug('Pod %s ID unchanged: %s', pod_name, pod_id)
                else:
                    # Pod 不存在于 CMDB，需要创建
                    create_data = {
                        'code': pod_name,  # CMDB 字段名：code（Pod 名称）
                        'asset_id': pod_id,  # CMDB 字段名：asset_id（K8s Pod UID）
                        const.CmdbAttr.APP_INSTANCE: instance_id
                    }
                    self._fill_pod_cmdb_runtime_fields(
                        cmdb_client, create_data, pod_name, pod_ip, pod_host_ip)
                    creates.append(create_data)
                    LOG.info('Pod %s (ID: %s, ip_address: %s, host_ip: %s) not found in CMDB, will create',
                             pod_name, pod_id, pod_ip or 'N/A', pod_host_ip or 'N/A')
            
            # 3. 批量创建和更新 CMDB
            if creates:
                LOG.info('Creating %d new pods in CMDB', len(creates))
                try:
                    cmdb_client.create('wecmdb', const.CmdbCI.POD, creates)
                    LOG.info('Successfully created %d pods in CMDB', len(creates))
                except Exception as e:
                    LOG.error('Failed to create pods in CMDB: %s', str(e))
            
            if updates:
                LOG.info('Updating %d existing pods in CMDB', len(updates))
                try:
                    cmdb_client.update('wecmdb', const.CmdbCI.POD, updates)
                    LOG.info('Successfully updated %d pods in CMDB', len(updates))
                except Exception as e:
                    LOG.error('Failed to update pods in CMDB: %s', str(e))
            
            if not creates and not updates:
                LOG.info('All pods in sync with CMDB, no changes needed')
                
        except Exception as e:
            LOG.error('Failed to sync pods to CMDB: %s', str(e))
            # 不抛出异常，避免影响主流程

    def _cmdb_entity_client(self):
        """Build a subsystem-authenticated WeCMDB entity client. Returns None if unconfigured."""
        from wecubek8s.common import wecmdb
        from wecubek8s.common import wecube

        cmdb_server = CONF.wecube.base_url if getattr(CONF, 'wecube', None) else None
        if not cmdb_server:
            LOG.warning('CMDB base_url not configured, skipping CMDB sync')
            return None
        wecube_client = wecube.WeCubeClient(cmdb_server, None)
        subsystem_token = wecube_client.login_subsystem(set_self=False)
        LOG.info('Using subsystem token for CMDB operations (token prefix: %s...)',
                 subsystem_token[:20] if subsystem_token else 'None')
        return wecmdb.EntityClient(cmdb_server, subsystem_token)

    def _query_cmdb_guid(self, cmdb_client, ci_name, attr_name, condition):
        if not condition:
            return None
        try:
            response = cmdb_client.query('wecmdb', ci_name, {
                'criteria': {
                    'attrName': attr_name,
                    'op': 'eq',
                    'condition': condition
                }
            })
            if response and response.get('data'):
                return response['data'][0].get('guid')
        except Exception as e:
            LOG.warning('Failed to query CMDB %s by %s=%s: %s', ci_name, attr_name, condition, str(e))
        return None

    def _cmdb_ref_guid(self, value):
        if not value:
            return None
        if isinstance(value, dict):
            return value.get('guid') or value.get('guidPath')
        return value

    def _resolve_service_ports(self, data):
        return api_utils.resolve_workload_service_ports(data)

    def _port_service_base_name(self, data):
        return api_utils.port_service_base_name(data)

    def _port_service_name(self, base_name, port, protocol='TCP'):
        return api_utils.build_port_service_name(base_name, port, protocol)

    def _workload_pod_selector(self, data, resource_name):
        selector = api_utils.convert_tag(data.get('pod_tags', []))
        selector[const.Tag.POD_AUTO_TAG] = resource_name
        selector[const.Tag.POD_AFFINITY_TAG] = resource_name
        return selector

    def _port_service_result(self, cluster_info, service_obj, svc_name, port, protocol, service_type):
        uid = ''
        cluster_ip = None
        if service_obj is not None:
            uid = getattr(service_obj.metadata, 'uid', None) or ''
            cluster_ip = getattr(service_obj.spec, 'cluster_ip', None)
            if cluster_ip == 'None':
                cluster_ip = None
        cluster_id = (cluster_info or {}).get('id', '')
        asset_id = '%s_%s' % (cluster_id, uid) if cluster_id and uid else uid
        return {
            'name': svc_name,
            'port': int(port),
            'protocol': protocol or 'TCP',
            'cluster_ip': cluster_ip,
            'uid': uid,
            'asset_id': asset_id,
            'service_type': service_type or 'ClusterIP',
            'cluster_ip_mode': 'AUTO'
        }

    def _apply_clusterip_service_body(self, k8s_client, namespace, body):
        svc_name = body['metadata']['name']
        exists = k8s_client.get_service(svc_name, namespace)
        if exists is None:
            created = k8s_client.create_service(namespace, body)
            LOG.info('Created port Service %s/%s', namespace, svc_name)
            return created
        body['metadata']['resourceVersion'] = exists.metadata.resource_version
        existing_ip = getattr(exists.spec, 'cluster_ip', None)
        if existing_ip and existing_ip != 'None':
            body['spec']['clusterIP'] = existing_ip
        updated = k8s_client.update_service(svc_name, namespace, body)
        LOG.info('Updated port Service %s/%s', namespace, svc_name)
        return updated

    def _cleanup_stale_port_services(self, k8s_client, namespace, resource_name, desired_names):
        label_selector = '%s=%s,%s=port' % (
            const.Tag.WORKLOAD_NAME_TAG,
            api_utils.escape_label_value(resource_name),
            const.Tag.SERVICE_ROLE_TAG
        )
        try:
            listed = k8s_client.list_service(namespace, label_selector=label_selector)
        except Exception as e:
            LOG.warning('Failed to list port Services for cleanup (%s): %s', label_selector, str(e))
            return
        if not listed or not listed.items:
            return
        desired = set(desired_names)
        for svc in listed.items:
            name = svc.metadata.name
            if name in desired:
                continue
            try:
                LOG.info('Deleting stale port Service %s/%s', namespace, name)
                k8s_client.delete_service(name, namespace)
            except Exception as e:
                LOG.warning('Failed to delete stale port Service %s/%s: %s', namespace, name, str(e))

    def _cleanup_legacy_multiport_service(self, k8s_client, data, desired_names, keep_names=None):
        """Remove the old one-Service-all-ports objects (-lb / bare name) when they are not kept."""
        namespace = data['namespace']
        keep = set(desired_names or [])
        if keep_names:
            keep.update(keep_names)
        try:
            base_name = self._port_service_base_name(data)
        except Exception as e:
            LOG.warning('Skip legacy Service cleanup, invalid base name: %s', str(e))
            return
        candidates = [base_name + '-lb']
        if self.workload_kind != 'StatefulSet':
            candidates.append(base_name)
        for name in candidates:
            if name in keep:
                continue
            try:
                exists = k8s_client.get_service(name, namespace)
            except Exception as e:
                LOG.warning('Failed to query legacy Service %s/%s: %s', namespace, name, str(e))
                continue
            if exists is None:
                continue
            try:
                LOG.info('Deleting legacy multi-port Service %s/%s', namespace, name)
                k8s_client.delete_service(name, namespace)
            except Exception as e:
                LOG.warning('Failed to delete legacy Service %s/%s: %s', namespace, name, str(e))

    def _ensure_port_services(self, k8s_client, data, resource_name, cluster_info, keep_names=None):
        """Create one ClusterIP Service per port. Headless Services are not created here."""
        service_ports = self._resolve_service_ports(data)
        if not service_ports:
            self._cleanup_stale_port_services(k8s_client, data['namespace'], resource_name, [])
            self._cleanup_legacy_multiport_service(k8s_client, data, [], keep_names=keep_names)
            return []

        namespace = data['namespace']
        base_name = self._port_service_base_name(data)
        selector = self._workload_pod_selector(data, resource_name)
        service_type = data.get('serviceType') or 'ClusterIP'
        session_affinity = data.get('sessionAffinity')
        results = []
        desired_names = []

        for idx, port_cfg in enumerate(service_ports):
            port = int(port_cfg['port'])
            protocol = port_cfg.get('protocol') or 'TCP'
            svc_name = self._port_service_name(base_name, port, protocol)
            desired_names.append(svc_name)
            service_resource_id = '%s-svc-%s' % (data.get('correlation_id', resource_name), port)
            if str(protocol).upper() != 'TCP':
                service_resource_id += '-%s' % str(protocol).lower()
            labels = api_utils.convert_tag(data.get('service_tags', data.get('tags', [])))
            labels[const.Tag.SERVICE_ID_TAG] = api_utils.escape_label_value(service_resource_id)
            labels[const.Tag.SERVICE_ROLE_TAG] = 'port'
            labels[const.Tag.WORKLOAD_NAME_TAG] = api_utils.escape_label_value(resource_name)
            port_name = port_cfg.get('name')
            if not port_name:
                port_name = '%s-%s' % (str(protocol).lower(), port)
                if len(port_name) > 15:
                    port_name = 'port-%d' % idx
            spec_port = {
                'name': port_name,
                'port': port,
                'targetPort': port_cfg.get('targetPort', port),
                'protocol': protocol
            }
            if port_cfg.get('nodePort'):
                spec_port['nodePort'] = int(port_cfg['nodePort'])
            body = {
                'apiVersion': 'v1',
                'kind': 'Service',
                'metadata': {
                    'labels': labels,
                    'name': svc_name
                },
                'spec': {
                    'type': service_type,
                    'selector': selector,
                    'ports': [spec_port]
                }
            }
            if session_affinity:
                body['spec']['sessionAffinity'] = session_affinity
            created = self._apply_clusterip_service_body(k8s_client, namespace, body)
            if created is None:
                created = k8s_client.get_service(svc_name, namespace)
            results.append(self._port_service_result(
                cluster_info, created, svc_name, port, protocol, service_type))

        self._cleanup_stale_port_services(k8s_client, namespace, resource_name, desired_names)
        self._cleanup_legacy_multiport_service(k8s_client, data, desired_names, keep_names=keep_names)
        return results

    def _delete_port_services(self, k8s_client, data, resource_name):
        """Delete per-port ClusterIP Services created for this workload. Does not touch Headless."""
        namespace = data.get('namespace', 'default')
        deleted = []
        label_selector = '%s=%s,%s=port' % (
            const.Tag.WORKLOAD_NAME_TAG,
            api_utils.escape_label_value(resource_name),
            const.Tag.SERVICE_ROLE_TAG
        )
        try:
            listed = k8s_client.list_service(namespace, label_selector=label_selector)
            if listed and listed.items:
                for svc in listed.items:
                    name = svc.metadata.name
                    LOG.info('Deleting port Service %s/%s', namespace, name)
                    k8s_client.delete_service(name, namespace)
                    deleted.append(name)
        except Exception as e:
            LOG.warning('Failed to list/delete port Services by label %s: %s', label_selector, str(e))

        # Reconstruct names from current apply input when labels are missing (legacy / partial).
        try:
            base_name = self._port_service_base_name(data)
            for port_cfg in self._resolve_service_ports(data):
                name = self._port_service_name(base_name, port_cfg['port'], port_cfg.get('protocol') or 'TCP')
                if name in deleted:
                    continue
                exists = k8s_client.get_service(name, namespace)
                if exists is not None:
                    LOG.info('Deleting port Service %s/%s', namespace, name)
                    k8s_client.delete_service(name, namespace)
                    deleted.append(name)
            lb_name = api_utils.escape_service_name(base_name + '-lb')
            if lb_name not in deleted:
                exists_lb = k8s_client.get_service(lb_name, namespace)
                if exists_lb is not None:
                    LOG.info('Deleting legacy LoadBalancer Service %s/%s', namespace, lb_name)
                    k8s_client.delete_service(lb_name, namespace)
                    deleted.append(lb_name)
            if self.workload_kind != 'StatefulSet' and base_name not in deleted:
                exists_bare = k8s_client.get_service(base_name, namespace)
                if exists_bare is not None:
                    LOG.info('Deleting legacy Service %s/%s', namespace, base_name)
                    k8s_client.delete_service(base_name, namespace)
                    deleted.append(base_name)
        except Exception as e:
            LOG.warning('Failed to delete reconstructed port Services: %s', str(e))
        return deleted

    def _sync_services_to_cmdb(self, service_list, data, instance_id):
        """Write one k8s_service CI per ClusterIP port Service. Does not write Ingress."""
        if not instance_id:
            LOG.warning('No instanceId provided, skipping Service CMDB sync')
            return
        if not service_list:
            LOG.info('No port Services to sync to CMDB')
            return
        try:
            cmdb_client = self._cmdb_entity_client()
            if not cmdb_client:
                return

            namespace_name = data.get('namespace') or 'default'
            namespace_guid = self._query_cmdb_guid(
                cmdb_client, const.CmdbCI.NAMESPACE, 'code', namespace_name)
            if not namespace_guid:
                namespace_guid = self._query_cmdb_guid(
                    cmdb_client, const.CmdbCI.NAMESPACE, 'key_name', namespace_name)
            if not namespace_guid:
                LOG.error('CMDB namespace CI not found for %s, skip Service writeback', namespace_name)
                return

            unit_guid = None
            try:
                workload_resp = cmdb_client.query('wecmdb', const.CmdbCI.WORKLOAD, {
                    'criteria': {
                        'attrName': 'guid',
                        'op': 'eq',
                        'condition': instance_id
                    }
                })
                if workload_resp and workload_resp.get('data'):
                    unit_guid = self._cmdb_ref_guid(workload_resp['data'][0].get('unit'))
            except Exception as e:
                LOG.warning('Failed to query workload %s for unit: %s', instance_id, str(e))

            query_data = {
                'criteria': {
                    'attrName': const.CmdbAttr.SERVICE_WORKLOAD,
                    'op': 'eq',
                    'condition': instance_id
                }
            }
            LOG.info('Querying CMDB for services with %s: %s',
                     const.CmdbAttr.SERVICE_WORKLOAD, instance_id)
            cmdb_response = cmdb_client.query('wecmdb', const.CmdbCI.SERVICE, query_data)
            cmdb_services = {}
            if cmdb_response and cmdb_response.get('data'):
                for svc_data in cmdb_response['data']:
                    svc_code = svc_data.get('code')
                    if svc_code:
                        cmdb_services[svc_code] = svc_data

            creates = []
            updates = []
            for svc in service_list:
                svc_name = svc.get('name')
                asset_id = svc.get('asset_id')
                if not svc_name or not asset_id:
                    LOG.info('Service %s has no name/asset_id yet, skipping CMDB sync', svc_name)
                    continue
                payload = {
                    'code': svc_name,
                    'asset_id': asset_id,
                    'service_type': svc.get('service_type') or 'ClusterIP',
                    'cluster_ip_mode': svc.get('cluster_ip_mode') or 'AUTO',
                    'port': str(svc.get('port')),
                    const.CmdbAttr.SERVICE_NAMESPACE: namespace_guid,
                    const.CmdbAttr.SERVICE_WORKLOAD: instance_id
                }
                if svc.get('cluster_ip'):
                    payload['cluster_ip'] = svc['cluster_ip']
                if unit_guid:
                    payload[const.CmdbAttr.SERVICE_UNIT] = unit_guid

                existing = cmdb_services.get(svc_name)
                if existing:
                    update_data = {'guid': existing.get('guid')}
                    changed = False
                    for key, value in payload.items():
                        current = existing.get(key)
                        if key in (const.CmdbAttr.SERVICE_NAMESPACE, const.CmdbAttr.SERVICE_WORKLOAD,
                                   const.CmdbAttr.SERVICE_UNIT):
                            current = self._cmdb_ref_guid(current) or current
                        if current != value:
                            update_data[key] = value
                            changed = True
                    if changed:
                        updates.append(update_data)
                        LOG.info('Service %s will update in CMDB (asset_id=%s, port=%s)',
                                 svc_name, asset_id, payload['port'])
                    else:
                        LOG.debug('Service %s already in sync with CMDB', svc_name)
                else:
                    creates.append(payload)
                    LOG.info('Service %s (asset_id=%s, port=%s) not found in CMDB, will create',
                             svc_name, asset_id, payload['port'])

            if creates:
                LOG.info('Creating %d new services in CMDB', len(creates))
                try:
                    cmdb_client.create('wecmdb', const.CmdbCI.SERVICE, creates)
                    LOG.info('Successfully created %d services in CMDB', len(creates))
                except Exception as e:
                    LOG.error('Failed to create services in CMDB: %s', str(e))
            if updates:
                LOG.info('Updating %d existing services in CMDB', len(updates))
                try:
                    cmdb_client.update('wecmdb', const.CmdbCI.SERVICE, updates)
                    LOG.info('Successfully updated %d services in CMDB', len(updates))
                except Exception as e:
                    LOG.error('Failed to update services in CMDB: %s', str(e))
            if not creates and not updates:
                LOG.info('All services in sync with CMDB, no changes needed')
        except Exception as e:
            LOG.error('Failed to sync services to CMDB: %s', str(e))

    def _service_apply_outputs(self, service_list):
        if not service_list:
            return None, '', ''
        cluster_ips = [str(s['cluster_ip']) for s in service_list if s.get('cluster_ip')]
        ports = [str(s['port']) for s in service_list if s.get('port') is not None]
        names = [s['name'] for s in service_list if s.get('name')]
        cluster_ip = cluster_ips[0] if len(cluster_ips) == 1 else (';'.join(cluster_ips) if cluster_ips else None)
        return cluster_ip, ';'.join(ports), ';'.join(names)

    def _parse_wait_for_ready(self, data):
        wait_raw = data.get('wait_for_ready', 'true')
        if wait_raw is None or str(wait_raw).strip() == '':
            return True
        if isinstance(wait_raw, bool):
            return wait_raw
        return str(wait_raw).strip().lower() == 'true'

    def _get_workload(self, k8s_client, resource_name, namespace):
        raise NotImplementedError

    def _rollout_progress(self, resource, replicas):
        """Return (ready, updated, complete, extra_log)."""
        raise NotImplementedError

    def _resource_name_from_data(self, data):
        return api_utils.escape_name(data['name'])

    def _inject_app_timezone(self, pod_spec_envs):
        app_timezone = getattr(CONF, 'app_timezone', '') or ''
        if not app_timezone:
            return
        has_tz = any(env.get('name') == 'TZ' for env in pod_spec_envs)
        if not has_tz:
            pod_spec_envs.append({'name': 'TZ', 'value': app_timezone})
            LOG.info('Auto-injected TZ=%s from system parameter KUBERNETES_APP_TIMEZONE',
                     app_timezone)

    def _build_wecube_annotations(self, data):
        """Return (resource_annotations, pod_annotations) for apply templates."""
        from wecubek8s.common import utils
        pod_annotations = {}
        resource_annotations = {}
        user_token = utils.get_token()
        if user_token:
            pod_annotations['wecube.io/creator-token'] = user_token
            LOG.info('Adding creator token to Pod annotations for CMDB access (token prefix: %s...)',
                     user_token[:20])
        pod_annotations['wecube.io/created-by'] = 'api'
        LOG.info('Marking Pod as created by API to prevent duplicate orchestration notifications')
        if data.get('instanceId'):
            resource_annotations['wecube.io/app-instance'] = data['instanceId']
            pod_annotations['wecube.io/app-instance'] = data['instanceId']
            LOG.info('Adding app-instance to %s annotations: %s',
                     self.workload_kind, data['instanceId'])
        user_annotations_list = data.get('annotations') or []
        user_annotations = {}
        if user_annotations_list:
            for item in user_annotations_list:
                if isinstance(item, dict):
                    user_annotations.update(item)
            if user_annotations:
                resource_annotations.update(user_annotations)
                pod_annotations.update(user_annotations)
                LOG.info('Merged %d user-defined annotations into %s and Pod annotations: %s',
                         len(user_annotations), self.workload_kind, list(user_annotations.keys()))
        return resource_annotations, pod_annotations

    def _wait_for_workload_ready(self, k8s_client, resource_name, namespace, data,
                                 resource_template):
        replicas = int(data.get('replicas', 1))
        if not self._parse_wait_for_ready(data):
            LOG.info('Skipping Pod readiness wait (wait_for_ready=false)')
            return
        kind = self.workload_kind
        LOG.info('Waiting for %s Pods to be ready (replicas: %d)...', kind, replicas)
        pod_ready_timeout = self._get_pod_ready_timeout(data)
        check_interval = 5
        max_attempts = pod_ready_timeout // check_interval
        desired_images = self._template_main_images(resource_template)

        for attempt in range(1, max_attempts + 1):
            time.sleep(check_interval)
            try:
                resource = self._get_workload(k8s_client, resource_name, namespace)
                ready_replicas, updated_replicas, rollout_complete, extra = self._rollout_progress(
                    resource, replicas)
                LOG.info('[Wait %d/%d] %s status: ready=%d/%d, updated=%d/%d%s',
                         attempt, max_attempts, kind,
                         ready_replicas, replicas, updated_replicas, replicas,
                         (', ' + extra) if extra else '')
                if ready_replicas >= replicas and rollout_complete:
                    LOG.info('All Pods are ready and updated! (%d/%d)', ready_replicas, replicas)
                    if self._validate_pod_health(k8s_client, resource_name, namespace, replicas):
                        LOG.info('Pod health validation passed!')
                        return
                    LOG.warning('Pod health validation failed, continuing to wait...')
                else:
                    LOG.info('Still waiting: %d/%d replicas ready', ready_replicas, replicas)
                    if attempt > 6:
                        has_fatal_error, error_message = self._check_pod_failures(
                            k8s_client, resource_name, namespace,
                            desired_images=desired_images)
                        if has_fatal_error:
                            elapsed_time = attempt * check_interval
                            LOG.error('Fatal Pod error detected after %d seconds: %s',
                                      elapsed_time, error_message)
                            raise exceptions.PluginError(
                                message=_('%(kind)s Pod failed to start: %(error)s '
                                          '(detected after %(time)ds, max wait: %(timeout)ds)') % {
                                    'kind': kind,
                                    'error': error_message,
                                    'time': elapsed_time,
                                    'timeout': pod_ready_timeout
                                }
                            )
            except exceptions.PluginError:
                raise
            except Exception as e:
                LOG.warning('[Wait %d/%d] Failed to check %s status: %s',
                            attempt, max_attempts, kind, str(e))
        else:
            resource = self._get_workload(k8s_client, resource_name, namespace)
            ready_replicas, updated_replicas, rollout_complete, extra = self._rollout_progress(
                resource, replicas)
            # ready>=replicas 不足以结束等待：滚动更新里旧 Pod 仍会计入 ready，
            # 新 Pod 未 Available、旧副本还没退出时必须继续算超时失败。
            if ready_replicas < replicas or not rollout_complete:
                error_msg = self._get_pod_failure_details(k8s_client, resource_name, namespace)
                LOG.error('Timeout waiting for Pods to be ready: ready=%d/%d updated=%d/%d '
                          'after %d seconds%s',
                          ready_replicas, replicas, updated_replicas, replicas,
                          pod_ready_timeout, (', ' + extra) if extra else '')
                LOG.error('Pod failure details: %s', error_msg)
                pod_logs = self._get_pod_logs_summary(k8s_client, resource_name, namespace)
                if pod_logs:
                    LOG.error('Pod logs for failed pods:\n%s', pod_logs)
                    full_details = '%s\n\nPod Logs:\n%s' % (error_msg, pod_logs)
                else:
                    full_details = error_msg
                raise exceptions.PluginError(
                    message=_('%(kind)s created but Pods failed to become ready within %(timeout)ds. '
                              'Ready: %(ready)d/%(expected)d, updated: %(updated)d/%(expected)d%(extra)s. '
                              'Details: %(details)s') % {
                        'kind': kind,
                        'timeout': pod_ready_timeout,
                        'ready': ready_replicas,
                        'updated': updated_replicas,
                        'expected': replicas,
                        'extra': (', ' + extra) if extra else '',
                        'details': full_details
                    }
                )

    def _list_workload_pod_infos(self, k8s_client, resource_name, namespace, cluster_info):
        label_selector = '%s=%s' % (const.Tag.POD_AUTO_TAG, resource_name)
        pods = k8s_client.list_pod(namespace, label_selector=label_selector)
        pod_list = []
        cluster_id = (cluster_info or {}).get('id', '')
        if pods and pods.items:
            for pod in pods.items:
                pod_uid = pod.metadata.uid if pod.metadata.uid else ''
                asset_id = '%s_%s' % (cluster_id, pod_uid) if cluster_id and pod_uid else (pod_uid or '')
                host_ip = ''
                pod_ip = ''
                if pod.status:
                    host_ip = getattr(pod.status, 'host_ip', None) or ''
                    pod_ip = getattr(pod.status, 'pod_ip', None) or ''
                pod_list.append({
                    'name': pod.metadata.name,
                    'id': asset_id,
                    'host_ip': host_ip,
                    'ip_address': pod_ip
                })
        return pod_list, pods, label_selector

    def _ordinal_pod_placeholders(self, resource_name, replicas):
        return [{'name': '%s-%d' % (resource_name, i), 'id': '', 'host_ip': '', 'ip_address': ''}
                for i in range(int(replicas or 1))]

    def _collect_sync_and_mark_pods(self, k8s_client, cluster_info, data, resource_name, resource_id,
                                    resource_template=None):
        """Collect running pods, wait for UID/host_ip, sync CMDB, mark watcher cache."""
        kind = self.workload_kind
        replicas = int(data.get('replicas', 1))
        namespace = data['namespace']
        desired_images = self._template_main_images(resource_template)
        desired_package_urls = self._template_init_package_urls(resource_template)
        try:
            pod_list, live_pods, label_selector = self._list_workload_pod_infos(
                k8s_client, resource_name, namespace, cluster_info)
            pod_list = self._retain_current_pod_infos(
                pod_list, live_pods, desired_images, desired_package_urls)
            if pod_list:
                LOG.info('Found %d pods for %s %s in namespace %s (some may not have UID yet)',
                         len(pod_list), kind, resource_name, namespace)
            else:
                LOG.info('No running pods found yet for %s %s in namespace %s',
                         kind, resource_name, namespace)
                if self.use_ordinal_pod_placeholders:
                    pod_list = self._ordinal_pod_placeholders(resource_name, replicas)
        except Exception as e:
            LOG.warning('Failed to query pods for %s %s in namespace %s: %s',
                        kind, resource_name, namespace, str(e))
            label_selector = '%s=%s' % (const.Tag.POD_AUTO_TAG, resource_name)
            pod_list = self._ordinal_pod_placeholders(resource_name, replicas) \
                if self.use_ordinal_pod_placeholders else []

        if resource_id and pod_list:
            has_package = bool(data.get('packageUrl'))
            max_wait_time = 240 if has_package else 30
            if has_package:
                LOG.info('Deployment has packageUrl, extending wait time to %d seconds', max_wait_time)
            wait_interval = 2
            waited_time = 0
            pods_incomplete = [p for p in pod_list if not p.get('id') or not p.get('host_ip')]
            if pods_incomplete:
                LOG.info('Waiting for pods: %d incomplete (missing UID or host_ip)',
                         len(pods_incomplete))
                while waited_time < max_wait_time and pods_incomplete:
                    time.sleep(wait_interval)
                    waited_time += wait_interval
                    try:
                        listed, pods, unused_selector = self._list_workload_pod_infos(
                            k8s_client, resource_name, namespace, cluster_info)
                        if pods and pods.items:
                            for pod in pods.items:
                                if self._is_previous_or_terminating_pod(
                                        pod, desired_images, desired_package_urls):
                                    continue
                                phase = pod.status.phase if pod.status else 'Unknown'
                                pod_name = pod.metadata.name
                                if phase == 'Failed':
                                    error_msg = self._build_pod_failure_detail(pod)
                                    if self._is_recoverable_failed_pod(pod):
                                        LOG.warning('Recoverable Failed Pod detected during CMDB sync wait, keep waiting: %s',
                                                    error_msg)
                                        continue
                                    raise exceptions.PluginError(
                                        message=_('Pod creation failed: %(error)s') % {'error': error_msg})
                                if pod.status and pod.status.container_statuses:
                                    for container_status in pod.status.container_statuses:
                                        restart_count = container_status.restart_count or 0
                                        if restart_count > 3:
                                            raise exceptions.PluginError(
                                                message=_('Pod container crashed repeatedly: %(pod)s/%(container)s - %(error)s') % {
                                                    'pod': pod_name,
                                                    'container': container_status.name,
                                                    'error': 'Container has restarted %d times (threshold: 3)' % restart_count
                                                })
                                        if container_status.state and container_status.state.waiting:
                                            reason = container_status.state.waiting.reason
                                            if reason in ['ImagePullBackOff', 'ErrImagePull',
                                                          'CreateContainerConfigError',
                                                          'InvalidImageName', 'CrashLoopBackOff']:
                                                error_msg = container_status.state.waiting.message or reason
                                                if reason == 'CrashLoopBackOff':
                                                    error_msg = '%s (restarted %d times)' % (error_msg, restart_count)
                                                raise exceptions.PluginError(
                                                    message=_('Pod container failed: %(pod)s/%(container)s - %(error)s') % {
                                                        'pod': pod_name,
                                                        'container': container_status.name,
                                                        'error': error_msg
                                                    })
                            by_name = {p['name']: p for p in pod_list}
                            for item in listed:
                                by_name[item['name']] = item
                            pod_list = self._retain_current_pod_infos(
                                list(by_name.values()), pods,
                                desired_images, desired_package_urls)
                            pods_incomplete = [p for p in pod_list if not p.get('id') or not p.get('host_ip')]
                            if not pods_incomplete:
                                LOG.info('All pods created and scheduled after waiting %d seconds', waited_time)
                                break
                            LOG.info('Still waiting after %d seconds: %d incomplete pods',
                                     waited_time, len(pods_incomplete))
                    except exceptions.PluginError:
                        raise
                    except Exception as e:
                        LOG.warning('Failed to query pod status during wait: %s', str(e))

            try:
                LOG.info('Performing final pod status check...')
                listed, pods, unused_selector = self._list_workload_pod_infos(
                    k8s_client, resource_name, namespace, cluster_info)
                if listed:
                    by_name = {p['name']: p for p in pod_list}
                    for item in listed:
                        by_name[item['name']] = item
                    pod_list = list(by_name.values())
                pod_list = self._retain_current_pod_infos(
                    pod_list, pods, desired_images, desired_package_urls)
                if not pod_list and int(replicas or 0) > 0:
                    raise exceptions.PluginError(
                        message=_('%(kind)s created but no Pod on the new template became ready '
                                  'within %(timeout)ds.') % {
                            'kind': kind,
                            'timeout': max_wait_time,
                        }
                    )
                if pods and pods.items:
                    pod_dict = {}
                    for pod in pods.items:
                        if not pod.metadata.uid:
                            continue
                        is_ready = False
                        if pod.status and pod.status.conditions:
                            for condition in pod.status.conditions:
                                if condition.type == 'Ready' and condition.status == 'True':
                                    is_ready = True
                                    break
                        pod_dict[pod.metadata.name] = {
                            'uid': pod.metadata.uid,
                            'host_ip': pod.status.host_ip if pod.status and pod.status.host_ip else '',
                            'phase': pod.status.phase if pod.status else 'Unknown',
                            'ready': is_ready
                        }
                    pods_not_ready = []
                    error_details = []
                    for pod_info in pod_list:
                        pod_name = pod_info['name']
                        if pod_name not in pod_dict:
                            pods_not_ready.append(pod_name)
                            error_details.append('%s: Pod not found' % pod_name)
                        elif not pod_dict[pod_name]['ready']:
                            pods_not_ready.append(pod_name)
                            error_details.append('%s: phase=%s, ready=False' % (
                                pod_name, pod_dict[pod_name]['phase']))
                    if pods_not_ready:
                        LOG.error('%d/%d pods are not ready after %d seconds',
                                  len(pods_not_ready), len(pod_list), max_wait_time)
                        error_msg = '; '.join(error_details[:5])
                        pod_logs = self._get_pod_logs_summary(k8s_client, resource_name, namespace)
                        full_details = '%s\n\nPod Logs:\n%s' % (error_msg, pod_logs) if pod_logs else error_msg
                        raise exceptions.PluginError(
                            message=_('%(kind)s created but %(count)d/%(total)d pods failed to become ready within %(timeout)ds. Details: %(details)s') % {
                                'kind': kind,
                                'count': len(pods_not_ready),
                                'total': len(pod_list),
                                'timeout': max_wait_time,
                                'details': full_details
                            }
                        )
                    LOG.info('All %d pods are ready', len(pod_list))
            except exceptions.PluginError:
                raise
            except Exception as e:
                LOG.error('Final pod status check failed: %s', str(e))
                raise exceptions.PluginError(
                    message=_('Failed to verify pod status: %(error)s') % {'error': str(e)})

            self._sync_pods_to_cmdb(k8s_client, namespace, pod_list, resource_id)

        pods_str = ';'.join([pod['name'] for pod in pod_list]) if pod_list else ''
        try:
            from wecubek8s.server import watcher
            watcher.mark_expected_pods(
                cluster_id=cluster_info['id'],
                namespace=namespace,
                pod_names=[pod['name'] for pod in pod_list],
                source=self.apply_source
            )
        except Exception as e:
            LOG.warning('Failed to mark expected pods in watcher (watcher may still notify for these pods): %s',
                        str(e))
        return pod_list, pods_str

    def sync_pods_to_cmdb(self, data):
        """Independent CMDB sync API for compensation."""
        cluster_info = db_resource.Cluster().list({'name': data['cluster']})
        if not cluster_info:
            raise exceptions.ValidationError(
                attribute='cluster',
                message=_('name of cluster(%(name)s) not found' % {'name': data['cluster']}))
        cluster_info = cluster_info[0]
        if not data.get('namespace') or data['namespace'].strip() == '':
            data['namespace'] = 'default'
        api_server = cluster_info['api_server']
        if not api_server.startswith('https://') and not api_server.startswith('http://'):
            api_server = 'https://' + api_server
        k8s_client = k8s.Client(k8s.AuthToken(api_server, cluster_info['token']))
        resource_name = self._resource_name_from_data(data)
        correlation_id = data['correlation_id']
        pod_list, unused_pods, unused_selector = self._list_workload_pod_infos(
            k8s_client, resource_name, data['namespace'], cluster_info)
        kind = self.workload_kind
        if not pod_list:
            LOG.warning('No pods found for %s %s in namespace %s',
                        kind, resource_name, data['namespace'])
            return {
                'result': 'success',
                'message': 'No pods found for %s %s' % (kind, resource_name),
                'synced_count': 0
            }
        if correlation_id:
            self._sync_pods_to_cmdb(k8s_client, data['namespace'], pod_list, correlation_id)
            synced_count = len([p for p in pod_list if p.get('id')])
            LOG.info('Successfully synced %d pods to CMDB for instanceId: %s',
                     synced_count, correlation_id)
            return {
                'result': 'success',
                'message': 'Synced %d pods to CMDB' % synced_count,
                'synced_count': synced_count,
                'correlation_id': correlation_id
            }
        return {
            'result': 'success',
            'message': 'No correlation_id or pods to sync',
            'synced_count': 0
        }


class Deployment(WorkloadPodOps):
    workload_kind = 'Deployment'
    apply_source = 'deployment_apply'
    use_ordinal_pod_placeholders = False

    def _get_workload(self, k8s_client, resource_name, namespace):
        return k8s_client.get_deployment(resource_name, namespace)

    def _rollout_progress(self, resource, replicas):
        status = resource.status if resource else None
        ready = (status.ready_replicas or 0) if status else 0
        updated = (status.updated_replicas or 0) if status else 0
        available = (getattr(status, 'available_replicas', None) or 0) if status else 0
        # status.replicas 是当前未退出的 Pod 总数。副本为 1 的 RollingUpdate
        # 会先 surge 出新 Pod（current=2），旧 Pod 仍 Ready 时 ready/available
        # 已经 >= 1，不能据此认为滚动完成。kubectl rollout status 同样要求
        # current == spec.replicas。
        current = (getattr(status, 'replicas', None) or 0) if status else 0
        generation = 0
        if resource and getattr(resource, 'metadata', None):
            generation = getattr(resource.metadata, 'generation', 0) or 0
        observed = (getattr(status, 'observed_generation', None) or 0) if status else 0
        complete = (
            ready >= replicas
            and updated >= replicas
            and available >= replicas
            and current == replicas
            and observed >= generation
        )
        extra = 'available=%d/%d, current=%d/%d, observed_gen=%s/%s' % (
            available, replicas, current, replicas, observed, generation)
        return ready, updated, complete, extra

    def to_resource(self, k8s_client, data, cluster_info, defer_instance_logs=False):
        resource_id = data['correlation_id']
        resource_name = api_utils.escape_name(data['name'])
        resource_namespace = data['namespace']
        resource_tags = api_utils.convert_tag(data.get('tags', []))
        resource_tags[const.Tag.DEPLOYMENT_ID_TAG] = resource_id
        replicas = data['replicas']
        # 使用 resource_name 作为标签值，确保标签值与资源名称保持一致（都是小写转换后的值）
        # 这样可以避免因原始名称大小写不一致导致的标签选择器查询失败
        pod_spec_affinity = api_utils.convert_affinity(data['affinity'], const.Tag.POD_AFFINITY_TAG, resource_name)
        pod_spec_tags = api_utils.convert_tag(data.get('pod_tags', []))
        pod_spec_tags[const.Tag.POD_AUTO_TAG] = resource_name
        pod_spec_tags[const.Tag.POD_AFFINITY_TAG] = resource_name
        
        # 添加 correlation_id 和 instanceId 作为 Pod 标签
        if data.get('correlation_id'):
            pod_spec_tags['correlation_id'] = api_utils.escape_label_value(data['correlation_id'])
        if data.get('instanceId'):
            pod_spec_tags['instanceId'] = api_utils.escape_label_value(data['instanceId'])
        
        pod_spec_envs = api_utils.convert_env(data.get('envs', []))
        
        # 自动注入 Kubernetes Downward API 环境变量
        pod_spec_envs.extend([
            {
                'name': 'HOST_IP',
                'valueFrom': {
                    'fieldRef': {
                        'fieldPath': 'status.hostIP'
                    }
                }
            },
            {
                'name': 'POD_IP',
                'valueFrom': {
                    'fieldRef': {
                        'fieldPath': 'status.podIP'
                    }
                }
            },
            {
                'name': 'POD_NAME',
                'valueFrom': {
                    'fieldRef': {
                        'fieldPath': 'metadata.name'
                    }
                }
            }
        ])
        
        pod_spec_src_vols, pod_spec_mnt_vols = api_utils.convert_volume(data.get('volumes', []))
        
        deployment_path = data.get('deployment_path')
        if not defer_instance_logs:
            host_volume = api_utils.instance_log_volume(data)
            if host_volume:
                volume, mount = host_volume
                pod_spec_src_vols.append(volume)
                pod_spec_mnt_vols.append(mount)

        log_path_for_env = data.get('log_path', '/logs')
        import os
        log_file_path = os.path.join(log_path_for_env, "*.log")
        pod_spec_envs.append({
            'name': '__FILE_LOG_PATH__',
            'value': log_file_path
        })
        LOG.info('Auto-injected __FILE_LOG_PATH__ environment variable: %s', log_file_path)
        
        pod_spec_limit = api_utils.convert_resource_limit(data.get('cpu', None), data.get('memory', None))
        
        # 从数据库的 cluster_info 中读取私有仓库地址
        private_registry = cluster_info.get('private_registry', '')
        
        # 构建完整的镜像地址（拼接私有仓库地址）
        image_name = data.get('image_name', '').strip()
        LOG.error('[DEBUG] Original image_name from data: %s (type: %s)', repr(image_name), type(image_name))
        
        # 防御性检查：确保 image_name 不为空
        if not image_name:
            raise exceptions.ValidationError(
                attribute='image_name',
                message=_('image_name cannot be empty')
            )
        
        if private_registry:
            # 如果配置了私有仓库，拼接私有仓库地址
            full_image_name = f"{private_registry}/{image_name}"
        else:
            # 否则直接使用原始镜像名
            full_image_name = image_name
        
        LOG.error('[DEBUG] full_image_name: %s, private_registry: %s', repr(full_image_name), repr(private_registry))
        
        # 构建 images 数组格式（兼容原有的 convert_container 函数）
        images_data = [{
            'name': full_image_name,
            'ports': data.get('image_port', '')
        }]
        
        LOG.error('[DEBUG] images_data before convert_container: %s', images_data)

        self._inject_app_timezone(pod_spec_envs)
        
        # 获取部署脚本（如果提供）
        deploy_script = data.get('image_deploy_script')
        
        containers = api_utils.convert_container(images_data, pod_spec_envs, pod_spec_mnt_vols, pod_spec_limit, deploy_script)
        
        # 智能添加存活探针和就绪探针（基于容器端口和进程信息自动选择最佳探针类型）
        process_name = data.get('process_name')
        process_keyword = data.get('process_keyword')
        probe_type = data.get('probe_type', 'auto')  # 支持手动指定探针类型
        
        for container in containers:
            # 使用智能探针生成器
            liveness_probe = _generate_liveness_probe(
                container=container,
                process_name=process_name,
                process_keyword=process_keyword,
                probe_type=probe_type
            )
            if liveness_probe:
                container['livenessProbe'] = liveness_probe
                
                # 同时添加 readiness probe（配置更激进，更快发现问题）
                readiness_probe = liveness_probe.copy()
                readiness_probe['initialDelaySeconds'] = 10   # 10秒就开始检查（vs liveness的60秒）
                readiness_probe['failureThreshold'] = 3       # 失败3次就标记为NotReady（vs liveness的6次）
                readiness_probe['periodSeconds'] = 10         # 保持10秒检查一次
                container['readinessProbe'] = readiness_probe
                
                # 检测实际使用的探针类型
                actual_probe_type = 'unknown'
                if 'httpGet' in liveness_probe:
                    actual_probe_type = 'http'
                elif 'tcpSocket' in liveness_probe:
                    actual_probe_type = 'tcp'
                elif 'exec' in liveness_probe:
                    actual_probe_type = 'exec/pidof'
                LOG.info('Added liveness and readiness probes for container "%s" (requested: %s, actual: %s)', 
                        container.get('name'), probe_type, actual_probe_type)
                LOG.info('  - Liveness probe config: %s', liveness_probe)
                LOG.info('  - Readiness probe config: %s', readiness_probe)
            else:
                LOG.warning('No liveness/readiness probe generated for container "%s" (requested type: %s)', 
                           container.get('name'), probe_type)
        
        # 从数据库的 cluster_info 中读取镜像拉取认证信息
        image_pull_username = cluster_info.get('image_pull_username', '')
        image_pull_password = k8s_utils.get_image_pull_password(cluster_info)
        
        registry_secrets = []
        if image_pull_username and image_pull_password:
            # 为主容器镜像创建 registry secret
            registry_secrets = api_utils.convert_registry_secret(k8s_client, images_data, resource_namespace,
                                                                 image_pull_username,
                                                                 image_pull_password)
        
        # 处理 packageUrl：添加 initContainer 和共享 volume（复用公共函数）
        init_containers = api_utils.setup_package_init_container(data, containers, pod_spec_src_vols, cluster_info)
        
        # 如果配置了 logs volume，添加权限修复 initContainer
        if deployment_path:
            # 使用 package-init-container 镜像来修复 logs 目录权限
            # 构建完整的 init-container 镜像地址
            init_image = const.Registry.INIT_CONTAINER_IMAGE
            if private_registry:
                init_image = f"{private_registry}/{init_image}"
            
            # 注释掉 fix-logs-permissions init-container（暂时不使用）
            # logs_permission_init = {
            #     'name': 'fix-logs-permissions',
            #     'image': init_image,
            #     'command': ['/bin/sh', '-c'],
            #     'args': [
            #         'mkdir -p /logs && chown -R 10001:10001 /logs && chmod -R 775 /logs && echo "✓ Logs directory permissions fixed"'
            #     ],
            #     'volumeMounts': [{
            #         'name': 'instance-logs',
            #         'mountPath': '/logs'
            #     }],
            #     'securityContext': {
            #         'runAsUser': 0  # 以 root 运行来修改权限
            #     }
            # }
            
            # # 将 logs 权限修复 initContainer 插入到列表开头（优先执行）
            # if init_containers:
            #     init_containers.insert(0, logs_permission_init)
            # else:
            #     init_containers = [logs_permission_init]
            
            # LOG.info('Added logs permission fix initContainer using image: %s', init_image)
            pass  # 占位符，保持代码结构
        
        # 为 initContainer 镜像也创建 registry secret（如果提供了认证信息）
        if init_containers and image_pull_username and image_pull_password:
            # 收集所有 initContainer 的镜像
            init_container_images = [init_container.get('image') for init_container in init_containers if init_container.get('image')]
            if init_container_images:
                # 为 initContainer 镜像创建 secret，并合并到 registry_secrets 中
                # convert_registry_secret 内部已经做了去重，所以直接合并即可
                init_registry_secrets = api_utils.convert_registry_secret(k8s_client, init_container_images, resource_namespace,
                                                                          image_pull_username,
                                                                          image_pull_password)
                # 合并 secret 列表（去重）
                existing_secret_names = {secret['name'] for secret in registry_secrets}
                for secret in init_registry_secrets:
                    if secret['name'] not in existing_secret_names:
                        registry_secrets.append(secret)
                        existing_secret_names.add(secret['name'])

        resource_annotations, pod_annotations = self._build_wecube_annotations(data)
        
        template = {
            'apiVersion': 'apps/v1',
            'kind': 'Deployment',
            'metadata': {
                'labels': resource_tags,
                'name': resource_name,
                'annotations': resource_annotations
            },
            'spec': {
                'replicas': int(replicas),
                'selector': {
                    'matchLabels': pod_spec_tags
                },
                'template': {
                    'metadata': {
                        'labels': pod_spec_tags,
                        'annotations': pod_annotations
                    },
                    'spec': {
                        'affinity': pod_spec_affinity,
                        'containers': containers,
                        'volumes': pod_spec_src_vols,
                        # 设置 Pod 级别的 securityContext，使挂载的 volumes 使用 appuser 的 GID
                        # 这样 appuser (UID:10001, GID:10001) 可以写入挂载的目录（如 /logs）
                        'securityContext': {
                            'fsGroup': 10001,  # appuser 的组 ID
                            'fsGroupChangePolicy': 'OnRootMismatch'  # 只在根目录权限不匹配时才改变，提高性能
                        }
                    }
                }
            }
        }
        
        # 如果有 initContainers，添加到 spec 中
        if init_containers:
            template['spec']['template']['spec']['initContainers'] = init_containers
        
        # set imagePullSecrets if available
        if registry_secrets:
            template['spec']['template']['spec']['imagePullSecrets'] = registry_secrets
        return template

    def _ensure_service_for_deployment(self, k8s_client, data, resource_name, cluster_info):
        """为 Deployment 按端口创建 ClusterIP Service（一个端口一个 Service）"""
        return self._ensure_port_services(k8s_client, data, resource_name, cluster_info)

    def apply(self, data):
        resource_id = data['correlation_id']
        cluster_info = db_resource.Cluster().list({'name': data['cluster']})
        if not cluster_info:
            raise exceptions.ValidationError(attribute='cluster',
                                             message=_('name of cluster(%(name)s) not found' % {'name': data['cluster']}))
        cluster_info = cluster_info[0]
        
        # 确保 namespace 有值，默认使用 'default'
        if not data.get('namespace') or data['namespace'].strip() == '':
            data['namespace'] = 'default'
            LOG.warning('namespace not provided or empty for Deployment %s, using default namespace', data.get('name'))
        
        # 确保 api_server 有正确的协议前缀
        api_server = cluster_info['api_server']
        if not api_server.startswith('https://') and not api_server.startswith('http://'):
            api_server = 'https://' + api_server
            LOG.warning('api_server for cluster %s missing protocol, auto-adding https:// prefix: %s', 
                       cluster_info['name'], api_server)
        
        k8s_auth = k8s.AuthToken(api_server, cluster_info['token'])
        k8s_client = k8s.Client(k8s_auth)
        k8s_client.ensure_namespace(data['namespace'])
        resource_name = api_utils.escape_name(data['name'])
        exists_resource = k8s_client.get_deployment(resource_name, data['namespace'])
        sidecar_enabled = log_sidecar.apply_state(data, exists_resource)
        data = log_sidecar.resolve_log_data(data, sidecar_enabled, exists_resource)
        resource_template = self.to_resource(k8s_client, data, cluster_info,
                                             defer_instance_logs=sidecar_enabled is not None)
        log_sidecar.configure(k8s_client, resource_template, data, sidecar_enabled, exists_resource, cluster_info)
        if exists_resource is None:
            LOG.info('Creating new Deployment: %s/%s', data['namespace'], resource_name)
            exists_resource = k8s_client.create_deployment(data['namespace'], resource_template)
        else:
            LOG.info('Updating existing Deployment: %s/%s', data['namespace'], resource_name)
            
            # 使用 replace 而不是 patch,完全替换资源定义
            # 这样可以避免 patch 合并时保留旧字段的问题
            # 注意: replace 需要保留 resourceVersion
            resource_template['metadata']['resourceVersion'] = exists_resource.metadata.resource_version
            exists_resource = k8s_client.replace_deployment(resource_name, data['namespace'], resource_template)
            LOG.info('Deployment %s/%s updated, checking for stuck pods that block RollingUpdate.',
                     data['namespace'], resource_name)
            try:
                self._delete_stuck_pods_blocking_rollout(
                    k8s_client, resource_name, data['namespace'],
                    data.get('replicas', 1),
                    desired_images=self._template_main_images(resource_template),
                    desired_package_urls=self._template_init_package_urls(resource_template),
                )
            except Exception as e:
                LOG.warning('[RollingUpdate] Error during stuck-pod check: %s (non-fatal, continuing)',
                            str(e))

        self._wait_for_workload_ready(
            k8s_client, resource_name, data['namespace'], data, resource_template)

        service_list = self._ensure_service_for_deployment(
            k8s_client, data, resource_name, cluster_info)
        cluster_ip, port_str, services_str = self._service_apply_outputs(service_list)
        self._sync_services_to_cmdb(service_list, data, resource_id)

        pod_list, pods_str = self._collect_sync_and_mark_pods(
            k8s_client, cluster_info, data, resource_name, resource_id,
            resource_template=resource_template)
        result = {
            'id': exists_resource.metadata.uid,
            'name': exists_resource.metadata.name,
            'correlation_id': resource_id,
            'clusterIP': cluster_ip,
            'port': port_str,
            'services': services_str,
            'pods': pods_str,
            'podName': pods_str
        }
        LOG.info('Deployment apply result: id=%s, name=%s, correlation_id=%s, clusterIP=%s, port=%s, services=%s, pods=%s',
                 result['id'], result['name'], result['correlation_id'],
                 result['clusterIP'], result['port'], result['services'], result['pods'])
        return result

    def remove(self, data):
        cluster_info = db_resource.Cluster().list({'name': data['cluster']})
        if not cluster_info:
            raise exceptions.ValidationError(attribute='cluster',
                                             message=_('name of cluster(%(name)s) not found' % {'name': data['cluster']}))
        cluster_info = cluster_info[0]
        
        # 确保 api_server 有正确的协议前缀
        api_server = cluster_info['api_server']
        if not api_server.startswith('https://') and not api_server.startswith('http://'):
            api_server = 'https://' + api_server
            LOG.warning('api_server for cluster %s missing protocol, auto-adding https:// prefix: %s', 
                       cluster_info['name'], api_server)
        
        k8s_auth = k8s.AuthToken(api_server, cluster_info['token'])
        k8s_client = k8s.Client(k8s_auth)
        
        # 确保 namespace 有默认值
        namespace = data.get('namespace', 'default')
        
        resource_name = api_utils.escape_name(data['name'])
        
        # 获取 correlation_id
        correlation_id = data.get('correlation_id', '')
        
        # 收集要返回的信息
        result = {
            'id': '',
            'name': resource_name,
            'namespace': namespace,
            'correlation_id': correlation_id,
            'deleted_resources': []
        }
        
        # 删除 Deployment（Pod 会被 Kubernetes 自动删除，因为有 OwnerReference）
        exists_resource = k8s_client.get_deployment(resource_name, namespace)
        if exists_resource is not None:
            result['id'] = exists_resource.metadata.uid
            LOG.info('Deleting Deployment: %s (uid=%s) in namespace: %s', 
                    resource_name, result['id'], namespace)
            k8s_client.delete_deployment(resource_name, namespace)
            result['deleted_resources'].append(f"Deployment/{resource_name}")
        else:
            LOG.warning('Deployment %s not found in namespace: %s', resource_name, namespace)
        
        for svc_name in self._delete_port_services(k8s_client, data, resource_name):
            result['deleted_resources'].append('Service/%s' % svc_name)
        
        # Pod 会被 Kubernetes 自动删除（通过 OwnerReference）
        LOG.info('Pods managed by Deployment %s will be automatically deleted by Kubernetes', resource_name)
        
        # 将已删除资源列表转换为字符串
        result['deleted_resources'] = ';'.join(result['deleted_resources']) if result['deleted_resources'] else ''
        
        # 记录删除结果到日志
        LOG.info('Deployment destroy result: id=%s, name=%s, namespace=%s, correlation_id=%s, deleted_resources=%s',
                result['id'], result['name'], result['namespace'], result['correlation_id'], result['deleted_resources'])
        
        # TODO: k8s为异步接口，是否需要等待真正执行完毕
        return result


class StatefulSet(WorkloadPodOps):
    workload_kind = 'StatefulSet'
    apply_source = 'statefulset_apply'
    use_ordinal_pod_placeholders = True

    def _get_workload(self, k8s_client, resource_name, namespace):
        return k8s_client.get_statefulset(resource_name, namespace)

    def _rollout_progress(self, resource, replicas):
        status = resource.status if resource else None
        ready = (status.ready_replicas or 0) if status else 0
        updated = (status.updated_replicas or 0) if status else 0
        current_revision = (status.current_revision or '') if status else ''
        update_revision = (status.update_revision or '') if status else ''
        complete = (
            updated >= replicas
            and (not current_revision or not update_revision
                 or current_revision == update_revision)
        )
        extra = 'current_revision=%s, update_revision=%s' % (
            current_revision, update_revision)
        return ready, updated, complete, extra

    def _resource_name_from_data(self, data):
        normalized_name = api_utils.normalize_statefulset_name(data['name'])
        return api_utils.escape_service_name(normalized_name, max_length=50)

    def to_resource(self, k8s_client, data, cluster_info, defer_instance_logs=False):
        resource_id = data['correlation_id']
        # StatefulSet 的 metadata.name 必须符合 DNS-1123 label 规范（不允许点号）
        # 因为 Pod 的 hostname 会使用 <statefulset-name>-<ordinal> 格式
        # 所以这里使用 escape_service_name 而不是 escape_name
        # 【关键】限制为 50 字符，预留空间给 Kubernetes 自动添加的后缀（controller-revision-hash 等）
        # 否则会导致 "metadata.labels: Invalid value: must be no more than 63 characters" 错误
        # 【修复】自动移除 name 中可能包含的端口号后缀，避免因端口变化导致创建多个 StatefulSet
        normalized_name = api_utils.normalize_statefulset_name(data['name'])
        resource_name = api_utils.escape_service_name(normalized_name, max_length=50)
        resource_namespace = data['namespace']
        resource_tags = api_utils.convert_tag(data.get('tags', []))
        resource_tags[const.Tag.STATEFULSET_ID_TAG] = resource_id
        replicas = data['replicas']
        # 使用 resource_name 作为标签值，确保标签值与资源名称保持一致（都是小写转换后的值）
        # 这样可以避免因原始名称大小写不一致导致的标签选择器查询失败
        pod_spec_affinity = api_utils.convert_affinity(data['affinity'], const.Tag.POD_AFFINITY_TAG, resource_name)
        pod_spec_tags = api_utils.convert_tag(data.get('pod_tags', []))
        pod_spec_tags[const.Tag.POD_AUTO_TAG] = resource_name
        pod_spec_tags[const.Tag.POD_AFFINITY_TAG] = resource_name
        
        # 添加 correlation_id 和 instanceId 作为 Pod 标签
        if data.get('correlation_id'):
            pod_spec_tags['correlation_id'] = api_utils.escape_label_value(data['correlation_id'])
        if data.get('instanceId'):
            pod_spec_tags['instanceId'] = api_utils.escape_label_value(data['instanceId'])
        
        pod_spec_envs = api_utils.convert_env(data.get('envs', []))
        
        # 自动注入 Kubernetes Downward API 环境变量
        pod_spec_envs.extend([
            {
                'name': 'HOST_IP',
                'valueFrom': {
                    'fieldRef': {
                        'fieldPath': 'status.hostIP'
                    }
                }
            },
            {
                'name': 'POD_IP',
                'valueFrom': {
                    'fieldRef': {
                        'fieldPath': 'status.podIP'
                    }
                }
            },
            {
                'name': 'POD_NAME',
                'valueFrom': {
                    'fieldRef': {
                        'fieldPath': 'metadata.name'
                    }
                }
            }
        ])
        
        pod_spec_src_vols, pod_spec_mnt_vols = api_utils.convert_volume(data.get('volumes', []))
        
        deployment_path = data.get('deployment_path')
        if not defer_instance_logs:
            host_volume = api_utils.instance_log_volume(data)
            if host_volume:
                volume, mount = host_volume
                pod_spec_src_vols.append(volume)
                pod_spec_mnt_vols.append(mount)

        log_path_for_env = data.get('log_path', '/logs')
        import os
        log_file_path = os.path.join(log_path_for_env, "*.log")
        pod_spec_envs.append({
            'name': '__FILE_LOG_PATH__',
            'value': log_file_path
        })
        LOG.info('Auto-injected __FILE_LOG_PATH__ environment variable: %s', log_file_path)
        
        pod_spec_limit = api_utils.convert_resource_limit(data.get('cpu', None), data.get('memory', None))
        
        # 从数据库的 cluster_info 中读取私有仓库地址
        private_registry = cluster_info.get('private_registry', '')
        
        # 构建完整的镜像地址（拼接私有仓库地址）
        image_name = data.get('image_name', '').strip()
        LOG.error('[DEBUG] Original image_name from data: %s (type: %s)', repr(image_name), type(image_name))
        
        # 防御性检查：确保 image_name 不为空
        if not image_name:
            raise exceptions.ValidationError(
                attribute='image_name',
                message=_('image_name cannot be empty')
            )
        
        if private_registry:
            # 如果配置了私有仓库，拼接私有仓库地址
            full_image_name = f"{private_registry}/{image_name}"
        else:
            # 否则直接使用原始镜像名
            full_image_name = image_name
        
        LOG.error('[DEBUG] full_image_name: %s, private_registry: %s', repr(full_image_name), repr(private_registry))
        
        # 构建 images 数组格式（兼容原有的 convert_container 函数）
        images_data = [{
            'name': full_image_name,
            'ports': data.get('image_port', '')
        }]
        
        LOG.error('[DEBUG] images_data before convert_container: %s', images_data)

        # 自动注入时区环境变量（来自平台系统参数 KUBERNETES_APP_TIMEZONE）
        # 用户可在 envs 参数中传入 TZ 覆盖系统默认值
        app_timezone = getattr(CONF, 'app_timezone', '') or ''
        if app_timezone:
            has_tz = any(env.get('name') == 'TZ' for env in pod_spec_envs)
            if not has_tz:
                pod_spec_envs.append({'name': 'TZ', 'value': app_timezone})
                LOG.info('Auto-injected TZ=%s from system parameter KUBERNETES_APP_TIMEZONE', app_timezone)
            else:
                LOG.debug('TZ env already set by user, skipping auto-injection of KUBERNETES_APP_TIMEZONE')
        
        # 获取部署脚本（如果提供）
        deploy_script = data.get('image_deploy_script')
        
        containers = api_utils.convert_container(images_data, pod_spec_envs, pod_spec_mnt_vols, pod_spec_limit, deploy_script)
        
        # 处理 volumeClaimTemplates 的挂载配置
        # 对于 StatefulSet，volumeClaimTemplates 会自动创建 PVC 并使其对 Pod 可用
        # 我们需要将 volumeClaimMounts 中的挂载信息添加到每个容器的 volumeMounts 中
        volume_claim_mounts = data.get('volumeClaimMounts', [])
        if volume_claim_mounts:
            LOG.info('[StatefulSet] Adding %d volumeClaimMounts to containers', len(volume_claim_mounts))
            for container in containers:
                # 确保容器有 volumeMounts 字段
                if 'volumeMounts' not in container:
                    container['volumeMounts'] = []
                # 添加 volumeClaimMounts
                for mount in volume_claim_mounts:
                    mount_config = {
                        'name': mount['name'],
                        'mountPath': mount['mountPath'],
                        'readOnly': False
                    }
                    container['volumeMounts'].append(mount_config)
                    LOG.info('[StatefulSet] Added volumeMount to container "%s": %s -> %s',
                            container.get('name'), mount['name'], mount['mountPath'])

        # 处理共享 PVC 挂载（shared_block_storage）
        # 与 volumeClaimTemplates 不同：共享 PVC 需要在 Pod-level volumes 中显式引用（claimName），
        # 所有 Pod 挂载同一个已存在的 PVC，实现多 Pod 数据共享
        shared_pvc_volumes = data.get('sharedPvcVolumes', [])
        shared_pvc_mounts = data.get('sharedPvcMounts', [])
        if shared_pvc_volumes:
            LOG.info('[StatefulSet] Adding %d shared PVC volumes to pod spec', len(shared_pvc_volumes))
            pod_spec_src_vols.extend(shared_pvc_volumes)
        if shared_pvc_mounts:
            LOG.info('[StatefulSet] Adding %d shared PVC mounts to containers', len(shared_pvc_mounts))
            for container in containers:
                if 'volumeMounts' not in container:
                    container['volumeMounts'] = []
                for mount in shared_pvc_mounts:
                    container['volumeMounts'].append({
                        'name': mount['name'],
                        'mountPath': mount['mountPath'],
                        'readOnly': False
                    })
                    LOG.info('[StatefulSet] Added shared PVC mount to container "%s": %s -> %s',
                             container.get('name'), mount['name'], mount['mountPath'])
        
        # 智能添加存活探针和就绪探针（基于容器端口和进程信息自动选择最佳探针类型）
        process_name = data.get('process_name')
        process_keyword = data.get('process_keyword')
        probe_type = data.get('probe_type', 'auto')  # 支持手动指定探针类型
        
        for container in containers:
            # 使用智能探针生成器
            liveness_probe = _generate_liveness_probe(
                container=container,
                process_name=process_name,
                process_keyword=process_keyword,
                probe_type=probe_type
            )
            if liveness_probe:
                container['livenessProbe'] = liveness_probe
                
                # 同时添加 readiness probe（配置更激进，更快发现问题）
                readiness_probe = liveness_probe.copy()
                readiness_probe['initialDelaySeconds'] = 10   # 10秒就开始检查（vs liveness的60秒）
                readiness_probe['failureThreshold'] = 3       # 失败3次就标记为NotReady（vs liveness的6次）
                readiness_probe['periodSeconds'] = 10         # 保持10秒检查一次
                container['readinessProbe'] = readiness_probe
                
                # 检测实际使用的探针类型
                actual_probe_type = 'unknown'
                if 'httpGet' in liveness_probe:
                    actual_probe_type = 'http'
                elif 'tcpSocket' in liveness_probe:
                    actual_probe_type = 'tcp'
                elif 'exec' in liveness_probe:
                    actual_probe_type = 'exec/pidof'
                LOG.info('Added liveness and readiness probes for container "%s" (requested: %s, actual: %s)', 
                        container.get('name'), probe_type, actual_probe_type)
                LOG.info('  - Liveness probe config: %s', liveness_probe)
                LOG.info('  - Readiness probe config: %s', readiness_probe)
            else:
                LOG.warning('No liveness/readiness probe generated for container "%s" (requested type: %s)', 
                           container.get('name'), probe_type)
        
        # 从数据库的 cluster_info 中读取镜像拉取认证信息
        image_pull_username = cluster_info.get('image_pull_username', '')
        image_pull_password = k8s_utils.get_image_pull_password(cluster_info)
        
        registry_secrets = []
        if image_pull_username and image_pull_password:
            # 为主容器镜像创建 registry secret
            registry_secrets = api_utils.convert_registry_secret(k8s_client, images_data, resource_namespace,
                                                                 image_pull_username,
                                                                 image_pull_password)
        
        # 处理 packageUrl：添加 initContainer 和共享 volume（复用公共函数）
        init_containers = api_utils.setup_package_init_container(data, containers, pod_spec_src_vols, cluster_info)
        
        # 如果配置了 logs volume，添加权限修复 initContainer
        if deployment_path:
            # 使用 package-init-container 镜像来修复 logs 目录权限
            # 构建完整的 init-container 镜像地址
            init_image = const.Registry.INIT_CONTAINER_IMAGE
            if private_registry:
                init_image = f"{private_registry}/{init_image}"
            
            # 注释掉 fix-logs-permissions init-container（暂时不使用）
            # logs_permission_init = {
            #     'name': 'fix-logs-permissions',
            #     'image': init_image,
            #     'command': ['/bin/sh', '-c'],
            #     'args': [
            #         'mkdir -p /logs && chown -R 10001:10001 /logs && chmod -R 775 /logs && echo "✓ Logs directory permissions fixed"'
            #     ],
            #     'volumeMounts': [{
            #         'name': 'instance-logs',
            #         'mountPath': '/logs'
            #     }],
            #     'securityContext': {
            #         'runAsUser': 0  # 以 root 运行来修改权限
            #     }
            # }
            
            # # 将 logs 权限修复 initContainer 插入到列表开头（优先执行）
            # if init_containers:
            #     init_containers.insert(0, logs_permission_init)
            # else:
            #     init_containers = [logs_permission_init]
            
            # LOG.info('Added logs permission fix initContainer using image: %s', init_image)
            pass  # 占位符，保持代码结构
        
        # 为 initContainer 镜像也创建 registry secret（如果提供了认证信息）
        if init_containers and image_pull_username and image_pull_password:
            # 收集所有 initContainer 的镜像
            init_container_images = [init_container.get('image') for init_container in init_containers if init_container.get('image')]
            if init_container_images:
                # 为 initContainer 镜像创建 secret，并合并到 registry_secrets 中
                # convert_registry_secret 内部已经做了去重，所以直接合并即可
                init_registry_secrets = api_utils.convert_registry_secret(k8s_client, init_container_images, resource_namespace,
                                                                          image_pull_username,
                                                                          image_pull_password)
                # 合并 secret 列表（去重）
                existing_secret_names = {secret['name'] for secret in registry_secrets}
                for secret in init_registry_secrets:
                    if secret['name'] not in existing_secret_names:
                        registry_secrets.append(secret)
                        existing_secret_names.add(secret['name'])
        
        # StatefulSet 的 serviceName 必须符合 DNS-1035 规范
        # 【修复】必须先规范化 serviceName（移除端口号后缀），确保端口变化时不会导致 serviceName 改变
        # 因为 StatefulSet 的 spec.serviceName 字段是不可变的（immutable）
        raw_service_name = data.get('serviceName', data.get('name', ''))
        normalized_service_name = api_utils.normalize_statefulset_name(raw_service_name)
        service_name_for_sts = api_utils.escape_service_name(normalized_service_name)
        
        # 获取当前请求的用户 token，保存到 Pod annotations 中
        # 这样 watcher 可以从 Pod 读取 token 来访问 CMDB
        from wecubek8s.common import utils
        user_token = utils.get_token()
        pod_annotations = {}
        if user_token:
            pod_annotations['wecube.io/creator-token'] = user_token
            LOG.info('Adding creator token to Pod annotations for CMDB access (token prefix: %s...)', 
                    user_token[:20])
        
        # 【关键标记】添加创建来源标记，让 watcher 识别这是通过 API 创建的 Pod
        # 这样 watcher 就不会发送 WeCube 编排通知（只有 Pod 漂移/崩溃重启才通知）
        pod_annotations['wecube.io/created-by'] = 'api'
        LOG.info('Marking Pod as created by API to prevent duplicate orchestration notifications')
        
        # 将 instanceId 保存到 StatefulSet annotations 中，供 watcher 读取
        # 这样 watcher 在处理 Pod 漂移时可以直接从 StatefulSet 获取 app_instance
        statefulset_annotations = {}
        if data.get('instanceId'):
            statefulset_annotations['wecube.io/app-instance'] = data['instanceId']
            LOG.info('Adding app-instance to StatefulSet annotations: %s', data['instanceId'])

        # 合并用户传入的自定义 annotations
        # 支持格式：[{'key1': 'value1', 'key2': 'value2'}]（列表中含一个或多个普通 dict）
        # 为空或不传时跳过，不覆盖已有的内部 annotations
        LOG.info('[StatefulSet] raw annotations from input: %s (type: %s)', data.get('annotations'), type(data.get('annotations')))
        user_annotations_list = data.get('annotations') or []
        user_annotations = {}
        if user_annotations_list:
            for item in user_annotations_list:
                if isinstance(item, dict):
                    user_annotations.update(item)
            if user_annotations:
                # 同时写入 StatefulSet metadata 和 Pod template metadata
                statefulset_annotations.update(user_annotations)
                pod_annotations.update(user_annotations)
                LOG.info('Merged %d user-defined annotations into both StatefulSet and Pod annotations: %s',
                         len(user_annotations), list(user_annotations.keys()))
        
        template = {
            'apiVersion': 'apps/v1',
            'kind': 'StatefulSet',
            'metadata': {
                'labels': resource_tags,
                'name': resource_name,
                'annotations': statefulset_annotations
            },
            'spec': {
                'replicas': int(replicas),
                'serviceName': service_name_for_sts,
                'selector': {
                    'matchLabels': pod_spec_tags
                },
                'template': {
                    'metadata': {
                        'labels': pod_spec_tags,
                        'annotations': pod_annotations
                    },
                    'spec': {
                        'affinity': pod_spec_affinity,
                        'containers': containers,
                        'volumes': pod_spec_src_vols,
                        # 设置 Pod 级别的 securityContext，使挂载的 volumes 使用 appuser 的 GID
                        # 这样 appuser (UID:10001, GID:10001) 可以写入挂载的目录（如 /logs）
                        'securityContext': {
                            'fsGroup': 10001,  # appuser 的组 ID
                            'fsGroupChangePolicy': 'OnRootMismatch'  # 只在根目录权限不匹配时才改变，提高性能
                        }
                    }
                }
            }
        }
        
        # 如果有 initContainers，添加到 spec 中
        if init_containers:
            template['spec']['template']['spec']['initContainers'] = init_containers
        
        # set imagePullSecrets if available
        if registry_secrets:
            template['spec']['template']['spec']['imagePullSecrets'] = registry_secrets
        # StatefulSet 支持 volumeClaimTemplates（可选）
        if data.get('volumeClaimTemplates'):
            template['spec']['volumeClaimTemplates'] = data['volumeClaimTemplates']
        return template

    def _ensure_headless_service(self, k8s_client, data, resource_template):
        """确保 StatefulSet 关联的 Headless Service 存在"""
        # 【修复】无论用户是否指定 serviceName，都要规范化（移除端口号后缀）
        # 优先使用用户提供的 serviceName，其次使用 data['name']
        raw_name = data.get('serviceName', data['name'])
        # 规范化名称：移除可能的端口号后缀（如 :8080 或 -8080）
        service_name = api_utils.normalize_statefulset_name(raw_name)
        # Service 名称必须符合 DNS-1035 规范（比 DNS-1123 更严格）
        service_name = api_utils.escape_service_name(service_name)
        namespace = data['namespace']
        
        # 获取 Pod 标签作为 Service selector
        # 注意：标签值必须与创建 StatefulSet 时使用的值保持一致
        # StatefulSet 的 resource_name 是通过 normalize + escape_service_name 生成的
        normalized_name = api_utils.normalize_statefulset_name(data['name'])
        resource_name = api_utils.escape_service_name(normalized_name, max_length=50)
        pod_spec_tags = api_utils.convert_tag(data.get('pod_tags', []))
        # 使用 resource_name 作为标签值，与创建 StatefulSet 时保持一致
        pod_spec_tags[const.Tag.POD_AUTO_TAG] = resource_name
        pod_spec_tags[const.Tag.POD_AFFINITY_TAG] = resource_name
        
        # 获取 Service 端口
        # 优先级：1. 用户提供的 servicePorts 2. 从 image_port 推断
        service_ports = []
        if data.get('servicePorts'):
            # 用户提供了 Service 端口配置
            service_ports = api_utils.convert_service_port(data['servicePorts'])
        else:
            # 从 image_port 推断
            if data.get('image_port'):
                container_ports = api_utils.convert_pod_ports(data.get('image_port', ''))
                for idx, port_info in enumerate(container_ports):
                    port = port_info.get('containerPort')
                    if port:
                        protocol = port_info.get('protocol', 'TCP').lower()
                        # 生成端口名称：协议-端口号（如 tcp-8080）
                        # Kubernetes 要求端口名称最长 15 个字符，必须是小写字母、数字和 '-'
                        port_name = f'{protocol}-{port}'
                        # 如果名称太长，使用索引作为后缀（如 port-0, port-1）
                        if len(port_name) > 15:
                            port_name = f'port-{idx}'
                        
                        service_ports.append({
                            'name': port_name,
                            'port': port,
                            'targetPort': port,
                            'protocol': port_info.get('protocol', 'TCP')
                        })
        
        # 如果没有找到任何端口，使用默认端口（Kubernetes 要求 Service 必须有 ports 字段）
        if not service_ports:
            LOG.warning('No ports specified for StatefulSet %s, using default port 80', data['name'])
            service_ports = [{
                'name': 'default',
                'port': 80,
                'targetPort': 80,
                'protocol': 'TCP'
            }]
        
        # 构建 Headless Service 模板
        service_resource_id = data.get('service_correlation_id', data['correlation_id'] + '-service')
        service_tags = api_utils.convert_tag(data.get('service_tags', data.get('tags', [])))
        service_tags[const.Tag.SERVICE_ID_TAG] = service_resource_id
        
        service_template = {
            'apiVersion': 'v1',
            'kind': 'Service',
            'metadata': {
                'labels': service_tags,
                'name': service_name
            },
            'spec': {
                'type': 'ClusterIP',
                'clusterIP': 'None',  # Headless Service (必须是字符串 "None")
                'selector': pod_spec_tags,
                'ports': service_ports
            }
        }
        
        # 创建或更新 Headless Service
        exists_service = k8s_client.get_service(service_name, namespace)
        if exists_service is None:
            k8s_client.create_service(namespace, service_template)
            LOG.info('Created Headless Service %s/%s for StatefulSet %s/%s',
                     namespace, service_name, namespace, data['name'])
        else:
            # 使用 replace 而不是 patch，需要保留 resourceVersion
            service_template['metadata']['resourceVersion'] = exists_service.metadata.resource_version
            k8s_client.update_service(service_name, namespace, service_template)
            LOG.info('Updated Headless Service %s/%s for StatefulSet %s/%s',
                     namespace, service_name, namespace, data['name'])
    
    def _ensure_loadbalancer_service(self, k8s_client, data, resource_name, cluster_info, keep_names=None):
        """
        为 StatefulSet 按端口创建 ClusterIP Service（一个端口一个 Service）。
        Headless Service 仍由 _ensure_headless_service 单独维护，不在此创建、也不回写 CMDB。
        """
        return self._ensure_port_services(
            k8s_client, data, resource_name, cluster_info, keep_names=keep_names)

    def apply(self, data):
        resource_id = data['correlation_id']
        cluster_info = db_resource.Cluster().list({'name': data['cluster']})
        if not cluster_info:
            raise exceptions.ValidationError(attribute='cluster',
                                             message=_('name of cluster(%(name)s) not found' % {'name': data['cluster']}))
        cluster_info = cluster_info[0]
        
        # 确保 namespace 有值，默认使用 'default'
        if not data.get('namespace') or data['namespace'].strip() == '':
            data['namespace'] = 'default'
            LOG.warning('namespace not provided or empty for StatefulSet %s, using default namespace', data.get('name'))
        
        # 确保 api_server 有正确的协议前缀
        api_server = cluster_info['api_server']
        if not api_server.startswith('https://') and not api_server.startswith('http://'):
            api_server = 'https://' + api_server
            LOG.warning('api_server for cluster %s missing protocol, auto-adding https:// prefix: %s', 
                       cluster_info['name'], api_server)
        
        k8s_auth = k8s.AuthToken(api_server, cluster_info['token'])
        k8s_client = k8s.Client(k8s_auth)
        k8s_client.ensure_namespace(data['namespace'])
        # StatefulSet 的名称使用 escape_service_name（不允许点号），与 to_resource 方法保持一致
        # 【关键】限制为 50 字符，避免 Kubernetes 添加后缀后超过 63 字符限制
        # 【修复】自动移除 name 中可能包含的端口号后缀，避免因端口变化导致创建多个 StatefulSet
        normalized_name = api_utils.normalize_statefulset_name(data['name'])
        resource_name = api_utils.escape_service_name(normalized_name, max_length=50)
        
        exists_resource = k8s_client.get_statefulset(resource_name, data['namespace'])
        sidecar_enabled = log_sidecar.apply_state(data, exists_resource)
        data = log_sidecar.resolve_log_data(data, sidecar_enabled, exists_resource)
        # Build the application template first. Its effective PVCs are reconciled below.
        resource_template = self.to_resource(k8s_client, data, cluster_info,
                                             defer_instance_logs=sidecar_enabled is not None)

        if exists_resource is not None:
            # ==================== 处理不可变字段（immutable fields）====================
            # Kubernetes StatefulSet 的以下字段一旦创建就不能修改：
            # - volumeClaimTemplates
            # - serviceName
            # - selector
            # - podManagementPolicy
            # 更新时必须保留原有值，否则会报错：
            # "Forbidden: updates to statefulset spec for fields other than 'replicas', 'ordinals', 
            #  'template', 'updateStrategy', 'persistentVolumeClaimRetentionPolicy' and 'minReadySeconds' are forbidden"
            
            from kubernetes import client
            import json
            
            # 1. 处理 volumeClaimTemplates
            old_vct = exists_resource.spec.volume_claim_templates
            new_vct = resource_template.get('spec', {}).get('volumeClaimTemplates')
            
            # 【调试日志】记录新旧 volumeClaimTemplates 对比
            if old_vct or new_vct:
                LOG.info('========== StatefulSet volumeClaimTemplates Comparison ==========')
                LOG.info('Old volumeClaimTemplates (count: %d):', len(old_vct) if old_vct else 0)
                if old_vct:
                    for i, vct in enumerate(old_vct):
                        LOG.info('  [%d] %s', i, json.dumps(client.ApiClient().sanitize_for_serialization(vct), indent=4))
                LOG.info('New volumeClaimTemplates (count: %d):', len(new_vct) if new_vct else 0)
                if new_vct:
                    for i, vct in enumerate(new_vct):
                        LOG.info('  [%d] %s', i, json.dumps(vct, indent=4))
                LOG.info('================================================================')
            
            if old_vct:
                # 原有 StatefulSet 有 volumeClaimTemplates，必须保留
                LOG.info('Preserving existing volumeClaimTemplates (immutable field, count: %d)', len(old_vct))
                
                # 【修复】使用 sanitize_for_serialization 而不是 to_dict()
                # to_dict() 可能会引入字段顺序变化或默认值，导致 Kubernetes 认为内容被修改
                resource_template['spec']['volumeClaimTemplates'] = [
                    client.ApiClient().sanitize_for_serialization(vct) for vct in old_vct
                ]
                
                # 如果用户尝试修改 volumeClaimTemplates，记录警告，并移除新请求带来的 volumeClaimMounts
                if new_vct:
                    LOG.warning('volumeClaimTemplates cannot be modified on existing StatefulSet. '
                              'The new volumeClaimTemplates configuration will be IGNORED. '
                              'To change storage config, you must delete and recreate the StatefulSet.')
                    # 【关键修复】新请求的 volumeClaimTemplates 被忽略，同步移除对应的 volumeClaimMounts
                    # 保留旧 volumeClaimTemplates 对应的 volumeMounts（按旧 VCT 名称判断）
                    old_vct_names = set()
                    for vct in old_vct:
                        serialized = client.ApiClient().sanitize_for_serialization(vct)
                        if isinstance(serialized, dict):
                            old_vct_names.add(serialized.get('metadata', {}).get('name', ''))
                    new_vct_names = {vct['metadata']['name'] for vct in new_vct if isinstance(vct, dict)}
                    # 新增的（不在旧 VCT 中的）volumeMount 需要移除
                    extra_names = new_vct_names - old_vct_names
                    if extra_names:
                        LOG.warning('Removing volumeClaimMounts for new (ignored) volumeClaimTemplates: %s', extra_names)
                        for container in resource_template['spec']['template']['spec'].get('containers', []):
                            original_mounts = container.get('volumeMounts', [])
                            filtered_mounts = [m for m in original_mounts if m.get('name') not in extra_names]
                            if len(filtered_mounts) < len(original_mounts):
                                LOG.warning('Removed %d volumeMount(s) from container "%s"',
                                            len(original_mounts) - len(filtered_mounts), container.get('name'))
                            container['volumeMounts'] = filtered_mounts
            elif new_vct:
                # 原有 StatefulSet 没有 volumeClaimTemplates，但新请求想要添加
                # 这也是不允许的，需要删除这个字段，同时同步移除容器中对应的 volumeMounts
                LOG.warning('Cannot add volumeClaimTemplates to existing StatefulSet (immutable field). '
                          'The volumeClaimTemplates configuration will be IGNORED.')
                del resource_template['spec']['volumeClaimTemplates']

                # 【关键修复】volumeClaimTemplates 被忽略时，必须同步移除容器中对应的 volumeClaimMounts
                # 否则容器 volumeMounts 引用了不存在的 volume，K8s 会报 "Not found: <name>"
                vct_names = {vct['metadata']['name'] for vct in new_vct if isinstance(vct, dict)}
                if vct_names:
                    LOG.warning('Removing volumeClaimMounts for ignored volumeClaimTemplates: %s', vct_names)
                    for container in resource_template['spec']['template']['spec'].get('containers', []):
                        original_mounts = container.get('volumeMounts', [])
                        filtered_mounts = [m for m in original_mounts if m.get('name') not in vct_names]
                        if len(filtered_mounts) < len(original_mounts):
                            LOG.warning('Removed %d volumeMount(s) from container "%s" due to ignored volumeClaimTemplates',
                                        len(original_mounts) - len(filtered_mounts), container.get('name'))
                        container['volumeMounts'] = filtered_mounts
            
            # 2. 处理 selector（不可变字段）
            old_selector = exists_resource.spec.selector
            if old_selector:
                LOG.info('Preserving existing selector (immutable field): %s', old_selector.match_labels)
                resource_template['spec']['selector'] = {
                    'matchLabels': dict(old_selector.match_labels) if old_selector.match_labels else {}
                }
            
            # 3. 处理 serviceName（不可变字段）
            old_service_name = exists_resource.spec.service_name
            if old_service_name:
                new_service_name = resource_template.get('spec', {}).get('serviceName')
                if new_service_name and new_service_name != old_service_name:
                    LOG.warning('serviceName cannot be modified on existing StatefulSet. '
                              'Old: %s, New: %s. Using old value.', old_service_name, new_service_name)
                LOG.info('Preserving existing serviceName (immutable field): %s', old_service_name)
                resource_template['spec']['serviceName'] = old_service_name
            
            # 4. 处理 podManagementPolicy（不可变字段，如果存在）
            old_pod_mgmt_policy = exists_resource.spec.pod_management_policy
            if old_pod_mgmt_policy:
                LOG.info('Preserving existing podManagementPolicy (immutable field): %s', old_pod_mgmt_policy)
                resource_template['spec']['podManagementPolicy'] = old_pod_mgmt_policy

        log_sidecar.configure(k8s_client, resource_template, data, sidecar_enabled, exists_resource, cluster_info)
        self._ensure_headless_service(k8s_client, data, resource_template)
        if exists_resource is None:
            LOG.info('Creating new StatefulSet: %s/%s', data['namespace'], resource_name)
            exists_resource = k8s_client.create_statefulset(data['namespace'], resource_template)
        else:
            LOG.info('Updating existing StatefulSet: %s/%s', data['namespace'], resource_name)
            # 使用 replace 而不是 patch,完全替换资源定义
            # 这样可以避免 patch 合并时保留旧字段的问题
            # 注意: replace 需要保留 resourceVersion
            resource_template['metadata']['resourceVersion'] = exists_resource.metadata.resource_version
            exists_resource = k8s_client.replace_statefulset(resource_name, data['namespace'], resource_template)
            # OrderedReady RollingUpdate 会等当前 Pod Ready 再滚下一个。
            # ImagePullBackOff / CrashLoopBackOff、以及 Running 但未 Ready 且
            # 仍停留在旧镜像/旧 conf 包上的 Pod，都不会 Ready，必须主动删除，
            # 控制器才会用新模板重建。
            LOG.info('StatefulSet %s/%s updated, checking for stuck pods that block RollingUpdate.',
                     data['namespace'], resource_name)
            try:
                self._delete_stuck_pods_blocking_rollout(
                    k8s_client, resource_name, data['namespace'],
                    data.get('replicas', 1),
                    desired_images=self._template_main_images(resource_template),
                    desired_package_urls=self._template_init_package_urls(resource_template),
                )
            except Exception as e:
                LOG.warning('[RollingUpdate] Error during stuck-pod check: %s (non-fatal, continuing)',
                            str(e))
        
        self._wait_for_workload_ready(
            k8s_client, resource_name, data['namespace'], data, resource_template)
        
        # 按端口创建 ClusterIP Service（Headless 已在前面创建，不回写 CMDB）
        try:
            headless_name = self._port_service_base_name(data)
        except Exception:
            headless_name = resource_name
        service_list = self._ensure_loadbalancer_service(
            k8s_client, data, resource_name, cluster_info, keep_names=[headless_name])
        cluster_ip, port_str, services_str = self._service_apply_outputs(service_list)
        self._sync_services_to_cmdb(service_list, data, resource_id)
        if not cluster_ip:
            LOG.warning('No ClusterIP available for StatefulSet %s/%s', data['namespace'], data['name'])
        
        pod_list, pods_str = self._collect_sync_and_mark_pods(
            k8s_client, cluster_info, data, resource_name, resource_id,
            resource_template=resource_template)

        # 构建返回结果
        result = {
            'id': exists_resource.metadata.uid,
            'name': exists_resource.metadata.name,
            'correlation_id': resource_id,
            'clusterIP': cluster_ip,
            'port': port_str,
            'services': services_str,
            'pods': pods_str,  # 返回 Pod 名称字符串，用分号拼接
            'podName': pods_str
        }
        
        # 记录返回信息到日志（方便使用 docker logs 查看）
        LOG.info('StatefulSet apply result: id=%s, name=%s, correlation_id=%s, clusterIP=%s, port=%s, services=%s, pods=%s',
                result['id'], result['name'], result['correlation_id'], 
                result['clusterIP'], result['port'], result['services'], result['pods'])
        
        # TODO: k8s为异步接口，是否需要等待真正执行完毕
        return result

    def remove(self, data):
        cluster_info = db_resource.Cluster().list({'name': data['cluster']})
        if not cluster_info:
            raise exceptions.ValidationError(attribute='cluster',
                                             message=_('name of cluster(%(name)s) not found' % {'name': data['cluster']}))
        cluster_info = cluster_info[0]
        
        # 确保 api_server 有正确的协议前缀
        api_server = cluster_info['api_server']
        if not api_server.startswith('https://') and not api_server.startswith('http://'):
            api_server = 'https://' + api_server
            LOG.warning('api_server for cluster %s missing protocol, auto-adding https:// prefix: %s', 
                       cluster_info['name'], api_server)
        
        k8s_auth = k8s.AuthToken(api_server, cluster_info['token'])
        k8s_client = k8s.Client(k8s_auth)
        
        # 确保 namespace 有默认值
        namespace = data.get('namespace', 'default')
        
        # 使用与 apply 时一致的名称转换方式（escape_service_name）
        # 【关键】限制为 50 字符，避免 Kubernetes 添加后缀后超过 63 字符限制
        # 【修复】自动移除 name 中可能包含的端口号后缀，确保能正确删除资源
        normalized_name = api_utils.normalize_statefulset_name(data['name'])
        resource_name = api_utils.escape_service_name(normalized_name, max_length=50)
        
        # 获取 correlation_id
        correlation_id = data.get('correlation_id', '')
        
        # 收集要返回的信息
        result = {
            'id': '',
            'name': resource_name,
            'namespace': namespace,
            'correlation_id': correlation_id,
            'deleted_resources': [],
            'pods': ''
        }
        
        # 在删除前，查询 Pod 列表
        label_selector = f"{const.Tag.POD_AUTO_TAG}={resource_name}"
        pod_list = []
        try:
            pods = k8s_client.list_pod(namespace, label_selector=label_selector)
            if pods and pods.items:
                for pod in pods.items:
                    pod_list.append(pod.metadata.name)
                LOG.info('Found %d pods for StatefulSet %s in namespace %s', 
                        len(pod_list), resource_name, namespace)
        except Exception as e:
            LOG.warning('Failed to query pods for StatefulSet %s: %s', resource_name, str(e))
        
        result['pods'] = ';'.join(pod_list) if pod_list else ''
        
        # 删除 StatefulSet（Pod 会被 Kubernetes 自动删除，因为有 OwnerReference）
        exists_resource = k8s_client.get_statefulset(resource_name, namespace)
        if exists_resource is not None:
            result['id'] = exists_resource.metadata.uid
            LOG.info('Deleting StatefulSet: %s (uid=%s) in namespace: %s', 
                    resource_name, result['id'], namespace)
            k8s_client.delete_statefulset(resource_name, namespace)
            result['deleted_resources'].append(f"StatefulSet/{resource_name}")
        else:
            LOG.warning('StatefulSet %s not found in namespace: %s', resource_name, namespace)
        
        # 删除关联的 Headless Service（如果存在）
        # 【修复】无论用户是否指定 serviceName，都要规范化（移除端口号后缀）
        raw_name = data.get('serviceName', data['name'])
        base_service_name = api_utils.normalize_statefulset_name(raw_name)
        service_name = api_utils.escape_service_name(base_service_name)
        exists_service = k8s_client.get_service(service_name, namespace)
        if exists_service is not None:
            LOG.info('Deleting Headless Service: %s in namespace: %s', service_name, namespace)
            k8s_client.delete_service(service_name, namespace)
            result['deleted_resources'].append(f"Service/{service_name}")
        else:
            LOG.debug('Headless Service %s not found in namespace: %s', service_name, namespace)
        
        for svc_name in self._delete_port_services(k8s_client, data, resource_name):
            result['deleted_resources'].append('Service/%s' % svc_name)
        
        # Pod 会被 Kubernetes 自动删除（通过 OwnerReference）
        LOG.info('Pods managed by StatefulSet %s will be automatically deleted by Kubernetes', resource_name)
        
        # 将已删除资源列表转换为字符串
        result['deleted_resources'] = ';'.join(result['deleted_resources']) if result['deleted_resources'] else ''
        
        # 记录删除结果到日志
        LOG.info('StatefulSet destroy result: id=%s, name=%s, namespace=%s, correlation_id=%s, deleted_resources=%s, pods=%s',
                result['id'], result['name'], result['namespace'], result['correlation_id'],
                result['deleted_resources'], result['pods'])
        
        # TODO: k8s为异步接口，是否需要等待真正执行完毕
        return result


class DaemonSet:
    def to_resource(self, k8s_client, data, cluster_info):
        """将输入数据转换为 K8s DaemonSet 资源定义"""
        LOG.info('[DaemonSet-API] to_resource started for %s', data.get('name'))
        
        resource_id = data['correlation_id']
        resource_name = api_utils.escape_name(data['name'])
        resource_namespace = data['namespace']
        LOG.info('[DaemonSet-API] Resource info: id=%s, name=%s, namespace=%s', 
                 resource_id, resource_name, resource_namespace)
        
        resource_tags = api_utils.convert_tag(data.get('tags', []))
        resource_tags[const.Tag.DAEMONSET_ID_TAG] = resource_id
        LOG.debug('[DaemonSet-API] Resource tags: %s', resource_tags)
        
        pod_spec_tags = api_utils.convert_tag(data.get('pod_tags', []))
        pod_spec_tags[const.Tag.POD_AUTO_TAG] = resource_name
        
        # 添加 correlation_id 作为 Pod 标签
        if data.get('correlation_id'):
            pod_spec_tags['correlation_id'] = api_utils.escape_label_value(data['correlation_id'])
        
        LOG.debug('[DaemonSet-API] Pod spec tags: %s', pod_spec_tags)
        
        pod_spec_envs = api_utils.convert_env(data.get('envs', []))
        LOG.info('[DaemonSet-API] Converted %d environment variables', len(pod_spec_envs))
        
        # 如果提供了 image_port，自动注入 PORT 环境变量
        if data.get('image_port'):
            image_port_str = data.get('image_port', '').strip()
            # 解析端口号（支持 "9200/tcp" 或 "9200" 格式）
            port_number = image_port_str.split('/')[0].strip()
            if port_number.isdigit():
                # 检查是否已经存在 PORT 环境变量
                has_port_env = any(env.get('name') == 'PORT' for env in pod_spec_envs)
                if not has_port_env:
                    pod_spec_envs.append({
                        'name': 'PORT',
                        'value': port_number
                    })
                    LOG.info('[DaemonSet-API] Auto-injected PORT=%s from image_port parameter', port_number)
                else:
                    LOG.debug('[DaemonSet-API] PORT environment variable already exists, skipping auto-injection')
            else:
                LOG.warning('[DaemonSet-API] Invalid image_port format: %s, expected format like "9200/tcp"', image_port_str)
        
        # 自动注入 Kubernetes Downward API 环境变量
        pod_spec_envs.extend([
            {
                'name': 'HOST_IP',
                'valueFrom': {
                    'fieldRef': {
                        'fieldPath': 'status.hostIP'
                    }
                }
            },
            {
                'name': 'POD_IP',
                'valueFrom': {
                    'fieldRef': {
                        'fieldPath': 'status.podIP'
                    }
                }
            },
            {
                'name': 'POD_NAME',
                'valueFrom': {
                    'fieldRef': {
                        'fieldPath': 'metadata.name'
                    }
                }
            },
            {
                'name': 'NODE_NAME',
                'valueFrom': {
                    'fieldRef': {
                        'fieldPath': 'spec.nodeName'
                    }
                }
            }
        ])
        LOG.debug('[DaemonSet-API] Added Downward API env vars, total env vars: %d', len(pod_spec_envs))
        
        pod_spec_src_vols, pod_spec_mnt_vols = api_utils.convert_volume(data.get('volumes', []))
        LOG.info('[DaemonSet-API] Converted volumes: %d source volumes, %d mount volumes', 
                 len(pod_spec_src_vols), len(pod_spec_mnt_vols))
        
        pod_spec_limit = api_utils.convert_resource_limit(data.get('cpu', None), data.get('memory', None))
        LOG.info('[DaemonSet-API] Resource limits: %s', pod_spec_limit)
        
        # 从数据库的 cluster_info 中读取私有仓库地址
        private_registry = cluster_info.get('private_registry', '')
        LOG.info('[DaemonSet-API] Private registry: %s', private_registry or '(none)')
        
        # 构建完整的镜像地址
        image_name = data['image_name'].strip()
        if private_registry:
            full_image_name = f"{private_registry}/{image_name}"
            LOG.info('[DaemonSet-API] Using private registry, full image: %s', full_image_name)
        else:
            full_image_name = image_name
            LOG.info('[DaemonSet-API] Using public image: %s', full_image_name)
        
        # 构建 images 数组格式
        images_data = [{
            'name': full_image_name,
            'ports': data.get('image_port', '')
        }]
        LOG.debug('[DaemonSet-API] Images data: %s', images_data)
        
        # 获取 deploy_script（可选）
        deploy_script = data.get('deploy_script')
        if deploy_script:
            LOG.info('[DaemonSet-API] Using deploy_script: %s', deploy_script.replace('\n', '\\n'))
        
        containers = api_utils.convert_container(images_data, pod_spec_envs, pod_spec_mnt_vols, pod_spec_limit, deploy_script)
        LOG.info('[DaemonSet-API] Converted %d containers', len(containers))
        
        # 处理镜像拉取凭据
        image_pull_username = cluster_info.get('image_pull_username', '')
        image_pull_password = k8s_utils.get_image_pull_password(cluster_info)
        LOG.info('[DaemonSet-API] Image pull credentials: username=%s, password=%s', 
                 image_pull_username or '(none)', '***' if image_pull_password else '(none)')
        
        registry_secrets = []
        if image_pull_username and image_pull_password:
            LOG.info('[DaemonSet-API] Converting registry secrets...')
            registry_secrets = api_utils.convert_registry_secret(k8s_client, images_data, resource_namespace,
                                                                 image_pull_username,
                                                                 image_pull_password)
            LOG.info('[DaemonSet-API] Registry secrets created: %s', registry_secrets)
        else:
            LOG.info('[DaemonSet-API] No registry credentials provided, skipping secret creation')
        
        # 构建 Pod 模板
        LOG.info('[DaemonSet-API] Building Pod template...')
        pod_template = {
            'metadata': {
                'labels': pod_spec_tags
            },
            'spec': {
                'containers': containers,
                'volumes': pod_spec_src_vols,
                'restartPolicy': 'Always'
            }
        }
        
        # 设置镜像拉取凭据
        if registry_secrets:
            pod_template['spec']['imagePullSecrets'] = registry_secrets
            LOG.info('[DaemonSet-API] Added imagePullSecrets to Pod template')
        
        # 处理节点选择器
        if data.get('node_selector'):
            pod_template['spec']['nodeSelector'] = data['node_selector']
            LOG.info('[DaemonSet-API] Added nodeSelector: %s', data['node_selector'])
        else:
            LOG.debug('[DaemonSet-API] No nodeSelector specified')
        
        # 处理容忍度（tolerations）
        if data.get('tolerations'):
            pod_template['spec']['tolerations'] = data['tolerations']
            LOG.info('[DaemonSet-API] Added tolerations: %s', data['tolerations'])
        else:
            LOG.debug('[DaemonSet-API] No tolerations specified')
        
        # 构建 DaemonSet 资源定义
        LOG.info('[DaemonSet-API] Building DaemonSet resource definition...')
        daemonset_body = {
            'apiVersion': 'apps/v1',
            'kind': 'DaemonSet',
            'metadata': {
                'name': resource_name,
                'namespace': resource_namespace,
                'labels': resource_tags
            },
            'spec': {
                'selector': {
                    'matchLabels': {
                        const.Tag.POD_AUTO_TAG: resource_name
                    }
                },
                'template': pod_template,
                'updateStrategy': {
                    'type': 'RollingUpdate',
                    'rollingUpdate': {
                        'maxUnavailable': 1
                    }
                }
            }
        }
        
        LOG.info('[DaemonSet-API] DaemonSet resource definition built successfully')
        LOG.debug('[DaemonSet-API] DaemonSet body: %s', daemonset_body)
        return daemonset_body

    def apply(self, data):
        """创建或更新 DaemonSet"""
        LOG.info('=' * 80)
        LOG.info('[DaemonSet-API] ========== DaemonSet Apply Started ==========')
        LOG.info('[DaemonSet-API] Request data: name=%s, cluster=%s, namespace=%s', 
                 data.get('name'), data.get('cluster'), data.get('namespace'))
        LOG.debug('[DaemonSet-API] Full request data: %s', data)
        
        resource_id = data['correlation_id']
        LOG.info('[DaemonSet-API] Resource ID (correlation_id): %s', resource_id)
        
        LOG.info('[DaemonSet-API] Step 1/7: Querying cluster info from database...')
        cluster_info = db_resource.Cluster().list({'name': data['cluster']})
        if not cluster_info:
            LOG.error('[DaemonSet-API] Cluster not found: %s', data['cluster'])
            raise exceptions.ValidationError(
                attribute='cluster',
                message=_('name of cluster(%(name)s) not found' % {'name': data['cluster']})
            )
        cluster_info = cluster_info[0]
        LOG.info('[DaemonSet-API] ✓ Cluster found: %s (api_server=%s)', 
                 cluster_info['name'], cluster_info.get('api_server'))
        
        # 确保 namespace 有值
        LOG.info('[DaemonSet-API] Step 2/7: Validating namespace...')
        if not data.get('namespace') or data['namespace'].strip() == '':
            data['namespace'] = 'default'
            LOG.warning('[DaemonSet-API] namespace not provided for DaemonSet %s, using default', data.get('name'))
        LOG.info('[DaemonSet-API] ✓ Namespace: %s', data['namespace'])
        
        # 确保 api_server 有正确的协议前缀
        LOG.info('[DaemonSet-API] Step 3/7: Preparing API server URL...')
        api_server = cluster_info['api_server']
        if not api_server.startswith('https://') and not api_server.startswith('http://'):
            api_server = 'https://' + api_server
            LOG.warning('[DaemonSet-API] api_server missing protocol, adding https:// prefix: %s', api_server)
        LOG.info('[DaemonSet-API] ✓ API Server URL: %s', api_server)
        
        LOG.info('[DaemonSet-API] Step 4/7: Creating K8s client...')
        try:
            k8s_auth = k8s.AuthToken(api_server, cluster_info['token'])
            k8s_client = k8s.Client(k8s_auth)
            LOG.info('[DaemonSet-API] ✓ K8s client created successfully')
        except Exception as e:
            LOG.error('[DaemonSet-API] ✗ Failed to create K8s client: %s', str(e), exc_info=True)
            raise
        
        LOG.info('[DaemonSet-API] Step 5/7: Ensuring namespace exists...')
        try:
            k8s_client.ensure_namespace(data['namespace'])
            LOG.info('[DaemonSet-API] ✓ Namespace ensured: %s', data['namespace'])
        except Exception as e:
            LOG.error('[DaemonSet-API] ✗ Failed to ensure namespace: %s', str(e), exc_info=True)
            raise
        
        resource_name = api_utils.escape_name(data['name'])
        LOG.info('[DaemonSet-API] Escaped resource name: %s -> %s', data['name'], resource_name)
        
        LOG.info('[DaemonSet-API] Step 6/7: Checking if DaemonSet exists...')
        try:
            exists_resource = k8s_client.get_daemonset(resource_name, data['namespace'])
            if exists_resource is None:
                LOG.info('[DaemonSet-API] DaemonSet does not exist, will create new one')
            else:
                LOG.info('[DaemonSet-API] DaemonSet exists, will update it')
        except Exception as e:
            LOG.error('[DaemonSet-API] ✗ Failed to check DaemonSet existence: %s', str(e), exc_info=True)
            raise
        
        LOG.info('[DaemonSet-API] Step 7/7: Creating/Updating DaemonSet...')
        LOG.info('[DaemonSet-API] Converting data to K8s resource...')
        daemonset_body = self.to_resource(k8s_client, data, cluster_info)
        
        if exists_resource is None:
            try:
                LOG.info('[DaemonSet-API] Calling k8s_client.create_daemonset...')
                exists_resource = k8s_client.create_daemonset(
                    data['namespace'],
                    daemonset_body
                )
                LOG.info('[DaemonSet-API] ✓ Created DaemonSet %s/%s', data['namespace'], resource_name)
            except Exception as e:
                LOG.error('[DaemonSet-API] ✗ Failed to create DaemonSet: %s', str(e), exc_info=True)
                raise
        else:
            try:
                LOG.info('[DaemonSet-API] Using replace instead of patch to avoid field merge issues')
                
                # 使用 replace 而不是 patch,完全替换资源定义
                # 这样可以避免 patch 合并时保留旧字段的问题
                # 注意: replace 需要保留 resourceVersion
                daemonset_body['metadata']['resourceVersion'] = exists_resource.metadata.resource_version
                LOG.info('[DaemonSet-API] Calling k8s_client.replace_daemonset...')
                exists_resource = k8s_client.replace_daemonset(
                    resource_name,
                    data['namespace'],
                    daemonset_body
                )
                LOG.info('[DaemonSet-API] ✓ Updated DaemonSet %s/%s', data['namespace'], resource_name)
            except Exception as e:
                LOG.error('[DaemonSet-API] ✗ Failed to update DaemonSet: %s', str(e), exc_info=True)
                raise
        
        # 等待 DaemonSet 状态更新
        LOG.info('[DaemonSet-API] Waiting for DaemonSet status to update...')
        max_retries = 3
        retry_delay = 2  # 秒
        
        for attempt in range(max_retries):
            try:
                # 等待一段时间让 Kubernetes 更新状态
                if attempt > 0:
                    time.sleep(retry_delay)
                    LOG.info('[DaemonSet-API] Retry %d/%d: Fetching updated DaemonSet status...', attempt + 1, max_retries)
                else:
                    # 第一次也等待一下，让 Kubernetes 有时间初始化
                    time.sleep(1)
                    LOG.info('[DaemonSet-API] Fetching DaemonSet status...')
                
                # 重新获取 DaemonSet 状态
                exists_resource = k8s_client.get_daemonset(resource_name, data['namespace'])
                
                if exists_resource and exists_resource.status:
                    desired = exists_resource.status.desired_number_scheduled or 0
                    current = exists_resource.status.current_number_scheduled or 0
                    ready = exists_resource.status.number_ready or 0
                    available = exists_resource.status.number_available or 0
                    
                    LOG.info('[DaemonSet-API] Current status: desired=%d, current=%d, ready=%d, available=%d',
                            desired, current, ready, available)
                    
                    # 如果 desired > 0，说明状态已经更新，可以返回
                    if desired > 0:
                        LOG.info('[DaemonSet-API] ✓ DaemonSet status updated successfully')
                        break
                    
                    # 如果是最后一次重试，即使 desired=0 也返回
                    if attempt == max_retries - 1:
                        LOG.warning('[DaemonSet-API] Status still shows 0 after %d retries, returning current status', max_retries)
                else:
                    LOG.warning('[DaemonSet-API] Failed to fetch DaemonSet status on attempt %d', attempt + 1)
                    
            except Exception as e:
                LOG.error('[DaemonSet-API] Error fetching DaemonSet status: %s', str(e))
                if attempt == max_retries - 1:
                    LOG.warning('[DaemonSet-API] Using initial status after retries failed')
        
        # 返回结果
        LOG.info('[DaemonSet-API] Preparing result...')
        try:
            result = {
                'correlation_id': resource_id,
                'name': data['name'],
                'namespace': data['namespace'],
                'desired_number_scheduled': exists_resource.status.desired_number_scheduled or 0,
                'current_number_scheduled': exists_resource.status.current_number_scheduled or 0,
                'number_ready': exists_resource.status.number_ready or 0,
                'number_available': exists_resource.status.number_available or 0
            }
            
            LOG.info('[DaemonSet-API] ========== DaemonSet Apply Completed Successfully ==========')
            LOG.info('[DaemonSet-API] Result: %s', result)
            LOG.info('[DaemonSet-API] Status: desired=%s, current=%s, ready=%s, available=%s',
                     result['desired_number_scheduled'],
                     result['current_number_scheduled'],
                     result['number_ready'],
                     result['number_available'])
            LOG.info('=' * 80)
            return result
        except Exception as e:
            LOG.error('[DaemonSet-API] ✗ Failed to prepare result: %s', str(e), exc_info=True)
            raise

    def remove(self, data):
        """删除 DaemonSet"""
        LOG.info('=' * 80)
        LOG.info('[DaemonSet-API] ========== DaemonSet Remove Started ==========')
        LOG.info('[DaemonSet-API] Request: name=%s, cluster=%s, namespace=%s', 
                 data.get('name'), data.get('cluster'), data.get('namespace'))
        
        LOG.info('[DaemonSet-API] Step 1/4: Querying cluster info...')
        cluster_info = db_resource.Cluster().list({'name': data['cluster']})
        if not cluster_info:
            LOG.error('[DaemonSet-API] Cluster not found: %s', data['cluster'])
            raise exceptions.ValidationError(
                attribute='cluster',
                message=_('name of cluster(%(name)s) not found' % {'name': data['cluster']})
            )
        cluster_info = cluster_info[0]
        LOG.info('[DaemonSet-API] ✓ Cluster found: %s', cluster_info['name'])
        
        if not data.get('namespace'):
            data['namespace'] = 'default'
            LOG.info('[DaemonSet-API] Using default namespace')
        
        LOG.info('[DaemonSet-API] Step 2/4: Preparing API server URL...')
        api_server = cluster_info['api_server']
        if not api_server.startswith('https://') and not api_server.startswith('http://'):
            api_server = 'https://' + api_server
        LOG.info('[DaemonSet-API] ✓ API Server: %s', api_server)
        
        LOG.info('[DaemonSet-API] Step 3/4: Creating K8s client...')
        k8s_auth = k8s.AuthToken(api_server, cluster_info['token'])
        k8s_client = k8s.Client(k8s_auth)
        LOG.info('[DaemonSet-API] ✓ K8s client created')
        
        resource_name = api_utils.escape_name(data['name'])
        LOG.info('[DaemonSet-API] Escaped resource name: %s -> %s', data['name'], resource_name)
        
        LOG.info('[DaemonSet-API] Step 4/4: Checking and deleting DaemonSet...')
        exists_resource = k8s_client.get_daemonset(resource_name, data['namespace'])
        
        if exists_resource:
            LOG.info('[DaemonSet-API] DaemonSet exists, deleting...')
            k8s_client.delete_daemonset(resource_name, data['namespace'])
            LOG.info('[DaemonSet-API] ✓ Deleted DaemonSet %s/%s', data['namespace'], resource_name)
            
            result = {
                'name': data['name'],
                'namespace': data['namespace'],
                'status': 'deleted'
            }
        else:
            LOG.warning('[DaemonSet-API] DaemonSet %s/%s not found, nothing to delete', 
                       data['namespace'], resource_name)
            result = {
                'name': data['name'],
                'namespace': data['namespace'],
                'status': 'not_found'
            }
        
        LOG.info('[DaemonSet-API] ========== DaemonSet Remove Completed ==========')
        LOG.info('[DaemonSet-API] Result: %s', result)
        LOG.info('=' * 80)
        return result


class Service:
    def to_resource(self, k8s_client, data):
        resource_id = data['correlation_id']
        # Service 名称必须符合 DNS-1035 规范
        resource_name = api_utils.escape_service_name(data['name'])
        resource_tags = api_utils.convert_tag(data.get('tags', []))
        resource_tags[const.Tag.SERVICE_ID_TAG] = resource_id
        resource_type = data['type']
        resource_headless = 'clusterIP' in data and data['clusterIP'] is None
        resource_cluster_ip = data.get('clusterIP', None)
        resource_session = data.get('sessionAffinity', None)

        ports = api_utils.convert_service_port(data['instances'])
        selectors = api_utils.convert_tag(data['selectors'])
        template = {
            'apiVersion': 'v1',
            'kind': 'Service',
            'metadata': {
                'labels': resource_tags,
                'name': resource_name
            },
            'spec': {
                'type': resource_type,
                'sessionAffinity': resource_session,
                'ports': ports,
                'selector': selectors
            }
        }
        if resource_headless:
            template['spec']['clusterIP'] = 'None'  # Headless Service (必须是字符串 "None")
        elif resource_cluster_ip:
            # not headless & user specific cluster ip, use it
            template['spec']['clusterIP'] = resource_cluster_ip
        return template

    def apply(self, data):
        resource_id = data['correlation_id']
        cluster_info = db_resource.Cluster().list({'name': data['cluster']})
        if not cluster_info:
            raise exceptions.ValidationError(attribute='cluster',
                                             message=_('name of cluster(%(name)s) not found' % {'name': data['cluster']}))
        cluster_info = cluster_info[0]
        
        # 确保 namespace 有值，默认使用 'default'
        if not data.get('namespace') or data['namespace'].strip() == '':
            data['namespace'] = 'default'
            LOG.warning('namespace not provided or empty for Service %s, using default namespace', data.get('name'))
        
        # 确保 api_server 有正确的协议前缀
        api_server = cluster_info['api_server']
        if not api_server.startswith('https://') and not api_server.startswith('http://'):
            api_server = 'https://' + api_server
            LOG.warning('api_server for cluster %s missing protocol, auto-adding https:// prefix: %s', 
                       cluster_info['name'], api_server)
        
        k8s_auth = k8s.AuthToken(api_server, cluster_info['token'])
        k8s_client = k8s.Client(k8s_auth)
        k8s_client.ensure_namespace(data['namespace'])
        # Service 名称必须符合 DNS-1035 规范
        resource_name = api_utils.escape_service_name(data['name'])
        exists_resource = k8s_client.get_service(resource_name, data['namespace'])
        if not exists_resource:
            exists_resource = k8s_client.create_service(data['namespace'], self.to_resource(k8s_client, data))
        else:
            # 使用 replace 而不是 patch，需要保留 resourceVersion
            resource_template = self.to_resource(k8s_client, data)
            resource_template['metadata']['resourceVersion'] = exists_resource.metadata.resource_version
            exists_resource = k8s_client.update_service(resource_name, data['namespace'], resource_template)
        # TODO: k8s为异步接口，是否需要等待真正执行完毕
        
        # Extract clusterIP and ports from the created/updated service
        cluster_ip = exists_resource.spec.cluster_ip if exists_resource.spec.cluster_ip else None
        ports = []
        if exists_resource.spec.ports:
            for port in exists_resource.spec.ports:
                port_info = {
                    'port': port.port,
                    'protocol': port.protocol if port.protocol else 'TCP',
                }
                # targetPort can be int or string (IntOrString type in K8s)
                if port.target_port is not None:
                    port_info['targetPort'] = port.target_port if isinstance(port.target_port, int) else str(port.target_port)
                if port.name:
                    port_info['name'] = port.name
                if port.node_port is not None:
                    port_info['nodePort'] = port.node_port
                ports.append(port_info)
        
        return {
            'id': exists_resource.metadata.uid,
            'name': exists_resource.metadata.name,
            'correlation_id': resource_id,
            'clusterIP': cluster_ip,
            'ports': ports
        }

    def remove(self, data):
        cluster_info = db_resource.Cluster().list({'name': data['cluster']})
        if not cluster_info:
            raise exceptions.ValidationError(attribute='cluster',
                                             message=_('name of cluster(%(name)s) not found' % {'name': data['cluster']}))
        cluster_info = cluster_info[0]
        
        # 确保 api_server 有正确的协议前缀
        api_server = cluster_info['api_server']
        if not api_server.startswith('https://') and not api_server.startswith('http://'):
            api_server = 'https://' + api_server
            LOG.warning('api_server for cluster %s missing protocol, auto-adding https:// prefix: %s', 
                       cluster_info['name'], api_server)
        
        k8s_auth = k8s.AuthToken(api_server, cluster_info['token'])
        k8s_client = k8s.Client(k8s_auth)
        resource_name = api_utils.escape_name(data['name'])
        
        # 获取 correlation_id
        correlation_id = data.get('correlation_id', '')
        
        # 收集要返回的信息
        result = {
            'id': '',
            'name': resource_name,
            'namespace': data.get('namespace', 'default'),
            'correlation_id': correlation_id,
            'deleted_resources': []
        }
        
        exists_resource = k8s_client.get_service(resource_name, data['namespace'])
        if exists_resource is not None:
            result['id'] = exists_resource.metadata.uid
            # 收集 Service 的详细信息
            cluster_ip = exists_resource.spec.cluster_ip if exists_resource.spec.cluster_ip else None
            ports = []
            if exists_resource.spec.ports:
                for port in exists_resource.spec.ports:
                    port_str = f"{port.port}"
                    if port.node_port:
                        port_str += f":{port.node_port}"
                    ports.append(port_str)
            
            result['clusterIP'] = cluster_ip
            result['ports'] = ';'.join(ports) if ports else ''
            
            LOG.info('Deleting Service: %s (uid=%s, clusterIP=%s) in namespace: %s', 
                    resource_name, result['id'], cluster_ip, data['namespace'])
            k8s_client.delete_service(resource_name, data['namespace'])
            result['deleted_resources'].append(f"Service/{resource_name}")
        else:
            LOG.warning('Service %s not found in namespace: %s', resource_name, data['namespace'])
        
        # 将已删除资源列表转换为字符串
        result['deleted_resources'] = ';'.join(result['deleted_resources']) if result['deleted_resources'] else ''
        
        # 记录删除结果到日志
        LOG.info('Service destroy result: id=%s, name=%s, namespace=%s, correlation_id=%s, deleted_resources=%s',
                result['id'], result['name'], result['namespace'], result['correlation_id'], result['deleted_resources'])
        
        # TODO: k8s为异步接口，是否需要等待真正执行完毕
        return result


class Node:
    def label(self, data):
        """查询集群中的所有 node 并更新标签"""
        cluster_name = data['cluster']
        
        # 获取集群信息
        cluster_info = db_resource.Cluster().list({'name': cluster_name})
        if not cluster_info:
            raise exceptions.ValidationError(attribute='cluster',
                                             message=_('name of cluster(%(name)s) not found' % {'name': cluster_name}))
        cluster_info = cluster_info[0]
        
        # 创建 k8s client
        auth = k8s.AuthToken(cluster_info['api_server'], cluster_info['token'])
        k8s_client = k8s.Client(auth)
        
        # 获取所有 node
        nodes = k8s_client.list_node()
        
        # 获取单个标签的 name 和 value
        tag_name = data['tagName']
        tag_value = data['tagValue']
        
        results = []
        for node in nodes.items:
            node_name = node.metadata.name
            
            # 获取现有标签，保留系统标签
            existing_labels = {}
            if node.metadata.labels:
                existing_labels = dict(node.metadata.labels)
            
            # 添加或更新单个标签
            merged_labels = existing_labels.copy()
            merged_labels[tag_name] = tag_value
            
            # 准备 patch body（只更新 labels）
            patch_body = {
                'metadata': {
                    'labels': merged_labels
                }
            }
            
            # 更新 node 标签
            try:
                k8s_client.patch_node(node_name, patch_body)
                results.append({
                    'name': node_name,
                    'id': node.metadata.uid,
                    'labels': merged_labels
                })
                LOG.info('Updated labels for node %s in cluster %s', node_name, cluster_name)
            except Exception as e:
                LOG.error('Failed to update labels for node %s: %s', node_name, str(e))
                raise exceptions.K8sCallError(cluster=cluster_name, message='Failed to update node %s: %s' % (node_name, str(e)))
        
        return {
            'cluster': cluster_name,
            'nodes_updated': len(results),
            'nodes': results
        }
    
    def remove_label(self, data):
        """移除指定 Node 上的指定标签"""
        cluster_name = data['cluster']
        
        # 获取集群信息
        cluster_info = db_resource.Cluster().list({'name': cluster_name})
        if not cluster_info:
            raise exceptions.ValidationError(attribute='cluster',
                                             message=_('name of cluster(%(name)s) not found' % {'name': cluster_name}))
        cluster_info = cluster_info[0]
        
        # 创建 k8s client
        auth = k8s.AuthToken(cluster_info['api_server'], cluster_info['token'])
        k8s_client = k8s.Client(auth)
        
        # 获取要移除标签的标签名
        tag_name = data['tagName']
        
        # 判断是针对指定 Node 还是所有 Node
        node_name = data.get('nodeName')
        
        results = []
        if node_name:
            # 针对指定的 Node
            node = k8s_client.get_node(node_name)
            if not node:
                raise exceptions.ValidationError(attribute='nodeName',
                                                 message=_('node(%(name)s) not found in cluster' % {'name': node_name}))
            
            # 获取现有标签
            existing_labels = {}
            if node.metadata.labels:
                existing_labels = dict(node.metadata.labels)
            
            # 检查标签是否存在
            if tag_name not in existing_labels:
                LOG.warning('Label %s not found on node %s, skipping', tag_name, node_name)
                return {
                    'cluster': cluster_name,
                    'nodes_updated': 0,
                    'message': f'Label {tag_name} not found on node {node_name}'
                }
            
            # 移除指定标签
            updated_labels = existing_labels.copy()
            del updated_labels[tag_name]
            
            # 准备 patch body
            patch_body = {
                'metadata': {
                    'labels': updated_labels
                }
            }
            
            # 更新 node 标签
            try:
                k8s_client.patch_node(node_name, patch_body)
                results.append({
                    'name': node_name,
                    'id': node.metadata.uid,
                    'removed_label': tag_name,
                    'remaining_labels': updated_labels
                })
                LOG.info('Removed label %s from node %s in cluster %s', tag_name, node_name, cluster_name)
            except Exception as e:
                LOG.error('Failed to remove label from node %s: %s', node_name, str(e))
                raise exceptions.K8sCallError(cluster=cluster_name, message='Failed to update node %s: %s' % (node_name, str(e)))
        else:
            # 针对所有 Node
            nodes = k8s_client.list_node()
            
            for node in nodes.items:
                node_name = node.metadata.name
                
                # 获取现有标签
                existing_labels = {}
                if node.metadata.labels:
                    existing_labels = dict(node.metadata.labels)
                
                # 检查标签是否存在
                if tag_name not in existing_labels:
                    LOG.debug('Label %s not found on node %s, skipping', tag_name, node_name)
                    continue
                
                # 移除指定标签
                updated_labels = existing_labels.copy()
                del updated_labels[tag_name]
                
                # 准备 patch body
                patch_body = {
                    'metadata': {
                        'labels': updated_labels
                    }
                }
                
                # 更新 node 标签
                try:
                    k8s_client.patch_node(node_name, patch_body)
                    results.append({
                        'name': node_name,
                        'id': node.metadata.uid,
                        'removed_label': tag_name,
                        'remaining_labels': updated_labels
                    })
                    LOG.info('Removed label %s from node %s in cluster %s', tag_name, node_name, cluster_name)
                except Exception as e:
                    LOG.error('Failed to remove label from node %s: %s', node_name, str(e))
                    # 继续处理其他节点，不中断整个操作
                    continue
        
        return {
            'cluster': cluster_name,
            'nodes_updated': len(results),
            'nodes': results
        }


class ClusterInterconnect:
    """跨集群互联策略管理"""

    def __init__(self):
        self.db_cluster = db_resource.Cluster()

    def create_external_service(self, data):
        """
        创建跨集群服务（使用ExternalName或Endpoint方式）
        参数:
            {
                "local_cluster": "cluster1",  # 本地集群
                "local_namespace": "default",
                "service_name": "remote-service",
                "remote_cluster": "cluster2",  # 远程集群
                "remote_namespace": "default",
                "remote_service_name": "backend-service",
                "service_type": "ExternalName",  # 或 "Endpoint"
                "external_name": "backend.cluster2.svc.cluster.local",  # ExternalName类型
                "endpoints": [  # Endpoint类型
                    {"ip": "10.0.1.100", "ports": [{"port": 8080, "protocol": "TCP"}]}
                ]
            }
        """
        local_cluster_name = data.get('local_cluster')
        local_namespace = data.get('local_namespace', 'default')
        service_name = data.get('service_name')
        remote_cluster_name = data.get('remote_cluster')
        service_type = data.get('service_type', 'ExternalName')

        if not local_cluster_name or not service_name:
            raise exceptions.ValidationError(
                attribute='local_cluster, service_name',
                message=_('local_cluster and service_name are required'))

        # 获取集群信息
        all_clusters = self.db_cluster.list()
        cluster_map = {c['name']: c for c in all_clusters}

        if local_cluster_name not in cluster_map:
            raise exceptions.ValidationError(
                attribute='local_cluster',
                message=_('Local cluster %(name)s not found' % {'name': local_cluster_name}))

        local_cluster = cluster_map[local_cluster_name]
        k8s_auth = k8s.AuthToken(local_cluster['api_server'], local_cluster['token'])
        local_client = k8s.Client(k8s_auth)
        local_client.ensure_namespace(local_namespace)

        # 如果使用Endpoint方式，需要获取远程集群的服务IP
        if service_type == 'Endpoint':
            if not remote_cluster_name:
                raise exceptions.ValidationError(
                    attribute='remote_cluster',
                    message=_('remote_cluster is required when service_type is Endpoint'))

            if remote_cluster_name not in cluster_map:
                raise exceptions.ValidationError(
                    attribute='remote_cluster',
                    message=_('Remote cluster %(name)s not found' % {'name': remote_cluster_name}))

            remote_cluster = cluster_map[remote_cluster_name]
            remote_namespace = data.get('remote_namespace', 'default')
            remote_service_name = data.get('remote_service_name', service_name)

            # 获取远程服务的ClusterIP
            remote_auth = k8s.AuthToken(remote_cluster['api_server'], remote_cluster['token'])
            remote_client = k8s.Client(remote_auth)
            remote_service = remote_client.get_service(remote_service_name, remote_namespace)

            if not remote_service:
                raise exceptions.ValidationError(
                    attribute='remote_service_name',
                    message=_('Remote service %(name)s/%(ns)s not found' %
                              {'name': remote_service_name, 'ns': remote_namespace}))

            cluster_ip = remote_service.spec.cluster_ip
            ports = []
            if remote_service.spec.ports:
                ports = [{'port': p.port, 'protocol': p.protocol or 'TCP'} for p in remote_service.spec.ports]

            # 如果用户提供了自定义endpoints，使用用户的配置
            if data.get('endpoints'):
                endpoints_data = data['endpoints']
            else:
                endpoints_data = [{'ip': cluster_ip, 'ports': ports}]

            # 创建Endpoint
            endpoint_body = {
                'apiVersion': 'v1',
                'kind': 'Endpoints',
                'metadata': {
                    'name': service_name,
                    'namespace': local_namespace,
                    'labels': {
                        'wecube.interconnect': 'true',
                        'remote.cluster': remote_cluster_name
                    }
                },
                'subsets': []
            }

            # 构建subsets
            subsets = []
            for ep_data in endpoints_data:
                ep_ip = ep_data.get('ip')
                ep_ports = ep_data.get('ports', ports)
                if ep_ip:
                    subset = {
                        'addresses': [{'ip': ep_ip}],
                        'ports': [{'port': p['port'], 'protocol': p.get('protocol', 'TCP')} for p in ep_ports]
                    }
                    subsets.append(subset)
            endpoint_body['subsets'] = subsets

            existing_endpoint = local_client.get_endpoint(service_name, local_namespace)
            if existing_endpoint:
                local_client.update_endpoint(service_name, local_namespace, endpoint_body)
            else:
                local_client.create_endpoint(local_namespace, endpoint_body)

            # 创建无selector的Service
            service_body = {
                'apiVersion': 'v1',
                'kind': 'Service',
                'metadata': {
                    'name': service_name,
                    'namespace': local_namespace,
                    'labels': {
                        'wecube.interconnect': 'true',
                        'remote.cluster': remote_cluster_name
                    }
                },
                'spec': {
                    'type': 'ClusterIP',
                    'ports': [{'port': p['port'], 'protocol': p.get('protocol', 'TCP'), 'targetPort': p['port']}
                             for p in ports] if ports else []
                }
            }

        else:  # ExternalName类型
            external_name = data.get('external_name')
            if not external_name:
                # 自动构建外部名称
                if not remote_cluster_name:
                    raise exceptions.ValidationError(
                        attribute='external_name or remote_cluster',
                        message=_('external_name or remote_cluster is required for ExternalName type'))
                remote_namespace = data.get('remote_namespace', 'default')
                remote_service_name = data.get('remote_service_name', service_name)
                external_name = f"{remote_service_name}.{remote_namespace}.svc.{remote_cluster_name}.local"

            ports = data.get('ports', [{'port': 80, 'protocol': 'TCP'}])
            service_body = {
                'apiVersion': 'v1',
                'kind': 'Service',
                'metadata': {
                    'name': service_name,
                    'namespace': local_namespace,
                    'labels': {
                        'wecube.interconnect': 'true',
                        'service.type': 'ExternalName'
                    }
                },
                'spec': {
                    'type': 'ExternalName',
                    'externalName': external_name,
                    'ports': [{'port': p['port'], 'protocol': p.get('protocol', 'TCP')} for p in ports]
                }
            }

        # 创建或更新Service
        existing_service = local_client.get_service(service_name, local_namespace)
        if existing_service:
            # 使用 replace 而不是 patch，需要保留 resourceVersion
            service_body['metadata']['resourceVersion'] = existing_service.metadata.resource_version
            local_client.update_service(service_name, local_namespace, service_body)
        else:
            local_client.create_service(local_namespace, service_body)

        return {
            'id': '',
            'name': service_name,
            'cluster': local_cluster_name,
            'namespace': local_namespace,
            'type': service_type,
            'status': 'created'
        }

    def create_network_policy(self, data):
        """
        创建跨集群网络策略
        参数:
            {
                "cluster": "cluster1",
                "namespace": "default",
                "policy_name": "allow-cross-cluster",
                "pod_selector": {"app": "frontend"},  # 应用策略的Pod
                "allowed_clusters": ["cluster2"],  # 允许访问的远程集群
                "allowed_ports": [{"port": 8080, "protocol": "TCP"}],
                "direction": "egress"  # egress/ingress
            }
        """
        cluster_name = data.get('cluster')
        namespace = data.get('namespace', 'default')
        policy_name = data.get('policy_name')

        if not cluster_name or not policy_name:
            raise exceptions.ValidationError(
                attribute='cluster, policy_name',
                message=_('cluster and policy_name are required'))

        all_clusters = self.db_cluster.list()
        cluster_map = {c['name']: c for c in all_clusters}

        if cluster_name not in cluster_map:
            raise exceptions.ValidationError(
                attribute='cluster',
                message=_('Cluster %(name)s not found' % {'name': cluster_name}))

        cluster = cluster_map[cluster_name]
        k8s_auth = k8s.AuthToken(cluster['api_server'], cluster['token'])
        k8s_client = k8s.Client(k8s_auth)
        k8s_client.ensure_namespace(namespace)

        # 获取远程集群的Pod CIDR范围（需要预先配置）
        allowed_clusters = data.get('allowed_clusters', [])
        pod_selector = data.get('pod_selector', {})
        direction = data.get('direction', 'egress')
        allowed_ports = data.get('allowed_ports', [])

        # 构建网络策略
        policy_body = {
            'apiVersion': 'networking.k8s.io/v1',
            'kind': 'NetworkPolicy',
            'metadata': {
                'name': policy_name,
                'namespace': namespace
            },
            'spec': {
                'podSelector': {
                    'matchLabels': pod_selector
                }
            }
        }

        if direction == 'egress':
            # 出站策略：允许访问远程集群
            egress_rules = []
            for remote_cluster in allowed_clusters:
                # 通过namespace selector匹配远程集群的命名空间
                # 假设远程集群的命名空间有cluster标签
                egress_rule = {
                    'to': [{
                        'namespaceSelector': {
                            'matchLabels': {'cluster': remote_cluster}
                        }
                    }]
                }
                if allowed_ports:
                    egress_rule['ports'] = [
                        {'protocol': p.get('protocol', 'TCP'), 'port': p['port']} for p in allowed_ports
                    ]
                egress_rules.append(egress_rule)
            if egress_rules:
                policy_body['spec']['egress'] = egress_rules
        else:
            # 入站策略：允许来自远程集群的访问
            ingress_rules = []
            for remote_cluster in allowed_clusters:
                ingress_rule = {
                    'from': [{
                        'namespaceSelector': {
                            'matchLabels': {'cluster': remote_cluster}
                        }
                    }]
                }
                if allowed_ports:
                    ingress_rule['ports'] = [
                        {'protocol': p.get('protocol', 'TCP'), 'port': p['port']} for p in allowed_ports
                    ]
                ingress_rules.append(ingress_rule)
            if ingress_rules:
                policy_body['spec']['ingress'] = ingress_rules

        existing_policy = k8s_client.get_network_policy(policy_name, namespace)
        if existing_policy:
            k8s_client.update_network_policy(policy_name, namespace, policy_body)
        else:
            k8s_client.create_network_policy(namespace, policy_body)

        return {
            'id': '',
            'name': policy_name,
            'cluster': cluster_name,
            'namespace': namespace,
            'status': 'created'
        }

    def setup_interconnect(self, data):
        """
        一键设置跨集群互联（创建Service + NetworkPolicy）
        参数:
            {
                "local_cluster": "cluster1",
                "remote_cluster": "cluster2",
                "local_namespace": "default",
                "remote_namespace": "default",
                "service_name": "backend",
                "service_type": "Endpoint",
                "enable_network_policy": true
            }
        """
        # 创建跨集群服务
        service_data = {
            'local_cluster': data['local_cluster'],
            'local_namespace': data.get('local_namespace', 'default'),
            'service_name': data['service_name'],
            'remote_cluster': data['remote_cluster'],
            'remote_namespace': data.get('remote_namespace', 'default'),
            'service_type': data.get('service_type', 'Endpoint')
        }
        service_result = self.create_external_service(service_data)

        result = {
            'service': service_result,
            'network_policy': None
        }

        # 如果需要，创建网络策略
        if data.get('enable_network_policy'):
            policy_data = {
                'cluster': data['local_cluster'],
                'namespace': data.get('local_namespace', 'default'),
                'policy_name': f"allow-{data['remote_cluster']}",
                'pod_selector': {'app': data['service_name']},
                'allowed_clusters': [data['remote_cluster']],
                'direction': 'egress',
                'allowed_ports': []  # 可以从service中获取，这里简化处理
            }
            try:
                policy_result = self.create_network_policy(policy_data)
                result['network_policy'] = policy_result
            except Exception as e:
                LOG.warning('Failed to create network policy: %s', str(e))
                # 不阻止service创建，只记录警告

        return result


class SharedPVC:
    """
    共享 PVC 管理：创建可供多个 Pod 共用的 PersistentVolumeClaim。
    共享的核心在于 accessMode=ReadWriteMany，要求后端 StorageClass 支持该模式（如 NFS、CephFS）。
    """

    def _get_k8s_client(self, data):
        cluster_name = data['cluster']
        LOG.info('[SharedPVC] Looking up cluster info for cluster=%s', cluster_name)
        cluster_info = db_resource.Cluster().list({'name': cluster_name})
        if not cluster_info:
            LOG.error('[SharedPVC] Cluster not found: %s', cluster_name)
            raise exceptions.ValidationError(
                attribute='cluster',
                message=_('name of cluster(%(name)s) not found') % {'name': cluster_name}
            )
        cluster_info = cluster_info[0]
        api_server = cluster_info['api_server']
        if not api_server.startswith('https://') and not api_server.startswith('http://'):
            api_server = 'https://' + api_server
            LOG.warning('[SharedPVC] api_server missing protocol prefix, auto-added https://: %s', api_server)
        LOG.info('[SharedPVC] Cluster found: name=%s, api_server=%s', cluster_name, api_server)
        k8s_auth = k8s.AuthToken(api_server, cluster_info['token'])
        return k8s.Client(k8s_auth), cluster_info

    def to_resource(self, data):
        pvc_name = api_utils.escape_name(data['name'])
        LOG.debug('[SharedPVC] to_resource: original name=%s -> escaped name=%s', data['name'], pvc_name)
        labels = {const.Tag.PVC_ID_TAG: data['correlation_id']}
        if data.get('instanceId'):
            labels['instanceId'] = api_utils.escape_label_value(data['instanceId'])
            LOG.debug('[SharedPVC] to_resource: instanceId label added: %s', labels['instanceId'])
        manifest = {
            'apiVersion': 'v1',
            'kind': 'PersistentVolumeClaim',
            'metadata': {
                'name': pvc_name,
                'namespace': data['namespace'],
                'labels': labels
            },
            'spec': {
                # 共享 PVC 的核心：accessModes 决定多 Pod 并发访问能力
                # ReadWriteMany  — 多节点多 Pod 同时读写（共享场景首选，需 StorageClass 支持）
                # ReadOnlyMany   — 多节点多 Pod 只读共享
                # ReadWriteOnce  — 单节点读写（兼容普通场景）
                'accessModes': [data['accessMode']],
                'storageClassName': data['storageClass'],
                'resources': {
                    'requests': {
                        'storage': data['capacity']  # 已在 controller 层转换为 Gi 格式
                    }
                }
            }
        }
        LOG.debug('[SharedPVC] to_resource: manifest built: name=%s, namespace=%s, accessModes=%s, '
                  'storageClass=%s, storage=%s, labels=%s',
                  pvc_name, data['namespace'], manifest['spec']['accessModes'],
                  manifest['spec']['storageClassName'],
                  manifest['spec']['resources']['requests']['storage'],
                  labels)
        return manifest

    def apply(self, data):
        LOG.info('[SharedPVC] ===== apply start =====')
        LOG.info('[SharedPVC] apply request: cluster=%s, name=%s, namespace=%s, capacity=%s, '
                 'accessMode=%s, storageClass=%s, instanceId=%s, correlation_id=%s',
                 data.get('cluster'), data.get('name'), data.get('namespace'), data.get('capacity'),
                 data.get('accessMode'), data.get('storageClass'),
                 data.get('instanceId'), data.get('correlation_id'))

        LOG.info('[SharedPVC] Step 1: Getting k8s client for cluster=%s', data.get('cluster'))
        k8s_client, cluster_info = self._get_k8s_client(data)
        LOG.info('[SharedPVC] Step 1 done: k8s client ready, api_server=%s',
                 cluster_info.get('api_server'))

        namespace = data['namespace']
        LOG.info('[SharedPVC] Step 2: Ensuring namespace=%s exists', namespace)
        k8s_client.ensure_namespace(namespace)
        LOG.info('[SharedPVC] Step 2 done: namespace=%s ensured', namespace)

        pvc_name = api_utils.escape_name(data['name'])
        LOG.info('[SharedPVC] Step 3: Checking if PVC %s/%s already exists', namespace, pvc_name)
        pvc_manifest = self.to_resource(data)

        existing = k8s_client.get_pvc(pvc_name, namespace)
        if existing is not None:
            existing_storage = existing.spec.resources.requests.get('storage', 'unknown') if existing.spec else 'unknown'
            existing_access_modes = existing.spec.access_modes if existing.spec else []
            existing_storage_class = existing.spec.storage_class_name if existing.spec else 'unknown'
            existing_phase = str(existing.status.phase) if existing.status else 'Unknown'
            LOG.info('[SharedPVC] PVC %s/%s already exists (phase=%s), skip creation. '
                     'Existing spec: storage=%s, accessModes=%s, storageClass=%s. '
                     'Requested spec: storage=%s, accessMode=%s, storageClass=%s',
                     namespace, pvc_name, existing_phase,
                     existing_storage, existing_access_modes, existing_storage_class,
                     data.get('capacity'), data.get('accessMode'), data.get('storageClass'))
            result = {
                'id': existing.metadata.uid,
                'name': existing.metadata.name,
                'namespace': existing.metadata.namespace,
                'correlation_id': data['correlation_id'],
                'status': existing_phase
            }
            LOG.info('[SharedPVC] ===== apply end (already exists) ===== result=%s', result)
            return result

        LOG.info('[SharedPVC] Step 4: PVC does not exist, creating PVC %s/%s', namespace, pvc_name)
        LOG.debug('[SharedPVC] PVC manifest to create: %s', pvc_manifest)
        result = k8s_client.create_pvc(namespace, pvc_manifest)
        created_phase = str(result.status.phase) if result.status else 'Pending'
        LOG.info('[SharedPVC] Step 4 done: PVC %s/%s created successfully, uid=%s, phase=%s',
                 namespace, pvc_name, result.metadata.uid, created_phase)

        ret = {
            'id': result.metadata.uid,
            'name': result.metadata.name,
            'namespace': result.metadata.namespace,
            'correlation_id': data['correlation_id'],
            'status': created_phase
        }
        LOG.info('[SharedPVC] ===== apply end (created) ===== result=%s', ret)
        return ret

    def remove(self, data):
        LOG.info('[SharedPVC] ===== remove start =====')
        LOG.info('[SharedPVC] remove request: cluster=%s, name=%s, namespace=%s',
                 data.get('cluster'), data.get('name'), data.get('namespace'))

        LOG.info('[SharedPVC] Step 1: Getting k8s client for cluster=%s', data.get('cluster'))
        k8s_client, cluster_info = self._get_k8s_client(data)
        LOG.info('[SharedPVC] Step 1 done: k8s client ready, api_server=%s',
                 cluster_info.get('api_server'))

        pvc_name = api_utils.escape_name(data['name'])
        namespace = data.get('namespace', 'default')

        LOG.info('[SharedPVC] Step 2: Checking if PVC %s/%s exists before deletion', namespace, pvc_name)
        existing = k8s_client.get_pvc(pvc_name, namespace)
        if existing is None:
            LOG.info('[SharedPVC] PVC %s/%s not found, nothing to delete (idempotent)', namespace, pvc_name)
            result = {'name': pvc_name, 'namespace': namespace, 'correlation_id': data.get('correlation_id', '')}
            LOG.info('[SharedPVC] ===== remove end (not found, skip) ===== result=%s', result)
            return result

        existing_phase = str(existing.status.phase) if existing.status else 'Unknown'
        LOG.info('[SharedPVC] Step 3: Deleting PVC %s/%s (current phase=%s)', namespace, pvc_name, existing_phase)
        k8s_client.delete_pvc(pvc_name, namespace)
        LOG.info('[SharedPVC] Step 3 done: PVC %s/%s deleted successfully', namespace, pvc_name)

        result = {'name': pvc_name, 'namespace': namespace, 'correlation_id': data.get('correlation_id', '')}
        LOG.info('[SharedPVC] ===== remove end (deleted) ===== result=%s', result)
        return result


class PackageDeploy:
    """Download a package to a workload volume or directly to an existing PVC."""

    # Job 等待超时（秒）
    JOB_WAIT_TIMEOUT = 600
    # 轮询间隔（秒）
    JOB_POLL_INTERVAL = 5

    def _get_k8s_client(self, data):
        cluster_name = data['cluster']
        LOG.info('[PackageDeploy] Looking up cluster info for cluster=%s', cluster_name)
        cluster_info = db_resource.Cluster().list({'name': cluster_name})
        if not cluster_info:
            LOG.error('[PackageDeploy] Cluster not found: %s', cluster_name)
            raise exceptions.ValidationError(
                attribute='cluster',
                message=_('name of cluster(%(name)s) not found') % {'name': cluster_name}
            )
        cluster_info = cluster_info[0]
        api_server = cluster_info['api_server']
        if not api_server.startswith('https://') and not api_server.startswith('http://'):
            api_server = 'https://' + api_server
        LOG.info('[PackageDeploy] Cluster found: name=%s, api_server=%s', cluster_name, api_server)
        k8s_auth = k8s.AuthToken(api_server, cluster_info['token'])
        return k8s.Client(k8s_auth), cluster_info

    def _build_job_name(self, correlation_id, pvc_name=None):
        if pvc_name is None:
            # Preserve the Job name returned by the standalone PVC API.
            suffix = hashlib.md5(correlation_id.encode('utf-8')).hexdigest()[:8]
        else:
            identity = '%s\n%s' % (correlation_id, pvc_name)
            suffix = hashlib.sha256(identity.encode('utf-8')).hexdigest()[:16]
        return 'pkg-deploy-%s' % suffix

    @staticmethod
    def _replica_names(statefulset, template_name):
        spec = statefulset.spec
        start = getattr(getattr(spec, 'ordinals', None), 'start', None) or 0
        replicas = 1 if spec.replicas is None else spec.replicas
        return ['%s-%s-%d' % (template_name, statefulset.metadata.name, i)
                for i in range(start, start + replicas)]

    @staticmethod
    def _claims(k8s_client, namespace, names):
        if len(names) == 1:
            pvc = k8s_client.get_pvc(names[0], namespace)
            if pvc is None:
                raise exceptions.ValidationError(
                    attribute='pvc_name', msg='PVC %s/%s does not exist' % (namespace, names[0]))
            return [pvc]
        claims = {item.metadata.name: item for item in k8s_client.list_pvc(namespace).items}
        missing = [name for name in names if name not in claims]
        if missing:
            raise exceptions.ValidationError(
                attribute='pvc_name', msg='StatefulSet PVCs do not exist yet: %s' % ', '.join(missing))
        return [claims[name] for name in names]

    def _target_pvcs(self, k8s_client, namespace, pvc_name):
        """Legacy requests identify a standalone PVC or one existing replica by its full name."""
        prefix, separator, ordinal = pvc_name.rpartition('-')
        matches = []
        if separator and ordinal.isascii() and ordinal.isdecimal() and str(int(ordinal)) == ordinal:
            for sts in k8s_client.list_statefulset(namespace).items:
                for template in sts.spec.volume_claim_templates or []:
                    if prefix == '%s-%s' % (template.metadata.name, sts.metadata.name):
                        matches.append(self._replica_names(sts, template.metadata.name))
        if not matches:
            return self._claims(k8s_client, namespace, [pvc_name]), False
        if len(matches) != 1:
            raise exceptions.ValidationError(
                attribute='pvc_name', msg='PVC %s matches more than one StatefulSet claim template' % pvc_name)
        if pvc_name not in matches[0]:
            raise exceptions.ValidationError(
                attribute='pvc_name', msg='PVC %s is outside the current StatefulSet replica range' % pvc_name)
        return self._claims(k8s_client, namespace, matches[0]), True

    @staticmethod
    def _volume_path(pod_spec, volume_name, target_path):
        """Map an application directory to a directory relative to the root mounted by the Job."""
        target = PurePosixPath(target_path or '/')
        if '..' in target.parts or target.root == '//':
            raise exceptions.ValidationError(attribute='target_path', msg='Invalid target path: %s' % target)
        # "/" is the existing default. Relative paths are relative to the mounted directory.
        if target == PurePosixPath('/'):
            target = PurePosixPath('.')
        mounts = set()
        for container in pod_spec.containers:
            for mount in container.volume_mounts or []:
                if mount.name != volume_name:
                    continue
                root = PurePosixPath(mount.mount_path)
                if target.is_absolute() and target != root and root not in target.parents:
                    continue
                if mount.sub_path_expr:
                    raise exceptions.ValidationError(
                        attribute='target_path', msg='Cannot resolve subPathExpr for volume %s' % volume_name)
                relative = target.relative_to(root) if target.is_absolute() else target
                destination = root / relative
                for other in container.volume_mounts:
                    nested = PurePosixPath(other.mount_path)
                    if root in nested.parents and (nested == destination or nested in destination.parents):
                        raise exceptions.ValidationError(
                            attribute='target_path', msg='Target is covered by another mount at %s' % nested)
                mounts.add((root, PurePosixPath(mount.sub_path or '.'), relative))
        if len(mounts) != 1:
            raise exceptions.ValidationError(
                attribute='target_path',
                msg='Expected one mount for volume %s at %s, found %s' % (volume_name, target, sorted(mounts)))
        _, sub_path, relative = mounts.pop()
        if sub_path.is_absolute() or '..' in sub_path.parts:
            raise exceptions.ValidationError(attribute='target_path', msg='Invalid volume subPath: %s' % sub_path)
        path = sub_path / relative
        return '/' if path == PurePosixPath('.') else str(path)

    def _workload_target(self, k8s_client, data):
        """Resolve the workload first. A literal PVC can coexist with a template of the same name."""
        namespace = data['namespace']
        requested = data['pvc_name']
        correlation_id = data['correlation_id']
        candidates = []
        for kind, tag, lookup in (
                ('StatefulSet', const.Tag.STATEFULSET_ID_TAG, k8s_client.list_statefulset),
                ('Deployment', const.Tag.DEPLOYMENT_ID_TAG, k8s_client.list_deployment)):
            selector = '%s=%s' % (tag, correlation_id)
            for workload in lookup(namespace, label_selector=selector).items:
                if (workload.metadata.labels or {}).get(tag) != correlation_id:
                    continue
                spec = workload.spec
                if workload.metadata.deletion_timestamp or spec.replicas == 0:
                    continue
                owner = '%s/%s' % (kind, workload.metadata.name)
                pod_spec = spec.template.spec
                for template in getattr(spec, 'volume_claim_templates', None) or []:
                    name = template.metadata.name
                    names = self._replica_names(workload, name)
                    if requested == name or requested in names:
                        candidates.append((owner, pod_spec, name, names, True))
                for volume in pod_spec.volumes or []:
                    claim = volume.persistent_volume_claim
                    if claim and requested in (volume.name, claim.claim_name):
                        candidates.append((owner, pod_spec, volume.name, [claim.claim_name], False))

        if len(candidates) != 1:
            matches = ['%s:%s' % (owner, volume) for owner, _, volume, _, _ in candidates]
            raise exceptions.ValidationError(
                attribute='pvc_name',
                msg='Expected one active workload volume for %s/%s, PVC %s, found %s' % (
                    namespace, correlation_id, requested, matches))
        owner, pod_spec, volume, names, per_replica = candidates[0]
        path = self._volume_path(pod_spec, volume, data.get('target_path'))
        pvcs = self._claims(k8s_client, namespace, names)
        LOG.info('[PackageDeploy] workload=%s volume=%s claims=%s PVC directory=%s', owner, volume, names, path)
        return pvcs, per_replica, path

    def _target_nodes(self, k8s_client, namespace, pvcs):
        single_node_claims = {}
        for pvc in pvcs:
            name = pvc.metadata.name
            if pvc.metadata.deletion_timestamp:
                raise exceptions.ValidationError(attribute='pvc_name', msg='PVC %s is terminating' % name)
            if getattr(pvc.spec, 'volume_mode', None) == 'Block':
                raise exceptions.ValidationError(attribute='pvc_name', msg='PVC %s has no filesystem' % name)
            modes = set(pvc.spec.access_modes or [])
            if 'ReadWriteMany' in modes:
                continue
            if not modes.intersection({'ReadWriteOnce', 'ReadWriteOncePod'}):
                raise exceptions.ValidationError(attribute='pvc_name', msg='PVC %s is not writable' % name)
            single_node_claims[name] = modes

        nodes = {}
        if single_node_claims:
            for pod in k8s_client.list_pod(namespace).items:
                if pod.status.phase in ('Succeeded', 'Failed'):
                    continue
                for volume in pod.spec.volumes or []:
                    claim = volume.persistent_volume_claim
                    if not claim or claim.claim_name not in single_node_claims:
                        continue
                    name = claim.claim_name
                    if 'ReadWriteOncePod' in single_node_claims[name]:
                        raise exceptions.ValidationError(
                            attribute='pvc_name',
                            msg='ReadWriteOncePod PVC %s is in use by Pod %s' % (name, pod.metadata.name))
                    node = pod.spec.node_name
                    if not node:
                        continue
                    if name in nodes and nodes[name] != node:
                        raise exceptions.ValidationError(
                            attribute='pvc_name', msg='ReadWriteOnce PVC %s has Pods on different nodes' % name)
                    nodes[name] = node
        return nodes

    def to_resource(self, data, k8s_client, cluster_info):
        LOG.info('[PackageDeploy][to_resource] ---- building Job manifest ----')
        LOG.info('[PackageDeploy][to_resource] input: correlation_id=%s, namespace=%s, '
                 'pvc_name=%s, target_path=%s',
                 data.get('correlation_id'), data.get('namespace'),
                 data.get('pvc_name'), data.get('target_path'))

        job_name = self._build_job_name(data['correlation_id'])
        LOG.info('[PackageDeploy][to_resource] generated job_name=%s (from correlation_id=%s)',
                 job_name, data['correlation_id'])

        namespace = data['namespace']
        pvc_name = data['pvc_name']
        package_url = data['package_url']
        target_path = data.get('target_path') or ''

        busybox_image = 'busybox:latest'

        # 从集群配置中读取私有仓库地址，拼接完整镜像地址
        private_registry = cluster_info.get('private_registry', '') or ''
        if private_registry:
            deploy_image = '%s/%s' % (private_registry.rstrip('/'), busybox_image)
            LOG.info('[PackageDeploy][to_resource] private_registry=%s -> deploy_image=%s',
                     private_registry, deploy_image)
        else:
            deploy_image = busybox_image
            LOG.info('[PackageDeploy][to_resource] no private_registry, using image=%s', deploy_image)

        # 从集群配置中读取镜像拉取认证信息，创建 imagePullSecrets
        image_pull_username = cluster_info.get('image_pull_username', '') or ''
        image_pull_password = k8s_utils.get_image_pull_password(cluster_info)
        LOG.info('[PackageDeploy][to_resource] image_pull_username=%s, has_password=%s',
                 image_pull_username, bool(image_pull_password))

        image_pull_secrets = []
        if private_registry and image_pull_username and image_pull_password:
            LOG.info('[PackageDeploy][to_resource] creating imagePullSecrets for registry=%s, username=%s',
                     private_registry, image_pull_username)
            image_pull_secrets = api_utils.convert_registry_secret(
                k8s_client,
                [deploy_image],
                namespace,
                image_pull_username,
                image_pull_password
            )
            LOG.info('[PackageDeploy][to_resource] imagePullSecrets created: %s', image_pull_secrets)
        else:
            LOG.info('[PackageDeploy][to_resource] skip imagePullSecrets: '
                     'private_registry=%s, has_username=%s, has_password=%s',
                     bool(private_registry), bool(image_pull_username), bool(image_pull_password))

        # target_path is relative to the claim's root.
        target_path = target_path.strip('/')
        if '..' in target_path.split('/'):
            raise exceptions.ValidationError(attribute='target_path', msg='path must stay inside the PVC')

        # The Job mounts the whole claim at /mnt/pvc.
        PVC_MOUNT_PATH = '/mnt/pvc'
        extract_dir = ('%s/%s' % (PVC_MOUNT_PATH, target_path)).rstrip('/')
        LOG.info('[PackageDeploy][to_resource] PVC %s -> mountPath=%s, extract_dir=%s',
                 pvc_name, PVC_MOUNT_PATH, extract_dir)

        # S3 presigned URLs already carry their own authorization.
        query = parse_qs(urlsplit(package_url).query)
        subsystem_token = ''
        if not {'X-Amz-Algorithm', 'X-Amz-Signature'}.issubset(query):
            from wecubek8s.common import wecube as wecube_mod
            wecube_client = wecube_mod.WeCubeClient(CONF.wecube.base_url, None)
            subsystem_token = wecube_client.login_subsystem(set_self=False) or ''

        # Stage the download on the same filesystem as the final file.
        inline_script = (
            'set -e; '
            'mkdir -p "$EXTRACT_DIR"; '
            'case "$(cd "$EXTRACT_DIR" && pwd -P)/" in /mnt/pvc/*) ;; *) exit 1 ;; esac; '
            'FILENAME=$(basename "${PACKAGE_URL%%\\?*}"); '
            'case "$FILENAME" in ""|.|..|/) exit 1 ;; esac; '
            'STAGE_DIR=$(mktemp -d "$EXTRACT_DIR/.package-download.XXXXXX"); '
            'trap \'rm -rf -- "$STAGE_DIR"\' EXIT; '
            'set -- -O "$STAGE_DIR/$FILENAME" "$PACKAGE_URL"; '
            'if [ -n "$PACKAGE_TOKEN" ]; then set -- --header="Authorization: Bearer $PACKAGE_TOKEN" "$@"; fi; '
            'wget "$@"; '
            'test -s "$STAGE_DIR/$FILENAME"; '
            'LOCK_DIR="$EXTRACT_DIR/.package-deploy"; '
            'test ! -L "$LOCK_DIR"; mkdir -p "$LOCK_DIR"; '
            'test ! -L "$LOCK_DIR/lock"; exec 9>>"$LOCK_DIR/lock"; flock -x 9; '
            'DEST="$EXTRACT_DIR/$FILENAME"; '
            'if [ -e "$DEST" ]; then test -f "$DEST"; fi; '
            'test ! -L "$DEST"; '
            'BAK_DATE=$(date +%Y%m%d); '
            'BAK_DIR="$EXTRACT_DIR/bak_${BAK_DATE}"; '
            'test ! -L "$BAK_DIR"; '
            'mkdir -p "$BAK_DIR"; '
            'find "$EXTRACT_DIR" -maxdepth 1 -type f '
            '-exec sh -c \'mv -- "$@" "$0"\' "$BAK_DIR/" {} +; '
            'mv -- "$STAGE_DIR/$FILENAME" "$DEST"; '
            'echo "Download OK: $DEST"'
        )
        LOG.info('[PackageDeploy][to_resource] inline_script prepared, extract_dir=%s', extract_dir)

        pod_spec = {
            'restartPolicy': 'Never',
            'containers': [
                {
                    'name': 'deploy-package',
                    'image': deploy_image,
                    'imagePullPolicy': 'Always',
                    'command': ['/bin/sh', '-c'],
                    'args': [inline_script],
                    'env': [
                        {'name': 'PACKAGE_URL',   'value': package_url},
                        {'name': 'PACKAGE_TOKEN', 'value': subsystem_token},
                        {'name': 'EXTRACT_DIR',   'value': extract_dir},
                    ],
                    'volumeMounts': [
                        {
                            'name': 'shared-pvc',
                            'mountPath': PVC_MOUNT_PATH
                        }
                    ]
                }
            ],
            'volumes': [
                {
                    'name': 'shared-pvc',
                    'persistentVolumeClaim': {
                        'claimName': pvc_name
                    }
                }
            ]
        }
        if image_pull_secrets:
            pod_spec['imagePullSecrets'] = image_pull_secrets

        manifest = {
            'apiVersion': 'batch/v1',
            'kind': 'Job',
            'metadata': {
                'name': job_name,
                'namespace': namespace,
                'labels': {
                    const.Tag.PVC_ID_TAG: data['correlation_id'],
                    'app': job_name,
                }
            },
            'spec': {
                # Job 完成后保留 3600 秒自动清理
                'ttlSecondsAfterFinished': 3600,
                'activeDeadlineSeconds': self.JOB_WAIT_TIMEOUT,
                'backoffLimit': 0,
                'template': {
                    'metadata': {
                        'labels': {
                            'app': job_name,
                        }
                    },
                    'spec': pod_spec
                }
            }
        }
        LOG.info('[PackageDeploy][to_resource] manifest built: job_name=%s, namespace=%s, '
                 'image=%s, pvc=%s, mountPath=%s, extract_dir=%s, imagePullSecrets=%s',
                 job_name, namespace, deploy_image, pvc_name,
                 PVC_MOUNT_PATH, extract_dir, image_pull_secrets)
        LOG.info('[PackageDeploy][to_resource] ---- manifest build complete ----')
        return manifest, job_name

    @staticmethod
    def _job_status(job):
        if job is None:
            return 'Unknown'
        conditions = {condition.type for condition in (getattr(job.status, 'conditions', None) or [])
                      if condition.status == 'True'}
        if 'Complete' in conditions:
            return 'Succeeded'
        if 'Failed' in conditions:
            return 'Failed'
        return 'Running'

    def _start_job(self, k8s_client, manifest):
        metadata = manifest['metadata']
        name, namespace = metadata['name'], metadata['namespace']
        existing = k8s_client.get_job(name, namespace)
        if existing is not None:
            if self._job_status(existing) == 'Running' and not existing.metadata.deletion_timestamp:
                if (existing.metadata.annotations or {}).get('wecube-package-request') == (
                        metadata['annotations']['wecube-package-request']):
                    return existing.metadata.uid
                raise exceptions.PluginError(message='PackageDeploy Job %s is already running a different request' % name)
            if not existing.metadata.deletion_timestamp:
                k8s_client.delete_job(name, namespace, body={
                    'propagationPolicy': 'Foreground', 'preconditions': {'uid': existing.metadata.uid},
                })
            deadline = time.monotonic() + 60
            while k8s_client.get_job(name, namespace) is not None:
                if time.monotonic() >= deadline:
                    raise exceptions.PluginError(message='Timed out waiting for PackageDeploy Job %s to be deleted' % name)
                time.sleep(2)
        return k8s_client.create_job(namespace, manifest).metadata.uid

    def _wait_for_jobs(self, k8s_client, namespace, jobs):
        pending = dict(jobs)
        outcomes = {}
        deadline = time.monotonic() + self.JOB_WAIT_TIMEOUT
        while pending:
            for pvc_name, (job_name, job_uid) in list(pending.items()):
                job = k8s_client.get_job(job_name, namespace)
                status = self._job_status(job) if job and job.metadata.uid == job_uid else 'Unknown'
                if status != 'Running':
                    outcomes[pvc_name] = status
                    del pending[pvc_name]
            remaining = deadline - time.monotonic()
            if not pending or remaining <= 0:
                break
            time.sleep(min(self.JOB_POLL_INTERVAL, remaining))
        outcomes.update(dict.fromkeys(pending, 'Timeout'))
        return outcomes

    def apply(self, data):
        k8s_client, cluster_info = self._get_k8s_client(data)
        namespace = data['namespace']
        requested = data['pvc_name']
        if data['correlation_id'].startswith(const.CmdbCI.WORKLOAD + '_'):
            pvcs, per_replica, path = self._workload_target(k8s_client, data)
            data = dict(data, pvc_name=pvcs[0].metadata.name, target_path=path)
        else:
            k8s_client.ensure_namespace(namespace)
            pvcs, per_replica = self._target_pvcs(k8s_client, namespace, requested)
        nodes = self._target_nodes(k8s_client, namespace, pvcs)
        base_manifest, _ = self.to_resource(data, k8s_client, cluster_info)

        jobs = {}
        failures = []
        for pvc in pvcs:
            pvc_name = pvc.metadata.name
            job_name = self._build_job_name(data['correlation_id'], pvc_name if per_replica else None)
            manifest = deepcopy(base_manifest)
            metadata = manifest['metadata']
            metadata['name'] = metadata['labels']['app'] = job_name
            identity = '%s\n%s\n%s' % (pvc.metadata.uid, data['package_url'], data.get('target_path') or '/')
            metadata['annotations'] = {
                'wecube-package-request': hashlib.sha256(identity.encode('utf-8')).hexdigest(),
            }
            pod_template = manifest['spec']['template']
            pod_template['metadata']['labels']['app'] = job_name
            pod_spec = pod_template['spec']
            pod_spec['volumes'][0]['persistentVolumeClaim']['claimName'] = pvc_name
            if pvc_name in nodes:
                pod_spec['affinity'] = {'nodeAffinity': {'requiredDuringSchedulingIgnoredDuringExecution': {
                    'nodeSelectorTerms': [{'matchFields': [
                        {'key': 'metadata.name', 'operator': 'In', 'values': [nodes[pvc_name]]},
                    ]}],
                }}}
            try:
                job_uid = self._start_job(k8s_client, manifest)
            except exceptions.PluginError as exc:
                failures.append('%s (%s): %s' % (pvc_name, job_name, exc))
            else:
                jobs[pvc_name] = (job_name, job_uid)

        outcomes = self._wait_for_jobs(k8s_client, namespace, jobs)
        for pvc_name, status in outcomes.items():
            if status != 'Succeeded':
                job_name, _ = jobs[pvc_name]
                logs = self._get_job_pod_logs(k8s_client, namespace, job_name)
                failures.append('%s (%s): %s. Pod logs: %s' % (pvc_name, job_name, status, logs))
        if failures:
            succeeded = ', '.join(name for name, status in outcomes.items() if status == 'Succeeded')
            raise exceptions.K8sCallError(
                cluster=cluster_info['api_server'],
                msg='PackageDeploy in %s. Succeeded PVCs: %s. Failures: %s' % (
                    namespace, succeeded or '(none)', '; '.join(failures)))

        # Preserve the selected replica for full-name callers. A template uses its first ordinal.
        primary = requested if requested in jobs else pvcs[0].metadata.name
        return {
            'job_name': jobs[primary][0],
            'job_names': ','.join(name for name, _ in jobs.values()),
            'pvc_names': ','.join(jobs),
            'namespace': namespace,
            'status': 'Succeeded',
            'correlation_id': data['correlation_id'],
        }

    def _get_job_pod_logs(self, k8s_client, namespace, job_name, tail_lines=100):
        """收集 Job 关联 Pod 的日志，用于错误诊断"""
        LOG.info('[PackageDeploy][_get_job_pod_logs] collecting logs for job=%s/%s', namespace, job_name)
        try:
            pods = k8s_client.list_pod(namespace, label_selector='app=%s' % job_name)
            if not pods or not pods.items:
                LOG.warning('[PackageDeploy][_get_job_pod_logs] no pods found for job=%s/%s', namespace, job_name)
                return '(no pods found for job %s)' % job_name
            LOG.info('[PackageDeploy][_get_job_pod_logs] found %d pod(s) for job=%s/%s',
                     len(pods.items), namespace, job_name)
            logs = []
            for pod in pods.items:
                pod_name = pod.metadata.name
                pod_phase = pod.status.phase if pod.status else 'Unknown'
                pod_conditions = [(c.type, c.status, c.reason) for c in (pod.status.conditions or [])] \
                    if pod.status else []
                container_statuses = []
                if pod.status and pod.status.container_statuses:
                    for cs in pod.status.container_statuses:
                        state_info = {}
                        if cs.state:
                            if cs.state.waiting:
                                state_info = {'waiting': {'reason': cs.state.waiting.reason,
                                                          'message': cs.state.waiting.message}}
                            elif cs.state.terminated:
                                state_info = {'terminated': {'exit_code': cs.state.terminated.exit_code,
                                                             'reason': cs.state.terminated.reason,
                                                             'message': cs.state.terminated.message}}
                            elif cs.state.running:
                                state_info = {'running': {'started_at': str(cs.state.running.started_at)}}
                        container_statuses.append({'name': cs.name, 'ready': cs.ready, 'state': state_info})
                LOG.info('[PackageDeploy][_get_job_pod_logs] Pod %s: phase=%s, conditions=%s, containers=%s',
                         pod_name, pod_phase, pod_conditions, container_statuses)
                try:
                    log_text = k8s_client.get_pod_log(pod_name, namespace, tail_lines=tail_lines)
                    LOG.info('[PackageDeploy][_get_job_pod_logs] Pod %s log (%d lines):\n%s',
                             pod_name, len((log_text or '').splitlines()), log_text or '(empty)')
                    logs.append('[Pod %s | phase=%s]\n%s' % (pod_name, pod_phase, log_text or '(empty log)'))
                except Exception as e:
                    LOG.error('[PackageDeploy][_get_job_pod_logs] failed to get log for Pod %s: %s',
                              pod_name, str(e), exc_info=True)
                    logs.append('[Pod %s] failed to get log: %s' % (pod_name, str(e)))
            return '\n'.join(logs)
        except Exception as e:
            LOG.error('[PackageDeploy][_get_job_pod_logs] unexpected error listing pods for job=%s/%s: %s',
                      namespace, job_name, str(e), exc_info=True)
            return '(failed to list pods: %s)' % str(e)


class PvcBatchDestroy:
    """
    PVC 批量销毁：根据 statefulset_name 和 pvc_key_names 批量删除相关 PVC。

    自动识别两种类型：
      1. 共享 PVC（直接以 key_name 为完整 PVC 名存在）：直接按名称删除。
      2. volumeClaimTemplates PVC（命名规则 <key_name>-<statefulset_name>-<ordinal>）：
         通过前缀 "<key_name>-<statefulset_name>-" 在命名空间内列举并批量删除。

    每个 key_name 的判断逻辑：
      Step A：尝试按 key_name 直接获取 PVC → 存在则认定为共享 PVC，删除之。
      Step B：列举 namespace 下所有名称匹配前缀 "<key_name>-<statefulset_name>-" 的 PVC，
              逐一删除（对应 StatefulSet 副本产生的 PVC）。
      两步都执行，互不干扰，保证共享 PVC 和 volumeClaimTemplate PVC 都能被清理。
    """

    def _get_k8s_client(self, data):
        cluster_name = data['cluster']
        LOG.info('[PvcBatchDestroy] Looking up cluster info for cluster=%s', cluster_name)
        cluster_info = db_resource.Cluster().list({'name': cluster_name})
        if not cluster_info:
            raise exceptions.ValidationError(
                attribute='cluster',
                message=_('name of cluster(%(name)s) not found') % {'name': cluster_name}
            )
        cluster_info = cluster_info[0]
        api_server = cluster_info['api_server']
        if not api_server.startswith('https://') and not api_server.startswith('http://'):
            api_server = 'https://' + api_server
        LOG.info('[PvcBatchDestroy] Cluster found: name=%s, api_server=%s', cluster_name, api_server)
        k8s_auth = k8s.AuthToken(api_server, cluster_info['token'])
        return k8s.Client(k8s_auth)

    def remove(self, data):
        LOG.info('[PvcBatchDestroy] ===== remove start =====')
        namespace = data['namespace']
        statefulset_name = data['statefulset_name']
        pvc_key_names = data['pvc_key_names']
        correlation_id = data['correlation_id']

        LOG.info('[PvcBatchDestroy] request: cluster=%s, namespace=%s, statefulset_name=%s, '
                 'pvc_key_names=%s, correlation_id=%s',
                 data.get('cluster'), namespace, statefulset_name, pvc_key_names, correlation_id)

        k8s_client = self._get_k8s_client(data)

        # 预先获取 namespace 下所有 PVC，避免对每个 key_name 都全量 list
        LOG.info('[PvcBatchDestroy] Listing all PVCs in namespace=%s', namespace)
        all_pvcs_resp = k8s_client.list_pvc(namespace)
        all_pvcs = all_pvcs_resp.items if all_pvcs_resp else []
        all_pvc_names = {pvc.metadata.name for pvc in all_pvcs}
        LOG.info('[PvcBatchDestroy] Found %d PVCs in namespace=%s: %s',
                 len(all_pvc_names), namespace, sorted(all_pvc_names))

        deleted = []
        skipped = []
        failed = []

        for key_name in pvc_key_names:
            if not key_name or not key_name.strip():
                LOG.warning('[PvcBatchDestroy] Empty key_name, skipping')
                continue
            key_name = key_name.strip()
            LOG.info('[PvcBatchDestroy] ---- processing key_name=%s ----', key_name)

            # Step A：尝试共享 PVC（直接以 key_name 为完整名称）
            if key_name in all_pvc_names:
                LOG.info('[PvcBatchDestroy] [key=%s] Step A: found shared PVC "%s", deleting',
                         key_name, key_name)
                try:
                    k8s_client.delete_pvc(key_name, namespace)
                    LOG.info('[PvcBatchDestroy] [key=%s] Step A: shared PVC "%s" deleted successfully',
                             key_name, key_name)
                    deleted.append({'key_name': key_name, 'pvc_name': key_name, 'type': 'shared'})
                except Exception as e:
                    LOG.error('[PvcBatchDestroy] [key=%s] Step A: failed to delete shared PVC "%s": %s',
                              key_name, key_name, str(e), exc_info=True)
                    failed.append({'key_name': key_name, 'pvc_name': key_name, 'type': 'shared', 'error': str(e)})
            else:
                LOG.info('[PvcBatchDestroy] [key=%s] Step A: no shared PVC named "%s" found, skipping',
                         key_name, key_name)
                skipped.append({'key_name': key_name, 'pvc_name': key_name, 'type': 'shared', 'reason': 'not found'})

            # Step B：查找 volumeClaimTemplate PVC（前缀 "<key_name>-<statefulset_name>-"）
            vct_prefix = '%s-%s-' % (key_name, statefulset_name)
            vct_pvcs = [name for name in all_pvc_names if name.startswith(vct_prefix)]
            LOG.info('[PvcBatchDestroy] [key=%s] Step B: searching prefix="%s", matched=%s',
                     key_name, vct_prefix, vct_pvcs)

            if vct_pvcs:
                for pvc_name in sorted(vct_pvcs):
                    LOG.info('[PvcBatchDestroy] [key=%s] Step B: deleting volumeClaimTemplate PVC "%s"',
                             key_name, pvc_name)
                    try:
                        k8s_client.delete_pvc(pvc_name, namespace)
                        LOG.info('[PvcBatchDestroy] [key=%s] Step B: PVC "%s" deleted successfully',
                                 key_name, pvc_name)
                        deleted.append({'key_name': key_name, 'pvc_name': pvc_name, 'type': 'volumeClaimTemplate'})
                    except Exception as e:
                        LOG.error('[PvcBatchDestroy] [key=%s] Step B: failed to delete PVC "%s": %s',
                                  key_name, pvc_name, str(e), exc_info=True)
                        failed.append({'key_name': key_name, 'pvc_name': pvc_name,
                                       'type': 'volumeClaimTemplate', 'error': str(e)})
            else:
                LOG.info('[PvcBatchDestroy] [key=%s] Step B: no volumeClaimTemplate PVCs found with prefix "%s"',
                         key_name, vct_prefix)
                skipped.append({'key_name': key_name, 'pvc_name': vct_prefix + '*',
                                 'type': 'volumeClaimTemplate', 'reason': 'not found'})

        if failed:
            LOG.error('[PvcBatchDestroy] ===== remove end with errors ===== '
                      'deleted=%d, skipped=%d, failed=%d',
                      len(deleted), len(skipped), len(failed))
            raise exceptions.K8sCallError(
                cluster=data.get('cluster', ''),
                msg='PvcBatchDestroy partially failed. deleted=%s, failed=%s' % (
                    [d['pvc_name'] for d in deleted],
                    [(f['pvc_name'], f['error']) for f in failed]
                )
            )

        result = {
            'correlation_id': correlation_id,
            'namespace': namespace,
            'statefulset_name': statefulset_name,
            'deleted_count': len(deleted),
            'deleted_pvcs': ','.join(d['pvc_name'] for d in deleted),
            'skipped_count': len(skipped),
        }
        LOG.info('[PvcBatchDestroy] ===== remove end ===== result=%s', result)
        return result
