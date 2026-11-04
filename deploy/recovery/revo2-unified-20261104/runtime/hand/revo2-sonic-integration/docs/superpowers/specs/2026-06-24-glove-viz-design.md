# 设计：手套实时 3D 骨架可视化

日期：2026-06-24　分支：`feature/glove-viz`

## 目标
在 Orin 本机屏幕上开一个窗口，实时画出 Virdyn mHand Pro 数据手套的 **20 节点骨架**，
跟着真实手套姿态/手指弯曲实时动。**纯只读，不连接也不驱动 Revo2 真手。**

## 非目标（YAGNI）
- 不画手型网格（先骨架：球+线，够验证姿态）。
- 不驱动真手（这是纯可视化）。
- 不画机械手 URDF（那是下一个独立任务）。
- 不做录制/回放/标定 UI。

## 技术栈
- **PySide6 + pyqtgraph 的 `GLViewWidget`**（OpenGL 3D），装进仓库 venv：
  `PySide6`、`pyqtgraph`、`PyOpenGL`。
- 数据：复用已验证的 `revo2_control.virdyn.VirdynGlove`（ctypes 回调 `GloveMocapData`）。
- 显示：Orin 桌面 `DISPLAY=:1`（x11 会话，已确认从 SSH 带 `DISPLAY=:1` 可启动到 Orin 屏幕）。
- GPU：tegra（`/dev/nvhost-gpu` 在），本地硬件渲染。

## 架构（解耦、可单测）
三层，职责单一：

1. **`SKELETON_EDGES`（纯数据，`src/revo2_control/glove_skeleton.py`）**
   - 20 节点的骨骼连接关系：手腕(0) → 每根手指链。
   - 拇指 0→1→2→3、食指 0→4→5→6→7、中指 0→8→9→10→11、环指 0→12→13→14→15、小指 0→16→17→18→19。
   - 纯常量 + 校验函数，可单测（所有边的端点在 0..19、构成连通骨架）。

2. **`GloveStreamReader`（无 GUI，`src/revo2_control/glove_stream.py`）**
   - 包 `VirdynGlove`：`start()` 注册回调 + Connect，后台收帧，线程安全存“最新右手帧”。
   - `latest()` 返回最近一帧的 `(positions[20][3], quats[20][4], sensor_states[20], meta)` 的**快照拷贝**
     （回调里立刻拍快照存基本类型，避免 ctypes 按值传参的陈旧引用坑——已在诊断中验证过这个写法）。
   - `stop()` 断开。不含任何 Qt 依赖，可在无显示环境单测（mock VirdynGlove）。

3. **`examples/glove_viz.py`（GUI 层）**
   - `GLViewWidget` 场景：20 个 `GLScatterPlotItem` 节点球 + 按 `SKELETON_EDGES` 的 `GLLinePlotItem` 连线。
   - QTimer ~30fps：拉 `reader.latest()` → 更新点/线坐标 → 节点颜色按传感器状态
     （Well=绿 / BadMag=黄 / NoData/其他=灰）。
   - 标题/HUD：电量、频率、帧号、收到帧数。
   - 坐标：用 `position[20][3]`（米）直接作 3D 坐标；相机自动居中。

## 数据流
```
手套 → dongle → /dev/ttyXRUSB0 → libVDMocapSDK_*.so
   → VirdynGlove 回调(GloveMocapData) → GloveStreamReader 拍快照(线程安全)
   → QTimer 30fps 读 latest() → GLViewWidget 更新 20 球 + 骨架线
```

## 安全
- `glove_stream.py` / `glove_viz.py` **不 import `Revo2Hand`**，不发任何 `set_finger`/`move`。真手不动。
- 只读手套传感器流；`Ctrl-C` 或关窗即 `stop()` 断开。

## 测试
- `tests/test_glove_skeleton.py`：边端点合法、节点全覆盖、无重复、构成树。
- `GloveStreamReader` 的快照逻辑：用假回调注入一帧，验证 `latest()` 返回独立拷贝且字段正确（mock `VirdynGlove`，不需硬件）。
- GUI 层不强制单测（依赖显示）；靠实机在 Orin 屏幕目视验证。

## 落地步骤
1. venv 装 PySide6/pyqtgraph/PyOpenGL（记入 requirements-dev 或单独说明）。
2. TDD `glove_skeleton.py`（边定义）。
3. TDD `glove_stream.py`（快照读取，mock 硬件）。
4. 写 `glove_viz.py`（GUI），`DISPLAY=:1` 在 Orin 屏幕启动，目视验证手套动→骨架动。
5. 小步提交，feature 分支，合并前自查。
