# Orin NX 实车静止录包与 LIO 性能候选

在本次室内 LingAo 的前 MID-360 + IMU 配置下，建议下一次停车换代采用 **2 线程、严格原始点时、标签掩码 12** 的候选，条件为 `img_en=0` 且 `/edge/slam/candidate/cloud` 无稠密云消费者。前雷达实际扫描约 10 Hz。候选缩短了数据送入到校正位姿送出的等待时间。相机参与的视觉更新、动态轨迹精度和绕圈闭合仍需另测。[逐轮摘要](public-results.json)（仅删除板端私有运行目录，原始 `results.json` 保留。）

| 同一停车包，排除最初20帧 | 原版 4 线程 | 候选 2 线程 |
|---|---:|---:|
| 三次独立运行的点云发送到校正位姿接收 p95 | 101.0 / 57.0 / 116.4 ms | 49.2 / 52.7 / 45.2 ms |
| 对齐原传感器采样时刻后的位姿年龄 p95 | 119.0 / 80.6 / 130.5 ms | 64.0 / 62.2 / 60.6 ms |
| 首次运行的映射进程平均 CPU | 0.54 核 | 0.41 核 |
| 首次运行有效平面点中位数 / 平均点面残差的中位数 | 4,834 / 12.48 mm | 4,802 / 12.72 mm |
| 三次最大位姿到达间隔 | 389–394 ms | 389–393 ms |

原始记录有 256 帧雷达、5,049 条 IMU 和 501 条独立轮速，轮速最大绝对前向速度 0.00036 m/s。筛选前的 2,912,798 个符合线号、距离要求的点中，掩码 12 去除了 17,126 个（0.59%）。该掩码使用 MID-360 的第 2–3 位作为降雨、雾、尘相关标志，仅作用于估计器输入。避障和停车仍读取它们各自的传感器输入。一组 B2 在停车时仍有两次三轴线速度范数超过 0.025 m/s，三次角速度超过 0.035 rad/s，同时 400 ms 内的位姿变化 p95 约 3 mm。[Livox 协议](https://livox-wiki-en.readthedocs.io/en/latest/tutorials/new_product/mid360/livox_eth_protocol_mid360.html#tag-information)

同一录包出现过 324.5 ms 的 IMU 到达空档。A4 与 B2 延迟最差的均为第 141 至 145 帧。独立的网卡收包观测中，前后 IMU 芯片时间戳间隔最大约 6 ms，网卡到达间隔最大约 7.2 ms。两次采样窗口不同。另一次实车对照在同一 40 秒内，从原厂 UID 0 发布端接收前雷达的 UID 1000 探针，默认 UDP 缓冲收到了 307 帧并报告 325 个 socket 丢包，显式 loopback transport 收到了 400 帧、0 个 socket 丢包。Linux `getsockopt(SO_RCVBUF)` 从 212,992 B 变为 4,194,304 B。只写 participant 的 `listenSocketBufferSize` 的试验仍读到 212,992 B。保留 domain 61、`ROS_LOCALHOST_ONLY=1` 和 SHM。[有效 transport XML](dds-loopback-transport-2m.xml) [Fast DDS 参数](https://fast-dds.docs.eprosima.com/en/v2.6.12/fastdds/xml_configuration/transports.html) [ROS 2 Humble 的 localhost transport 初始化](https://github.com/ros2/rmw_fastrtps/blob/humble/rmw_fastrtps_shared_cpp/src/participant.cpp)

两版在有稠密云订阅时均实际连续发送约 0.54 MB/帧。A4 两轮发送至 odom 的 p95 为 93 和 449 ms，B2 为 360 和 92 ms。现场 Console、地图或视觉服务若新增对该输出的依赖，应重新量测。IMU 外推支路在专域中发布了 2,893 个不同的新 IMU 采样时间，最大间隔 360 ms，输出 child frame 为空、角速度全零。现场控制继续使用 `/aft_mapped_to_init` 映射出的 `/edge/slam/candidate/imu_odom`。跨传感器可视化订阅试验的结束回执尚未取回。

## 工件与换代

- [ELF、完整源码、许可证、现场参数与运行依赖](fast-livo2-perf1-arm64.tgz) 的 SHA-256 为 `a250cc6d23fec3a679558b7ecbfd74f238b33d819fe21a28483c98fd5c80c63f`，内含的 ARM64 ELF 为 `e40eb502b9fbebab60b6087e437c67f12a67433e95450fcad82fc37ea66f5a4b`。
- [启动包](fast-livo2-perf1-launch.tar) 含 [启动脚本](run-orin-perf1.sh) 和有效 transport XML，包 SHA-256 为 `9a475f0b7a3de27d8c5198d9b4a9d20ed53b743d36430670b5643ea77253ff7b`。启动脚本检查 ELF、参数和 XML 的冻结散列。
- 候选基于独立 ROS 2 源码提交 `00fc6e397fa2d1844549ed2c03b7eec844f0e713`，使用 Release、`FAST_LIVO2_NATIVE=OFF` 构建并通过 14 个 gtest。热路径去掉点面匹配共用锁、两次无用途状态复制，以及无云订阅时的稠密云构建。严格模式验证实际 Livox 26 字节布局与逐点绝对纳秒，保留真实包间隔，以裁车后实际最大采样时刻同步。旧编译源身份和真实板端参数保存在 [identity.json](identity.json)。[可审补丁](../../../capabilities/hardware-autonomy/fast-livo2-00fc6e-orin-perf1.patch)
- 原厂控制链和地图任务所有者执行停车、排空和新 epoch 交接。候选和启动包放到现场 `/home/cas/edge-site/slam-build/lingao-perf-20261203-ygxy/` 后，使用 `bash run-orin-perf1.sh`，继续沿用原来的 candidate 话题。回退时同样停车、停止候选并由现场所有者建立新的 epoch，再运行 `/home/cas/edge-site/slam-build/fastlivo2-00fc6e-humble1/candidate-run.sh`。原二进制 SHA-256 为 `de0c72e655fcbe59804e5d7df4b293a32412a030aef2e7740d06c6414726833f`。

## 复测

在 Orin 上 source `/opt/ros/humble/setup.bash` 和基线 cv_bridge 安装。全量源码可用 `cmake -S src/fast_livo2 -B build -DCMAKE_BUILD_TYPE=Release -DFAST_LIVO2_NATIVE=OFF -DBUILD_TESTING=ON`、`cmake --build build --parallel 2` 及 `ctest --test-dir build --output-on-failure` 编译验证。原 ARM 构建复用了源码和编译选项相同的六个未修改目标文件。板端完整回放明细在私有试验目录各 `run-*/metrics.json`。本地摘要只包含已从现场读回的数字。

```bash
export ROS_DOMAIN_ID=164 ROS_LOCALHOST_ONLY=1
python3 replay.py --bag "$stationary_bag" --binary "$candidate_binary" \
  --params "$baseline_parameters" --output "$new_trial_dir" --threads 2 --mask 12
```

原版以其实际 ELF 运行，省略 `--mask`。 `--cloud` 打开独立稠密云订阅，`--propagate` 仅用于隔离预测支路复测。回放程序只向专域输入发送录制的雷达和 IMU。独立轮速只用于确认停车。跨 UID 接收侧对照要让两只 [DDS 探针](dds_receive_probe.py) 使用同一个 `--start` 和时长，只有大缓冲组载入显式 loopback XML。网卡只读检查保留协议时间和计数，原始图像和点云均留在板端。[网卡 IMU 核对](imu_ingress.py) [驱动 UDP / 调度检查](udp_observe.py)
