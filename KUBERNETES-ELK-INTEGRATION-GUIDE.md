# WeCube Kubernetes 应用日志接入 ELK

适用于 WeCube 通过 Kubernetes 插件部署的 Deployment 和 StatefulSet。以下以 Sandbox UAT 的 AMDP 为例。

```mermaid
flowchart LR
    A[WeCube 应用部署] -->|调用 apply| B[Kubernetes 插件]
    B -->|注入 sidecar 和共享日志卷| C[应用 Pod]
    D[应用启动脚本] -->|追加日志文件| E[共享日志目录]
    C --> D
    C --> F[log-exporter]
    G[MinIO 或 S3] -->|下载 CA 并校验| F
    E -->|读取 *.log| F
    F -->|Fluent Bit 经 HTTPS 写入| H[Elasticsearch]
```

## 1. 在 WeCube 升级 Kubernetes 插件

1. 准备包含 ELK 参数（含 `KUBERNETES_ELK_CA_SHA256`）、HTTP MinIO CA 下载配置及 `log_path` 默认启用 sidecar 的 `kubernetes` 插件包。如需自行构建，在仓库根目录执行 `make package PLUGIN_VERSION='发布版本' arch=amd64`，取 `package/wecube-plugins-kubernetes-<发布版本>-amd64.zip`。将 `发布版本` 替换为这次的版本号，架构按插件运行节点选择。
2. 在 WeCube 的「协同 → 插件注册」上传新版本插件包。在「插件配置 → 确认」确认注册。在插件配置的「系统参数」页核对第 3 节中的参数已注册。
3. 准备好 sidecar 镜像并填写参数后，在「运行管理」运行新版本插件。若实例已运行后才修改参数，通过 WeCube 的「重启」让它重新读取系统参数。
4. 在「服务注册」核对 Deployment 或 StatefulSet `apply` 的服务及入参映射。应用部署编排应引用新版本对应的服务，并传入应用的 `log_path`。

[WeCube 插件注册说明](https://github.com/WeBankPartners/wecube-platform/blob/master/wecube-wiki/docs/manual/插件注册说明.md) · [Kubernetes 插件注册模板](build/register.xml.tpl)

## 2. 准备新版 Monitor sidecar 镜像

在第 3 节用 `KUBERNETES_LOG_SIDECAR_IMAGE` 选择由当前代码构建的镜像。应用下一次 `apply` 生成的 Pod 模板会引用这个镜像，目标集群需能拉取它。

sidecar 基于 `v1.1.0` 构建，启动时先下载并校验 CA PEM，再为 Fluent Bit 配置 CA、HTTPS 主机名校验和 Elasticsearch 账号。新版 sidecar 优先读取系统参数注入的校验值，留空时使用构建镜像时可选的 `ELK_CA_TRUSTED_SHA256`。Sandbox UAT 已使用 `v1.2.1` 验证 ELK 上报，该版本优先使用镜像内置的校验值。要按环境切换校验值，使用当前代码构建并发布新 tag。

```sh
image=registry.example.com/wecube/monitor-exporter-sidecar:your-tag
docker build -t "$image" monitor-sidecar || exit 1
docker push "$image"
```

[sidecar Dockerfile](monitor-sidecar/Dockerfile) · [sidecar 启动脚本](monitor-sidecar/entrypoint.sh)

## 3. 配置 WeCube 系统参数

在「系统 → 系统参数」填写目标环境对应的值。Sandbox UAT 实例配置如下。

| 系统参数 | Sandbox UAT 填法 |
| --- | --- |
| `KUBERNETES_LOG_SIDECAR_IMAGE` | 目标集群可拉取的新版 sidecar 镜像。 |
| `KUBERNETES_ELK_ADDRESS` | `https://es-c1on60wa-internal.private.tencentelasticsearch.com:9200`。地址中的主机名需与 Elasticsearch 证书匹配。 |
| `KUBERNETES_ELK_CA_S3_URI` | `http://10.200.0.11:9000/wecube-agent/elk/sandbox-uat/es-c1on60wa-ca.pem` |
| `KUBERNETES_ELK_CA_SHA256` | 填可信 CA PEM 的 SHA-256。Sandbox UAT 已验证的值为 `b033f362253c780d3ffefca2ec51b699016c6016ad208ce8d6745e60ac0af5d6`。 |
| `KUBERNETES_ELK_USERNAME` | Elasticsearch 写入账号，需有目标索引的写入权限。 |
| `KUBERNETES_ELK_PASSWORD` | 对应的 Elasticsearch 写入密码，与账号一起填写。 |
| `KUBERNETES_LOG_SIDECAR_IMAGE_PULL_SECRET` | 可选。需要额外拉取凭据时，填写目标命名空间内的镜像拉取 Secret 名称。 |

HTTP MinIO 和 `s3://` 对象的下载复用 `package-downloader` 使用的 `S3_ACCESS_KEY` 和 `S3_SECRET_KEY`。这组凭据需能读取 CA 对象，应用 Pod 需能访问对象存储和 Elasticsearch。其他环境可从可信渠道取得自己的 CA PEM，执行 `sha256sum /path/to/trusted-elk-ca.pem`，把第一列填入 SHA-256 参数。CA 轮换后更新对象与校验值，让插件重新加载参数并重新 `apply` 应用。

插件将 Elasticsearch 账号密码和 S3 下载凭据作为 sidecar 环境变量注入 Pod 模板。分享排障信息时只保留变量名、镜像、挂载和错误摘要。[参数注入实现](api/wecubek8s/wecubek8s/apps/plugin/log_sidecar.py)

## 4. 重新部署应用

1. 在应用部署配置填写 `log_path`，值为应用容器内的绝对日志目录。AMDP 填 `/data/app/amdp-core/logs`。非空路径默认启用 `log-exporter`，编排中的显式 `enable_log_sidecar=false` 会关闭它。
2. 确认应用实际往这个目录写 `*.log`。对只写 stdout/stderr 的 AMDP，可保留原配置复制步骤，将「镜像启动脚本」末尾的 `cd` 和 `sh deploy.sh` 替换为下面这段。
3. 重新运行应用部署编排。插件通过 `apply` 更新 Pod 模板，应用容器可写共享日志目录，sidecar 在相同路径只读挂载并读取文件。

```sh
log_dir="$app_path/logs"
log_file="$log_dir/amdp-console.log"
(umask 022; mkdir -p "$log_dir" && touch "$log_file") || exit 1
cd "$app_path/bin" || exit 1
export PYTHONUNBUFFERED=1
exec bash -c 'exec sh ./deploy.sh > >(tee -a -- "$1") 2>&1' amdp-start "$log_file"
```

这段脚本适用于包含 `bash` 和 `tee` 的 AMDP 镜像。应用的 stdout/stderr 继续写到 `kubectl logs`，并追加到 `$app_path/logs/amdp-console.log`，以便 Fluent Bit 采集。

## 5. 验证日志入库

1. 从 Pod 查到应用容器和 `log-exporter` 均就绪，镜像为配置的新版本。
2. 确认日志文件有内容并在持续增长，且 `log-exporter` 可读。查看 sidecar 日志中的 `ELK CA downloaded and verified`、`starting Fluent Bit` 和文件监听记录。
3. 在 Kibana Discover 打开 `fluent-bit` 索引的数据视图，选择新 Pod 启动后的时间范围。取应用刚写入文件的一条日志，在 `log` 字段中查询并核对 `@timestamp`。以查到本次部署后的日志为验收依据。

```sh
namespace=sandbox-uat-apps
pod=uat-amdp-core-app-01-0
file=/data/app/amdp-core/logs/amdp-console.log

kubectl -n "$namespace" get pod "$pod" -o wide
kubectl -n "$namespace" get pod "$pod" -o jsonpath='{.spec.containers[*].image}{"\n"}'
kubectl -n "$namespace" exec "$pod" -c amdp-core -- wc -l "$file"
kubectl -n "$namespace" exec "$pod" -c log-exporter -- test -r "$file"
kubectl -n "$namespace" logs "$pod" -c log-exporter --tail=80
```

Sandbox UAT 的 AMDP 在 2026-12-29 重新部署后，通过 `v1.2.1` 下载并校验了 MinIO 中的 CA。对新 Pod 的文件日志抽样，ELK 的 `fluent-bit` 索引中匹配到 33 条，抽样最新入库时间为北京时间 `00:30:38`。

| 现象 | 排查位置 |
| --- | --- |
| Pod 中缺少 `log-exporter` | 核对编排调用的插件版本、传入的 `log_path` 和显式开关。 |
| 日志目录为空 | 检查应用启动脚本或日志配置是否向共享目录写入 `*.log`。 |
| `S3 CA download failed` | 检查对象地址、Pod 到 MinIO 的连通性和 S3 凭据的读取权限。 |
| `CA SHA-256 mismatch` | 核对 CA 对象内容与当前生效的 SHA-256，确认已使用支持系统参数优先的镜像。 |
| `certificate verify failed` | 核对 ELK 地址的主机名和证书。在 Sandbox UAT 使用表中的 HTTPS 域名。 |
| ELK 返回 HTTP 401 或 403 | 检查写入账号密码和目标索引权限。 |

[日志 sidecar 接口与挂载约定](KUBERNETES-LOG-SIDECAR-REQUIREMENTS.md)
