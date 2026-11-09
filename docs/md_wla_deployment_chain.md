# 部署链路与版本对应

推荐方式是：**工作站、G1、Thor 克隆同一 Git 仓库、检出同一发布版本，各自按角色安装依赖与资产**。设备上直接阅读相同的源码，不必先对照 manifest。首次安装见 [安装说明](install.md)，运行见 [README QUICKSTART](../README.md#quickstart) 和 [操作维护](operations.md)。

## 五层分别管理

| 层 | 内容 | 获取与验证 |
| --- | --- | --- |
| 源码 | 本仓库包、薄入口、viewer 前端 | Git commit + 工作区差异；uv 安装；检查模块实际来源 |
| 系统与 Python 环境 | 设备 ABI、SDK、各角色 venv | 官方/授权来源，平台版本核对；uv pip check；导入检查 |
| 运行资产 | native、ONNX、设备配置、viewer meshes | 来源/哈希/构建记录；对应平台无设备检查 |
| 模型 | bundle、backbone、processor、normalization | 同一发布物、契约及逐文件哈希；录制输入推理 |
| 执行 | 设备服务、模型前台进程、会话与发送器 | 人工配置与启动；现场安全门和物理验收 |

Git clone 和 uv 安装只覆盖其声明的部分，不会自动获取项目专用模型、生成设备配置、安装系统 SDK 或启动设备。历史 freeze、旧工作站缓存以及本地恢复归档都不是新机必备的隐式输入。

## 源码根与运行根

- 源码实现分别在 [robot](../src/md_wla_robot)、[thor](../src/md_wla_thor)、[common](../src/md_wla_common) 与 [deploy kit](../src/md_wla_deploy_kit)。
- [G1 入口](../entrypoints/g1) 和 [Thor 入口](../entrypoints/thor) 是薄包装，不另存一套实现。
- [viewer 前端](../web/viewer) 随源码交付；URDF/mesh 等运行资产仍需另行准备。
- `MD_WLA_ROOT` 只指定资产/site/runtime 根，不替换代码源。默认源码运行可使用 checkout 根；从其他 cwd 启动不应改变资产根。
- 普通 wheel 的辅助入口和静态资源用 `MD_WLA_SOURCE_ROOT` 显式指向同版本完整 checkout；editable 可从模块定位源码树。不要把 site-packages 当作源码根，也不要让此变量指向其他版本。
- 设备 IP、网卡、串口、相机身份按安装说明分别填写，不能复制其他机器的现场配置而不核对。

同一 commit 仅证明提交版本相同；存在 dirty 改动时还要保存差异或文件哈希。wheel 回执证明所构建字节的来源记录，不证明来源可信或已经物理验收。安装后检查模块 `__file__`，避免旧 wheel、tools/lib 或 PYTHONPATH 遮蔽当前源码。

## 角色与数据面

G1 运行身体控制器、相机及手部执行链；Thor 运行模型、桥接发送端和可选 viewer。G1 系统/相机 ABI、Python 3.10 手部环境、Thor CPU bridge 与 GPU 模型环境不能合并为一个通用 venv。

| 默认端口 | 方向 | 内容 |
| --- | --- | --- |
| 5555 | G1 → Thor | 相机帧 |
| 5556 | Thor → G1 | protocol-v4 身体 token |
| 5557 | G1 → Thor | 身体观测与心跳 |
| 5560 | Thor → G1 source | 手部命令；本机 source 再转给执行器 |
| 5561 | G1 → Thor | 手部实测反馈 |
| 18077 | Thor 回环 | WLA 模型服务 |

地址规则以 [公共地址模块](../src/md_wla_common/md_wla_addresses.py) 和设备 site 配置为准。两端 `--thor-address` 必须一致；实际防火墙与路由需单独验证。安装/import 检查不证明网络就绪。

## 模型与 native 的独立发布

模型切换见 [模型投递与切换](model_relay_to_thor.md)。项目 checkpoint 若无公开下载地址，需要授权获取；仓库不包含已清理的历史 release。服务与发送器必须使用相同 bundle；切换前停止旧发送与模型进程，不热替换运行中的 release。

native 需要目标 G1 平台的编译器、CUDA/TensorRT/DDS/SDK 和配套 ONNX。准备源码、构建、无设备检查与安装是不同步骤，入口见 [native v4 说明](md_wla_native_v4_controller.md)。原始上游与本仓库补丁后的实现不等价，不能直接下载上游二进制就声称已应用本项目控制语义。

发布验证应包括 build-info、依赖加载路径、引擎加载、文件哈希及回退副本。历史哈希、历史站立验收或一次 --help 成功不适用于新二进制。新机器的物理控制验收必须单独进行。

## 可选：旧 tools 兼容交付

不使用完整 checkout 的受控设备，仍可采用 [G1 manifest](../deploy/manifests/g1.json) / [Thor manifest](../deploy/manifests/thor.json) 驱动的兼容交付。**这是发布维护者的可选机制，不是普通用户阅读设备代码或安装的前提。**

离线清单/导出不会连接设备：

```bash
python src/md_wla_deploy_kit/sync_deployment.py --host robot --list
python src/md_wla_deploy_kit/sync_deployment.py --host thor --list
python src/md_wla_deploy_kit/sync_deployment.py --host robot --export /tmp/new-g1-code-package
python src/md_wla_deploy_kit/sync_deployment.py --host thor --export /tmp/new-thor-code-package
```

导出目的地必须不存在。交付包括薄入口、tools/lib 下的包、manifest 选定的静态页/映射及模板，不再只是扁平 Python 文件。它不包含完整模型、venv、设备凭证或运行资产，不是整机恢复包。

远端 `--check` 是只读比对，但会连接目标设备，必须显式指定目标绝对根及传输选项。实际同步先对整批文件做预检；存在未授权分歧、符号链接祖先等拒绝项时整批不写。不要习惯性使用 replace：先保留并比较目标修改，再明确授权替换范围。同步不会启停服务、enable、安装系统依赖或改变 tools 以外的运行资产。

[统一恢复工具](../src/md_wla_deploy_kit/unified_recovery.py) 是另选的离线恢复机制，需要完整且匹配的外部载荷；不是 GitHub 联网安装的先决条件。已清理历史材料的位置见 [本地归档索引](archive_index.md)，归档仅存在于原工作站，不应作为公共下载来源。

## 验收分层

1. **源码安装**：editable/noneditable 来源正确，没有旧副本遮蔽。
2. **Python 依赖**：在相应解释器完成解析、安装和 uv pip check。
3. **平台资产/ABI**：在目标平台验证系统 SDK、GPU 库、native 和模型载荷。
4. **无动作检查**：区分纯离线 import/help、连接现场传感器预检与录制输入推理。
5. **实机验收**：现场独立执行，需安全准备和明确动作授权。

前一层通过不能代替后一层。本仓库的文档更新和工作站测试不代表板端已更新，更不代表服务当前状态或机器人已通过验收。
