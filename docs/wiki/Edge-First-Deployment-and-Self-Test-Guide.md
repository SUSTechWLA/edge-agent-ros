# 边缘端首次部署与异构机器人基础自检指南

[返回 Wiki 首页](Home.md) · [English guide](Edge-First-Deployment-and-Self-Test-Guide-EN.md) · [实车交接与治理](Real-Robot-Field-Bringup-and-Governance.md) · [系统架构](Architecture-and-DSH-Harness.md)

**只想复核自主委托时，无需上车或申请云账户。** [SDD-194](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Adaptive-Missions) 在[独立研究目录](../../research/trek-194/README.md)运行合成任务。规划与现场选品可以分别咨询模型，模拟站点负责核验。普通桌面仿真默认本地 Qwen3-1.7B，经 Ollama 推理。[Orin NX 限额仿真](../testing/sdd192-llama.md)默认直连 llama.cpp。两种仿真均不会为实车打开端云复核或运动授权。

## 1. 先做被动检查

本页按公开仓 [OCI 生成器](../../scripts/orin_oci_release.py) 和[站点脚本](../../scripts/orin_site_deploy.sh)说明 Jetson Orin NX 的部署。旧版 13 容器预演和源码投影分支 `deploy/robot` 已归档。生产板使用不可变 ARM64 镜像，不检出源码。

板端核对 Linux ARM64、Docker Engine、Compose v2、Bash、Python 3、磁盘和时钟。保留前一版镜像、站点目录、任务账本和地图。宿主机负责驱动、遥控器、急停和底盘仲裁。加载对应 ROS 2 环境后查询实际话题，按车型调整速度话题名。

~~~bash
ros2 node list
ros2 topic list
ros2 topic info -v /cmd_vel
~~~

分别核对驱动与容器的 DDS 域、RMW、发现范围、QoS、TF、传感器时间戳和里程计。机器人正在运行或存在未核清操作时，仅做观测，不触发部署或运动自检。

## 2. 在构建机核对制品

[公开仓标签工作流](../../.github/workflows/ci.yml)的草稿只附站点配置包和校验文件。该工作流用提交号计算示例镜像标识，不能凭草稿直接激活。要部署，使用批准的真实镜像及其匹配目录。可在干净的 Linux ARM64 构建环境从已核验的版本生成以下只读候选。先设置唯一发布标识、板端绝对站点路径、机体标识和 ROS 域。

~~~bash
set -eu
: "${RELEASE_ID:?}" "${EDGE_SITE_DIR:?}" "${ROBOT_ID:?}" "${ROS_DOMAIN_ID:?}"
OUT="./dist/$RELEASE_ID"
test ! -e "$OUT"
python3 scripts/orin_oci_release.py build \
  --platform linux/arm64 --revision "$(git rev-parse HEAD)" \
  --release-id "$RELEASE_ID" --tag "edge-agent-ros/orin-runtime:$RELEASE_ID" \
  --site-dir "$EDGE_SITE_DIR" --robot-id "$ROBOT_ID" --ros-domain-id "$ROS_DOMAIN_ID" \
  --access-mode observe_only --render-site-dir "$OUT/site" --export-dir "$OUT"
python3 scripts/orin_oci_release.py verify "$OUT/site"
docker compose -f "$OUT/site/compose.orin.yaml" config --quiet
(cd "$OUT" && sha256sum -c "edge-orin-$RELEASE_ID-arm64.tar.gz.sha256")
~~~

核对 `site/release-manifest.json` 的提交、真实镜像 ID、平台、访问模式和两份 YAML 摘要。镜像归档另有校验文件。将同一批次的归档、校验文件、整个 `site` 目录及同版本 `scripts/orin_site_deploy.sh` 通过受信渠道传到板端。板端重新核对来源和内容。

| 访问模式 | 行为 |
|---|---|
| `observe_only` | 显式选择。Console 只读，关闭硬件 Survey 授权。仍生成三个服务，不能替代物理停机 |
| `attended_local` | 生成器默认值。值守模式，工作台仅监听回环地址，需另行批准 |
| `attended_lan` | 值守且开放操作网络，要求专用受保护网段与 `--operator-network-ack` |

## 3. 板端准备和交接

三个服务为 `realtime`、`control-plane`、`console`。按渲染清单检查 `site.env`、标定目录、模型路由、密钥文件挂载和八个外部卷。既有卷缺失时先核对备份和原机体，不能用空卷替换。控制面通过本机 Adapter 请求 `qwen3:1.7b`，需另备本地服务和权重。视觉路由的 `deepseek-flash` 别名不提供外发许可。无授权时禁止配入真实云凭据。

完成停接、原操作对账、独立停稳核验与操作者接管后，在板端按审核值设置绝对路径。`RELEASE_DIR` 指向上一步的站点目录，`IMAGE` 指向镜像归档，`DEPLOY` 指向部署脚本，`EDGE_SITE_DIR` 必须与渲染值一致。

~~~bash
set -eu
: "${EDGE_SITE_DIR:?}" "${RELEASE_DIR:?}" "${DEPLOY:?}" "${IMAGE:?}"
export EDGE_SITE_DIR
test -f "$IMAGE.sha256"
docker compose --env-file "$EDGE_SITE_DIR/site.env" -f "$RELEASE_DIR/compose.orin.yaml" config --quiet
bash "$DEPLOY" load-bundle "$IMAGE"
bash "$DEPLOY" status
~~~

导入后核对本机镜像 ID、架构和来源修订。获批且再次确认交接后，执行 `bash "$DEPLOY" activate "$RELEASE_DIR"`，再用 `bash "$DEPLOY" status` 核对当前版本和容器。切换会重建服务。脚本可能在旧 Console 不可达时继续，不能以此认定底盘已停。

- 核对 Console 的 `/api/state`、Agent 的 `/agent/skills`、Core 的 `/v1/odometry` 和 Survey 的 `/status`。健康探针对 Core 带错误码的 503 也可判为服务在线，必须另验里程计是否新鲜。
- 候选启动或健康异常时，保留日志并查验旧版恢复结果。退出码 6 须人工处置，7 表示检测到在途操作或运动。停接并重新交接后，可用 `bash "$DEPLOY" rollback "${PREVIOUS_DIR:?}"` 恢复已核验的上一版目录。切换镜像不会回滚账本。端口冲突时先查 `docker ps -a` 和 `ss -ltnp`，保留卷与回退镜像。

## 4. 仅在独立 ROS 2 台架运行自检

[自检实现](../../ros_adapter/bringup_selftest.py)支持轮式、四足、人形和无人机预设。默认 `dry_run` 检测到订阅者后会发送约 0.1 秒的零速度指令，可能干扰当前控制。仅在完成交接并隔离设备后，从 Linux 台架的源码根目录运行[入口](../../scripts/robot_bringup_selftest.py)。以下为轮式示例。

~~~bash
python3 scripts/robot_bringup_selftest.py \
  --manifest ros_adapter/manifests/lingao_orin_nx_wheeled.json \
  --ros-domain-id "${ROS_DOMAIN_ID:?}" --json
~~~

`--skip-http` 仅跳过 HTTP 检查。警告状态 `DEGRADED` 也可能得到退出码 0。逐项检查订阅者、样本更新、控制权与制动，不能凭 `READY` 下发运动。非零微动须单独评估、获批并安排急停值守。
