# 软件许可与适用范围

[项目首页](../README.md) · [许可原文](LICENSE.md) · [English](#english)

本版本中权利人有权授权的原创软件按以下范围提供。既有版本保留原条款。

| 范围 | 许可 |
| --- | --- |
| 公共契约 edge_contracts/ 和 ROS 接口 src/edge_interfaces/ | [Apache-2.0](Apache-2.0.txt) |
| 其余原创软件，包括核心、网关和官方插件 | [AGPL-3.0-only](LICENSE.md) |

两者均允许商用。分发受 AGPL 约束的二进制时，按第 6 条提供对应源代码。修改版支持网络交互时，须依第 13 条显著地向所有远程交互用户免费提供获取该版本对应源码的途径。欢迎[向上游提交 PR](community.md)，许可不强制回传。

独立插件可选择兼容的许可。是否构成组合作品取决于具体集成方式。分发 Apache 部分时请遵守第 4 条，包括附带许可、标明修改及保留适用声明。如需要其他条款，可通过 GitHub Issue 联系维护者，请勿公开商业机密。另行授权须由相关权利人书面同意。[贡献协议草案](CLA-draft.md)尚未生效。

## 其他内容

第三方代码、模型和素材保留各自的许可、署名与分发条件。使用整包或衍生作品时，请核对实际包含的组件。以下列出常用入口。

| 内容 | 来源与条款 |
| --- | --- |
| 网站与回放中的 Three.js | [网站 MIT 声明](site/LICENSE-three.txt) · [播放器 MIT 声明](site/player/LICENSE-three.txt) |
| XLeRobot 首页模型与异构复跑 | [Vector-Wangel/XLeRobot](https://github.com/Vector-Wangel/XLeRobot/tree/7af6d56384391a04f5e9ec4978639eb59c0bf113/simulation/Maniskill/assets/xlerobot) · [Apache-2.0](site/LICENSE-XLeRobot.txt)。对前置版 URDF 与可视网格建立索引并量化，重设展示姿态和材质，添加面板、计算盒与指示灯。仿真采用差速驱动代理与指尖接触垫。 |
| 历史 SO-101 仿真画面 | [TheRobotStudio SO-101](https://github.com/TheRobotStudio/SO-ARM100/tree/141aea7bcac2744d92998e30268c413202a56f96/Simulation/SO101) · [上游许可](https://github.com/TheRobotStudio/SO-ARM100/blob/141aea7bcac2744d92998e30268c413202a56f96/LICENSE)。在移动底盘上重放冻结指令并渲染，未分发该模型的原始网格。 |
| 历史仿真模型 | [Crazyflie](../scene/campus_large/robots/licenses/crazyflie.txt) · [Unitree Go1](../scene/campus_large/robots/licenses/go1.txt) · [Unitree G1](../scene/campus_large/robots/licenses/g1.txt) · [场景资源清单](../scene/campus_large/asset-lock.json) |
| 历史场景中的地理数据 | [3DBAG、PDOK 影像与 BGT 步道的来源、署名和适用条款](../scene/campus_large/real_site_data/README.md) |

论文、文档、插图、地图、点云、图像与视频、实验记录、数据集和模型权重不随上述软件许可一并授权。公开浏览或下载这些材料不代表取得再利用权。请依各项材料所附条款和适用法律使用，需要其他许可时联系相应权利人。

## English

Original software in edge_contracts/ and src/edge_interfaces/ uses [Apache-2.0](Apache-2.0.txt). Other original software uses [AGPL-3.0-only](LICENSE.md), to the extent the licensors control the rights. Both allow commercial use. Follow AGPL sections 4–6 for distribution and section 13 for modified versions supporting remote network interaction. Upstream PRs are welcome and voluntary. Separate terms require written permission. Earlier versions and third-party works retain their terms.

The software grant excludes manuscripts, documentation, figures, maps, scans, images, videos, experiment records, datasets and model weights. Check each item's terms and applicable law before reuse. The full license governs.
