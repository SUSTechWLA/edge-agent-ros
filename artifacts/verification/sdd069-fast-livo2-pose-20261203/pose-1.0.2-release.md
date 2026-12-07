# 车体位姿适配器 v1.0.2

实机使用现场已验证的安装变换、话题、ROS_DOMAIN_ID、RMW 配置和 0.4 s TTL。此次修复影响短断流后的停稳见证。位姿提供者只发布 Odometry 和健康状态。已录得速度与位姿冲突的[实机静止采样](field-stationary-65s.json)，以及 [Humble](disputed-twist-humble.json) 和 [Jazzy](disputed-twist-jazzy.json) 两次独立 DDS 注入。

## 在新代次启动

1. 保持底盘停稳，现场所有者核对运动账本无在途操作、原有制动生效，保存旧配置、执行文件 SHA、旧状态和已认领的 epoch 文件。停止旧适配器，按站点计划切换唯一的 FAST-LIVO2 实例。
2. 新配置继承经核验的安装与话题字段，填写由新 LIO 监督进程签发的实际 `boot_id`，并生成全新 `epoch`（例如 `explore-` 加随机 UUID）。计算并登记这份配置的 SHA。保留原持久化 epoch 目录；既有认领文件可阻止误用旧代次。
3. 在当前 ROS 环境执行 `python3 -B -m ros_adapter.fast_livo2_pose --config <本次新配置> --epoch-dir <站点原持久认领目录>`。观察唯一的 corrected IMU Odometry 和原厂轮速实际投稿，持续满足两源停稳条件后应发布 `READY`、当前 boot/epoch/config SHA、同一路径上原始采样时戳的 `explore_odom → base_foot`。地图和状态消费者各自核对新来源，保存或结束上一地图代次后再接纳新轨迹。
4. 留存首次恢复或故障回执中的触发值、时戳与端点身份。户外、动态行驶和真实制动的验收由站点另行执行。

## 回退

停车、安全点结算后停用 v1.0.2，恢复站点备份的上一适配器与指定 LIO 配置。保留已认领的 epoch 和两次状态，按对应实际 LIO 启动身份签发另一份全新 epoch 配置，重走静止初始化。消费者显式接纳该新代次。
