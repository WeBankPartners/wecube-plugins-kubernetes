<?xml version="1.0" encoding="UTF-8"?>
<package name="kubernetes" version="{{PLUGIN_VERSION}}">
    <!-- 1.依赖分析 - 描述运行本插件包需要的其他插件包 -->
    <packageDependencies>
        <packageDependency name="platform" version="v3.0.0" />
    </packageDependencies>

    <!-- 2.菜单注入 - 描述运行本插件包需要注入的菜单 -->
    <menus>
    </menus>

    <!-- 3.数据模型 - 描述本插件包的数据模型,并且描述和Framework数据模型的关系 -->
    <dataModel>
        <entity name="cluster" displayName="集群" description="K8s集群">
            <attribute name="id" datatype="str" description="唯一ID"/>
            <attribute name="name" datatype="str" description="名称"/>
            <attribute name="displayName" datatype="str" description="显示名称"/>
            <attribute name="correlation_id" datatype="ref" description="关联资源ID"
                       refPackage="wecmdb" refVersion="" refEntity="resource_set" ref="id"/>
            <attribute name="api_server" datatype="str" description="API URL"/>
            <attribute name="api_host" datatype="str" description="API地址"/>
            <attribute name="api_port" datatype="str" description="API端口"/>
            <attribute name="token" datatype="str" description="API Token"/>
        </entity>
        <entity name="node" displayName="计算节点" description="K8s集群的Node">
            <attribute name="id" datatype="str" description="唯一ID"/>
            <attribute name="name" datatype="str" description="名称"/>
            <attribute name="displayName" datatype="str" description="显示名称"/>
            <attribute name="ip_address" datatype="str" description="IP地址"/>
            <attribute name="cluster_id" datatype="ref" description="所属集群"
                       refPackage="" refVersion="" refEntity="cluster" ref="id"/>
            <attribute name="correlation_id" datatype="ref" description="关联资源ID"
                       refPackage="wecmdb" refVersion="" refEntity="host_resource" ref="id"/>
        </entity>
        <entity name="deployment" displayName="Deployment" description="Deployment控制器">
            <attribute name="id" datatype="str" description="唯一ID"/>
            <attribute name="name" datatype="str" description="名称"/>
            <attribute name="displayName" datatype="str" description="显示名称"/>
            <attribute name="namespace" datatype="str" description="命名空间"/>
            <attribute name="cluster_id" datatype="ref" description="所属集群"
                       refPackage="" refVersion="" refEntity="cluster" ref="id"/>
            <attribute name="correlation_id" datatype="ref" description="关联资源ID"
                       refPackage="wecmdb" refVersion="" refEntity="unit" ref="id"/>
        </entity>
        <entity name="service" displayName="Service" description="Service服务">
            <attribute name="id" datatype="str" description="唯一ID"/>
            <attribute name="name" datatype="str" description="名称"/>
            <attribute name="displayName" datatype="str" description="显示名称"/>
            <attribute name="namespace" datatype="str" description="命名空间"/>
            <attribute name="ip_address" datatype="str" description="IP地址"/>
            <attribute name="cluster_id" datatype="ref" description="所属集群"
                       refPackage="" refVersion="" refEntity="cluster" ref="id"/>
            <attribute name="correlation_id" datatype="ref" description="关联资源ID"
                       refPackage="wecmdb" refVersion="" refEntity="unit" ref="id"/>
        </entity>
        <entity name="pod" displayName="Pod" description="Pod服务">
            <attribute name="id" datatype="str" description="唯一ID"/>
            <attribute name="name" datatype="str" description="名称"/>
            <attribute name="displayName" datatype="str" description="显示名称"/>
            <attribute name="namespace" datatype="str" description="命名空间"/>
            <attribute name="ip_address" datatype="str" description="IP地址"/>
            <attribute name="deployment_id" datatype="ref" description="所属Deployment"
                       refPackage="" refVersion="" refEntity="deployment" ref="id"/>
            <attribute name="node_id" datatype="ref" description="所属计算节点"
                       refPackage="" refVersion="" refEntity="node" ref="id"/>
            <attribute name="cluster_id" datatype="ref" description="所属集群"
                       refPackage="" refVersion="" refEntity="cluster" ref="id"/>
            <attribute name="correlation_id" datatype="ref" description="关联资源ID"
                       refPackage="wecmdb" refVersion="" refEntity="app_instance" ref="id"/>
        </entity>
    </dataModel>

    <!-- 4.系统参数 - 描述运行本插件包需要的系统参数 -->
    <systemParameters>
        <systemParameter name="KUBERNETES_NOTIFY_POD_ADDED" scopeType="plugins" defaultValue="kubernetes-pod-added" />
        <systemParameter name="KUBERNETES_NOTIFY_POD_DELETED" scopeType="plugins" defaultValue="kubernetes-pod-deleted" />
        <systemParameter name="KUBERNETES_LOG_LEVEL" scopeType="plugins" defaultValue="info" />
        <systemParameter name="KUBERNETES_APP_TIMEZONE" scopeType="plugins" defaultValue="Asia/Shanghai" />
        <systemParameter name="KUBERNETES_POD_READY_TIMEOUT" scopeType="plugins" defaultValue="480" />
        <systemParameter name="KUBERNETES_ENABLE_HOST_PATH" scopeType="plugins" defaultValue="true" />
        <systemParameter name="KUBERNETES_LOG_SIDECAR_IMAGE" scopeType="plugins" defaultValue="" />
        <systemParameter name="KUBERNETES_LOG_SIDECAR_IMAGE_PULL_SECRET" scopeType="plugins" defaultValue="" />
        <systemParameter name="KUBERNETES_ELK_ADDRESS" scopeType="plugins" defaultValue="" />
        <systemParameter name="KUBERNETES_ELK_CA_S3_URI" scopeType="plugins" defaultValue="" />
        <systemParameter name="KUBERNETES_ELK_CA_SHA256" scopeType="plugins" defaultValue="" />
        <systemParameter name="KUBERNETES_ELK_USERNAME" scopeType="plugins" defaultValue="" />
        <systemParameter name="KUBERNETES_ELK_PASSWORD" scopeType="plugins" defaultValue="" />
        <systemParameter name="KUBERNETES_CMDB_PVC_CI_NAME" scopeType="plugins" defaultValue="k8s_pvc" />
        <systemParameter name="KUBERNETES_CMDB_POD_CI_NAME" scopeType="plugins" defaultValue="pod" />
        <systemParameter name="KUBERNETES_CMDB_HOST_RESOURCE_CI_NAME" scopeType="plugins" defaultValue="host_resource_instance" />
        <systemParameter name="KUBERNETES_CMDB_APP_INSTANCE_ATTR" scopeType="plugins" defaultValue="app_instance" />
        <systemParameter name="KUBERNETES_CMDB_HOST_RESOURCE_ATTR" scopeType="plugins" defaultValue="host_resource" />
        <systemParameter name="KUBERNETES_CMDB_SERVICE_CI_NAME" scopeType="plugins" defaultValue="k8s_service" />
        <systemParameter name="KUBERNETES_CMDB_NAMESPACE_CI_NAME" scopeType="plugins" defaultValue="k8s_namespace" />
        <systemParameter name="KUBERNETES_CMDB_WORKLOAD_CI_NAME" scopeType="plugins" defaultValue="k8s_workload" />
    </systemParameters>

    <!-- 5.权限设定 -->
    <authorities>
    </authorities>

    <!-- 6.运行资源 - 描述部署运行本插件包需要的基础资源(如主机、虚拟机、容器、数据库等) -->
    <resourceDependencies>
        <docker imageName="{{IMAGENAME}}" containerName="{{CONTAINERNAME}}" portBindings="{{ALLOCATE_PORT}}:9001" volumeBindings="/etc/localtime:/etc/localtime,{{BASE_MOUNT_PATH}}/kubernetes/logs:/var/log/wecubek8s,{{BASE_MOUNT_PATH}}/certs:/certs" envVariables="GATEWAY_URL={{GATEWAY_URL}},JWT_SIGNING_KEY={{JWT_SIGNING_KEY}},SUB_SYSTEM_CODE={{SUB_SYSTEM_CODE}},SUB_SYSTEM_KEY={{SUB_SYSTEM_KEY}},KUBERNETES_DB_USERNAME={{DB_USER}},KUBERNETES_DB_PASSWORD={{DB_PWD}},KUBERNETES_DB_HOSTIP={{DB_HOST}},KUBERNETES_DB_HOSTPORT={{DB_PORT}},KUBERNETES_DB_SCHEMA={{DB_SCHEMA}},ENCRYPT_SEED={{ENCRYPT_SEED}},NOTIFY_POD_ADDED={{KUBERNETES_NOTIFY_POD_ADDED}},NOTIFY_POD_DELETED={{KUBERNETES_NOTIFY_POD_DELETED}},KUBERNETES_LOG_LEVEL={{KUBERNETES_LOG_LEVEL}},APP_TIMEZONE={{KUBERNETES_APP_TIMEZONE}},POD_READY_TIMEOUT={{KUBERNETES_POD_READY_TIMEOUT}},S3_ACCESS_KEY={{S3_ACCESS_KEY}},S3_SECRET_KEY={{S3_SECRET_KEY}},ENABLE_HOST_PATH={{KUBERNETES_ENABLE_HOST_PATH}},KUBERNETES_LOG_SIDECAR_IMAGE={{KUBERNETES_LOG_SIDECAR_IMAGE}},KUBERNETES_LOG_SIDECAR_IMAGE_PULL_SECRET={{KUBERNETES_LOG_SIDECAR_IMAGE_PULL_SECRET}},KUBERNETES_ELK_ADDRESS={{KUBERNETES_ELK_ADDRESS}},KUBERNETES_ELK_CA_S3_URI={{KUBERNETES_ELK_CA_S3_URI}},KUBERNETES_ELK_CA_SHA256={{KUBERNETES_ELK_CA_SHA256}},KUBERNETES_ELK_USERNAME={{KUBERNETES_ELK_USERNAME}},KUBERNETES_ELK_PASSWORD={{KUBERNETES_ELK_PASSWORD}},KUBERNETES_CMDB_PVC_CI_NAME={{KUBERNETES_CMDB_PVC_CI_NAME}},KUBERNETES_CMDB_POD_CI_NAME={{KUBERNETES_CMDB_POD_CI_NAME}},KUBERNETES_CMDB_HOST_RESOURCE_CI_NAME={{KUBERNETES_CMDB_HOST_RESOURCE_CI_NAME}},KUBERNETES_CMDB_APP_INSTANCE_ATTR={{KUBERNETES_CMDB_APP_INSTANCE_ATTR}},KUBERNETES_CMDB_HOST_RESOURCE_ATTR={{KUBERNETES_CMDB_HOST_RESOURCE_ATTR}},KUBERNETES_CMDB_SERVICE_CI_NAME={{KUBERNETES_CMDB_SERVICE_CI_NAME}},KUBERNETES_CMDB_NAMESPACE_CI_NAME={{KUBERNETES_CMDB_NAMESPACE_CI_NAME}},KUBERNETES_CMDB_WORKLOAD_CI_NAME={{KUBERNETES_CMDB_WORKLOAD_CI_NAME}}" />
        <mysql schema="kubernetes" initFileName="init.sql" upgradeFileName="upgrade.sql" />
    </resourceDependencies>

    <!-- 7.插件列表 - 描述插件包中单个插件的输入和输出 -->
    <paramObjects>
        <paramObject name="commonTag">
            <property name="name" dataType="string" mapType="constant" mapExpr="" />
            <property name="value" dataType="string" mapType="constant" mapExpr="" />
        </paramObject>
        <paramObject name="deploymentEnv">
            <property name="name" dataType="string" mapType="constant" mapExpr="" />
            <property name="value" dataType="string" mapType="constant" mapExpr="" />
            <property name="valueFrom" dataType="string" mapType="constant" mapExpr="" />
            <property name="valueRef" dataType="object" multiple="N" refObjectName="commonTag" mapType="constant" mapExpr="" />
        </paramObject>
        <paramObject name="servicePort">
            <property name="name" dataType="string" mapType="constant" mapExpr="" />
            <property name="protocol" dataType="string" mapType="constant" mapExpr="" />
            <property name="port" dataType="string" mapType="constant" mapExpr="" />
            <property name="targetPort" dataType="string" mapType="constant" mapExpr="" />
            <property name="nodePort" dataType="string" mapType="constant" mapExpr="" />
        </paramObject>
    </paramObjects>
    <plugins>
        <plugin name="cluster">
            <interface action="apply" path="/kubernetes/v1/clusters/apply" httpMethod="POST" isAsyncProcessing="N" type="EXECUTION">
                <inputParameters>
                    <parameter datatype="string" mappingType="constant" required="Y" description="cluster name(unique)">name</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="associated ci data id">correlation_id</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="kubernetes api url">api_server</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="kubernetes auth token">token</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="image pull username">image_pull_username</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="image pull password">image_pull_password</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="private registry address">private_registry</parameter>
                </inputParameters>
                <outputParameters>
                    <parameter datatype="string">errorCode</parameter>
                    <parameter datatype="string">errorMessage</parameter>
                    <parameter datatype="string">id</parameter>
                    <parameter datatype="string">name</parameter>
                    <parameter datatype="string">correlation_id</parameter>
                </outputParameters>
            </interface>
            <interface action="destroy" path="/kubernetes/v1/clusters/destroy" httpMethod="POST" isAsyncProcessing="N" type="EXECUTION">
                <inputParameters>
                    <parameter datatype="string" mappingType="constant" required="Y">name</parameter>
                </inputParameters>
                <outputParameters>
                    <parameter datatype="string">errorCode</parameter>
                    <parameter datatype="string">errorMessage</parameter>
                    <parameter datatype="string">id</parameter>
                    <parameter datatype="string">name</parameter>
                    <parameter datatype="string">correlation_id</parameter>
                </outputParameters>
            </interface>
        </plugin>
        <plugin name="deployment">
            <interface action="apply" path="/kubernetes/v1/deployments/apply" httpMethod="POST" isAsyncProcessing="N" type="EXECUTION">
                <inputParameters>
                    <parameter datatype="string" mappingType="constant" required="Y" description="cluster name">cluster</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="associated ci data id">correlation_id</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="deployment name(unique)">name</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="deployment namespace(default)">namespace</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="image name without registry">image_name</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="image ports(comma separated)">image_port</parameter>
                    <parameter datatype="object" mappingType="constant" required="N" multiple="Y" refObjectName="commonTag" description="deployment tags">tags</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="number of replica">replicas</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="cpu limited">cpu</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="memory limited">memory</parameter>
                    <parameter datatype="object" mappingType="constant" required="N" multiple="Y" refObjectName="commonTag" description="pod tags">pod_tags</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="node affinity(anti-host-preferred or anti-host-required)">affinity</parameter>
                    <parameter datatype="object" mappingType="constant" required="N" multiple="Y" refObjectName="deploymentEnv" description="pod envs">envs</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="volumes(comma separated paths or json)">volumes</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="package url(tar.gz)">packageUrl</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="cmdb instance id">instanceId</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="service port">port</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="node deployment directory for the legacy automatic hostPath log mount">deployment_path</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="process name for liveness probe">process_name</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="process keyword for liveness probe">process_keyword</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="deploy script to run before container starts">image_deploy_script</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="absolute log directory inside the container. Setting it enables log monitoring by default">log_path</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="optional override for log monitoring (true/false). With neither parameter set, the existing state is preserved">enable_log_sidecar</parameter>
                    <parameter datatype="object" mappingType="constant" required="N" multiple="Y" description="deployment metadata annotations in JSON format, e.g. [{&quot;key1&quot;:&quot;value1&quot;,&quot;key2&quot;:&quot;value2&quot;}]">annotations</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="wait until pods are ready before return, default true">wait_for_ready</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="pod ready timeout in seconds, default from system parameter">pod_ready_timeout</parameter>
                </inputParameters>
                <outputParameters>
                    <parameter datatype="string">errorCode</parameter>
                    <parameter datatype="string">errorMessage</parameter>
                    <parameter datatype="string">id</parameter>
                    <parameter datatype="string">name</parameter>
                    <parameter datatype="string">correlation_id</parameter>
                    <parameter datatype="string">clusterIP</parameter>
                    <parameter datatype="string">port</parameter>
                    <parameter datatype="string">services</parameter>
                    <parameter datatype="string">pods</parameter>
                    <parameter datatype="string">podName</parameter>
                </outputParameters>
            </interface>
            <interface action="destroy" path="/kubernetes/v1/deployments/destroy" httpMethod="POST" isAsyncProcessing="N" type="EXECUTION">
                <inputParameters>
                    <parameter datatype="string" mappingType="constant" required="Y">cluster</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y">name</parameter>
                    <parameter datatype="string" mappingType="constant" required="N">namespace</parameter>
                </inputParameters>
                <outputParameters>
                    <parameter datatype="string">errorCode</parameter>
                    <parameter datatype="string">errorMessage</parameter>
                    <parameter datatype="string">id</parameter>
                    <parameter datatype="string">name</parameter>
                    <parameter datatype="string">correlation_id</parameter>
                </outputParameters>
            </interface>
        </plugin>
        <plugin name="service">
            <interface action="apply" path="/kubernetes/v1/services/apply" httpMethod="POST" isAsyncProcessing="N" type="EXECUTION">
                <inputParameters>
                    <parameter datatype="string" mappingType="constant" required="Y" description="cluster name">cluster</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="associated ci data id">correlation_id</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="service name(unique)">name</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="service namespace(default)">namespace</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="service type(NodePort/ClusterIP/LoadBalancer)">type</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="cluster ip(if type=ClusterIP)">clusterIP</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="session affinity(RoundRobin/ClientIP)">sessionAffinity</parameter>
                    <parameter datatype="object" mappingType="constant" required="N" multiple="Y" refObjectName="commonTag" description="service tags">tags</parameter>
                    <parameter datatype="object" mappingType="constant" required="Y" multiple="Y" refObjectName="commonTag" description="service selectors">selectors</parameter>
                    <parameter datatype="object" mappingType="constant" required="Y" multiple="Y" refObjectName="servicePort" description="service port mappings">instances</parameter>
                </inputParameters>
                <outputParameters>
                    <parameter datatype="string">errorCode</parameter>
                    <parameter datatype="string">errorMessage</parameter>
                    <parameter datatype="string">id</parameter>
                    <parameter datatype="string">name</parameter>
                    <parameter datatype="string">correlation_id</parameter>
                </outputParameters>
            </interface>
            <interface action="destroy" path="/kubernetes/v1/services/destroy" httpMethod="POST" isAsyncProcessing="N" type="EXECUTION">
                <inputParameters>
                    <parameter datatype="string" mappingType="constant" required="Y">cluster</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y">name</parameter>
                    <parameter datatype="string" mappingType="constant" required="N">namespace</parameter>
                </inputParameters>
                <outputParameters>
                    <parameter datatype="string">errorCode</parameter>
                    <parameter datatype="string">errorMessage</parameter>
                    <parameter datatype="string">id</parameter>
                    <parameter datatype="string">name</parameter>
                    <parameter datatype="string">correlation_id</parameter>
                </outputParameters>
            </interface>
        </plugin>
        <plugin name="statefulset">
            <interface action="apply" path="/kubernetes/v1/statefulsets/apply" httpMethod="POST" isAsyncProcessing="N" type="EXECUTION">
                <inputParameters>
                    <parameter datatype="string" mappingType="constant" required="Y" description="cluster name">cluster</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="associated ci data id">correlation_id</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="statefulset name(unique)">name</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="statefulset namespace(default)">namespace</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="service name for headless service">serviceName</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="image name without registry">image_name</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="image ports(comma separated)">image_port</parameter>
                    <parameter datatype="object" mappingType="constant" required="N" multiple="Y" refObjectName="commonTag" description="statefulset tags">tags</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="number of replica">replicas</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="cpu limited">cpu</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="memory limited">memory</parameter>
                    <parameter datatype="object" mappingType="constant" required="N" multiple="Y" refObjectName="commonTag" description="pod tags">pod_tags</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="node affinity(anti-host-preferred or anti-host-required)">affinity</parameter>
                    <parameter datatype="object" mappingType="constant" required="N" multiple="Y" refObjectName="deploymentEnv" description="pod envs">envs</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="volumes(comma separated paths or json)">volumes</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="package url(tar.gz)">packageUrl</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="cmdb instance id">instanceId</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="node deployment directory for the legacy automatic hostPath log mount">deployment_path</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="process name for liveness probe">process_name</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="process keyword for liveness probe">process_keyword</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="deploy script to run before container starts">image_deploy_script</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="absolute log directory inside the container. Setting it enables log monitoring by default">log_path</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="optional override for log monitoring (true/false). With neither parameter set, the existing state is preserved">enable_log_sidecar</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" multiple="Y" description="block storage guid (mount_path is auto-fetched from CMDB)">block_storage</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" multiple="Y" description="shared pvc guid list (references existing shared PVCs, all pods mount the same PVC)">shared_block_storage</parameter>
                    <parameter datatype="object" mappingType="constant" required="N" multiple="Y" description="statefulset metadata annotations in JSON format, e.g. [{&quot;key1&quot;:&quot;value1&quot;,&quot;key2&quot;:&quot;value2&quot;}]">annotations</parameter>
                </inputParameters>
                <outputParameters>
                    <parameter datatype="string">errorCode</parameter>
                    <parameter datatype="string">errorMessage</parameter>
                    <parameter datatype="string">id</parameter>
                    <parameter datatype="string">name</parameter>
                    <parameter datatype="string">correlation_id</parameter>
                    <parameter datatype="string">clusterIP</parameter>
                    <parameter datatype="string">port</parameter>
                    <parameter datatype="string">services</parameter>
                    <parameter datatype="string">pods</parameter>
                    <parameter datatype="string">podName</parameter>
                </outputParameters>
            </interface>
            <interface action="destroy" path="/kubernetes/v1/statefulsets/destroy" httpMethod="POST" isAsyncProcessing="N" type="EXECUTION">
                <inputParameters>
                    <parameter datatype="string" mappingType="constant" required="Y">cluster</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y">name</parameter>
                    <parameter datatype="string" mappingType="constant" required="N">namespace</parameter>
                </inputParameters>
                <outputParameters>
                    <parameter datatype="string">errorCode</parameter>
                    <parameter datatype="string">errorMessage</parameter>
                    <parameter datatype="string">id</parameter>
                    <parameter datatype="string">name</parameter>
                    <parameter datatype="string">correlation_id</parameter>
                </outputParameters>
            </interface>
        </plugin>
        <plugin name="daemonset">
            <interface action="apply" path="/kubernetes/v1/daemonsets/apply" httpMethod="POST" isAsyncProcessing="N" type="EXECUTION">
                <inputParameters>
                    <parameter datatype="string" mappingType="constant" required="Y" description="cluster name">cluster</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="associated ci data id">correlation_id</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="daemonset name(unique)">name</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="daemonset namespace(default)">namespace</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="image name without registry">image_name</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="image ports(comma separated)">image_port</parameter>
                    <parameter datatype="object" mappingType="constant" required="N" multiple="Y" refObjectName="commonTag" description="daemonset tags">tags</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="cpu limited">cpu</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="memory limited">memory</parameter>
                    <parameter datatype="object" mappingType="constant" required="N" multiple="Y" refObjectName="commonTag" description="pod tags">pod_tags</parameter>
                    <parameter datatype="object" mappingType="constant" required="N" multiple="Y" refObjectName="deploymentEnv" description="pod envs">envs</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="volumes(comma separated paths or json)">volumes</parameter>
                </inputParameters>
                <outputParameters>
                    <parameter datatype="string">errorCode</parameter>
                    <parameter datatype="string">errorMessage</parameter>
                    <parameter datatype="string">correlation_id</parameter>
                    <parameter datatype="string">name</parameter>
                    <parameter datatype="string">namespace</parameter>
                    <parameter datatype="string">desired_number_scheduled</parameter>
                    <parameter datatype="string">current_number_scheduled</parameter>
                    <parameter datatype="string">number_ready</parameter>
                    <parameter datatype="string">number_available</parameter>
                </outputParameters>
            </interface>
            <interface action="destroy" path="/kubernetes/v1/daemonsets/destroy" httpMethod="POST" isAsyncProcessing="N" type="EXECUTION">
                <inputParameters>
                    <parameter datatype="string" mappingType="constant" required="Y">cluster</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y">name</parameter>
                    <parameter datatype="string" mappingType="constant" required="N">namespace</parameter>
                </inputParameters>
                <outputParameters>
                    <parameter datatype="string">errorCode</parameter>
                    <parameter datatype="string">errorMessage</parameter>
                    <parameter datatype="string">name</parameter>
                    <parameter datatype="string">namespace</parameter>
                    <parameter datatype="string">status</parameter>
                </outputParameters>
            </interface>
        </plugin>
        <plugin name="pvc">
            <interface action="apply" path="/kubernetes/v1/pvcs/apply" httpMethod="POST" isAsyncProcessing="N" type="EXECUTION">
                <inputParameters>
                    <parameter datatype="string" mappingType="constant" required="Y" description="cluster name">cluster</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="associated ci data id">correlation_id</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="pvc name(unique within namespace)">name</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="pvc namespace(default)">namespace</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="storage capacity in G(e.g. 10 means 10Gi)">capacity</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="access mode: ReadWriteMany(multi-pod shared) / ReadWriteOnce / ReadOnlyMany">accessMode</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="storage class name(must support the chosen accessMode)">storageClass</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="cmdb instance id, written as pvc label">instanceId</parameter>
                </inputParameters>
                <outputParameters>
                    <parameter datatype="string">errorCode</parameter>
                    <parameter datatype="string">errorMessage</parameter>
                    <parameter datatype="string">id</parameter>
                    <parameter datatype="string">name</parameter>
                    <parameter datatype="string">namespace</parameter>
                    <parameter datatype="string">correlation_id</parameter>
                    <parameter datatype="string">status</parameter>
                </outputParameters>
            </interface>
            <interface action="destroy" path="/kubernetes/v1/pvcs/destroy" httpMethod="POST" isAsyncProcessing="N" type="EXECUTION">
                <inputParameters>
                    <parameter datatype="string" mappingType="constant" required="Y" description="cluster name">cluster</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="pvc name to delete">name</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="pvc namespace(default)">namespace</parameter>
                </inputParameters>
                <outputParameters>
                    <parameter datatype="string">errorCode</parameter>
                    <parameter datatype="string">errorMessage</parameter>
                    <parameter datatype="string">name</parameter>
                    <parameter datatype="string">namespace</parameter>
                    <parameter datatype="string">correlation_id</parameter>
                </outputParameters>
            </interface>
            <interface action="batch_destroy" path="/kubernetes/v1/pvcs/batch_destroy" httpMethod="POST" isAsyncProcessing="N" type="EXECUTION">
                <inputParameters>
                    <parameter datatype="string" mappingType="constant" required="Y" description="cluster name">cluster</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="associated ci data id">correlation_id</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="namespace(default: default)">namespace</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="statefulset name, used to locate volumeClaimTemplate PVCs">statefulset_name</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" multiple="Y" description="list of pvc key_names to delete; supports both shared PVC and volumeClaimTemplate PVC">pvc_key_names</parameter>
                </inputParameters>
                <outputParameters>
                    <parameter datatype="string">errorCode</parameter>
                    <parameter datatype="string">errorMessage</parameter>
                    <parameter datatype="string">correlation_id</parameter>
                    <parameter datatype="string">namespace</parameter>
                    <parameter datatype="string">statefulset_name</parameter>
                    <parameter datatype="string">deleted_count</parameter>
                    <parameter datatype="string">deleted_pvcs</parameter>
                    <parameter datatype="string">skipped_count</parameter>
                </outputParameters>
            </interface>
        </plugin>
        <plugin name="package">
            <interface action="deploy" path="/kubernetes/v1/packages/deploy" httpMethod="POST" isAsyncProcessing="N" type="EXECUTION">
                <inputParameters>
                    <parameter datatype="string" mappingType="constant" required="Y" description="cluster name">cluster</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="workload GUID to resolve mounted volumes, or another CI ID for direct PVC addressing">correlation_id</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="namespace(default: default)">namespace</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="package URL (download only)">package_url</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="workload claim template or shared volume name, or full PVC name. StatefulSet templates target all current replicas">pvc_name</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="absolute container directory for workload requests, or a relative directory (default: / for mount root)">target_path</parameter>
                </inputParameters>
                <outputParameters>
                    <parameter datatype="string">errorCode</parameter>
                    <parameter datatype="string">errorMessage</parameter>
                    <parameter datatype="string">job_name</parameter>
                    <parameter datatype="string" description="comma-separated Job names in the same order as pvc_names">job_names</parameter>
                    <parameter datatype="string" description="comma-separated PVC names that received the package">pvc_names</parameter>
                    <parameter datatype="string">namespace</parameter>
                    <parameter datatype="string">status</parameter>
                    <parameter datatype="string">correlation_id</parameter>
                </outputParameters>
            </interface>
        </plugin>
        <plugin name="node">
            <interface action="label" path="/kubernetes/v1/nodes/label" httpMethod="POST" isAsyncProcessing="N" type="EXECUTION">
                <inputParameters>
                    <parameter datatype="string" mappingType="constant" required="Y" description="cluster name">cluster</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="tag name">tagName</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="tag value">tagValue</parameter>
                </inputParameters>
                <outputParameters>
                    <parameter datatype="string">errorCode</parameter>
                    <parameter datatype="string">errorMessage</parameter>
                    <parameter datatype="string">cluster</parameter>
                    <parameter datatype="string">nodes_updated</parameter>
                </outputParameters>
            </interface>
            <interface action="remove_label" path="/kubernetes/v1/nodes/remove_label" httpMethod="POST" isAsyncProcessing="N" type="EXECUTION">
                <inputParameters>
                    <parameter datatype="string" mappingType="constant" required="Y" description="cluster name">cluster</parameter>
                    <parameter datatype="string" mappingType="constant" required="Y" description="tag name to remove">tagName</parameter>
                    <parameter datatype="string" mappingType="constant" required="N" description="specific node name(optional)">nodeName</parameter>
                </inputParameters>
                <outputParameters>
                    <parameter datatype="string">errorCode</parameter>
                    <parameter datatype="string">errorMessage</parameter>
                    <parameter datatype="string">cluster</parameter>
                    <parameter datatype="string">nodes_updated</parameter>
                </outputParameters>
            </interface>
        </plugin>
    </plugins>
</package>
