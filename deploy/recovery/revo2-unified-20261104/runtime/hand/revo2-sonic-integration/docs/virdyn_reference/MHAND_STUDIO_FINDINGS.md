# mHand Studio 安装包分析 — Virdyn 手套接入关键信息

> 来源:用户提供的 `mHandStudio.rar`(Windows 版 mHand Studio,Unity 应用)。
> 仅提取分析了文档/配置/.NET 程序集,未保留大体积 Unity 资源。

## 确认的架构(用户手册 + 程序集符号)
- mHand Studio 是 **Windows** 应用(Unity + .NET Framework 4.5),原生插件在 `Plugins/x86_64/`:
  `VDMocapSDK_mHandPro.dll`、`VDMocapSDK_DataShare.dll`、`VDHandCalibrationSDK.dll`、`vdposi_offline.dll`。
- 手册「⑤ 广播菜单」明确:**设置 IP + 端口,通过 UDP 协议广播数据**(`数据广播IP` / `数据广播端口`)。
  → Windows 上把广播目标设成 Orin `192.168.102.206:<port>`,Orin 收 UDP 即可。
- 接收器(dongle)是 **USB → COM 口**(需驱动),与控制器 2.4G 自动配对。

## `mHandAPI.dll`(C# 数据接口,~20KB)暴露的 API(strings 确认)
- 事件式接收:`OnRecvMocapData` / `MocapDataReceivedHandler` / `add_MocapDataReceivedEvent` /
  `setMocapDataCallBackFunc`。
- 连接:`_connect` / `_disConnect` / `GetConnectState`,状态枚举
  `CONNECTED_NONE / CONNECTED_LeftGlove / CONNECTED_RightGlove / CONNECTED_BothGloves`。
- 数据类型 `GloveMocapData` 字段(部分):`quaternion`、`frameIndex`、
  `GM_LeftGlove`/`GM_RightGlove`、`HM_LeftTracker`/`HM_RightTracker`、`HandNode`、`NODES_HAND`、
  `failedNodes`/`failedNodesLength`、`LeftGloveFrequency`/`RightGloveFrequency`、
  `LeftGlovePower`/`RightGlovePower`、`InitialModelNodes`、`quat_EndCalibration_root`。
- 用到 `Marshal`(原生互操作)→ 很可能 P/Invoke 进 `VDMocapSDK_*.dll`。
  **(精确字节布局 / DllImport 签名 / 端口由反编译 agent 补全)**

## 每手关节数 = 20(标定 XML + FBX 配置双重确认)
- `CalibrationFiles/CQ_HR_0.xml`、`CQ_HL_0.xml`:每手 `NODE0..NODE19`(20 节),每节 4 float = 一个四元数;
  另有 `NODE0Y`(root yaw 参考)。已存到 `docs/virdyn_reference/`。
- `VDSampleSettingsForWriteAnimToFbx.json` 的手指节点命名确认:
  **拇指 3 节**(Thumb/Thumb1/Thumb2),**食/中/环/小各 4 节**(Finger/1/2/3)。
- 这与外部调研(每手 20 关节)一致。

## 标定数据可直接复用
`docs/virdyn_reference/CQ_HR_0.xml` 是**右手**标定(与我们的右手 Revo2Touch 对应),
20 个四元数可作为 open-pose 参考,接入后用于把关节四元数换算成弯曲量。

## 待补(反编译 agent 进行中)
1. `GloveMocapData` 完整结构体 + 字节序 + UDP 包布局(原始 marshal 还是手搭 byte[])。
2. `[DllImport]` 列表(原生 SDK 入口),判断能否在 Linux 复用 `.so`。
3. 四元数分量序(w,x,y,z 还是 x,y,z,w)。
4. 默认/可配端口号。
