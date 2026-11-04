# Virdyn mHandPro Linux SDK — 来源与说明

用于在 Jetson Orin(Ubuntu 22.04 aarch64)上**原生**读取 Virdyn mHand Pro 数据手套数据,
驱动 Revo2 灵巧手(线 B 遥操作)。

- 来源:用户提供的 `mHandPro_LinuxSDK.zip`(BrainCo/Virdyn 官方 Linux SDK Demo,2025)。
- 支持:Ubuntu 20.04/22.04 x64/arm64(另含 kylin v10 arm64)。
- 本目录**只跟踪源码/头文件/示例/文档**;二进制(`.so`/`.ko`/`.o`/`bin/`/`driver/**/build/`)按 .gitignore 排除。

## 关键二进制(不入库,需本地放置)
- `lib/arm64/libVDMocapSDK_mHandProArm64.so`
  - arch: ELF aarch64;按 Ubuntu 22.04 arm64 编译(匹配本 Orin)。
  - sha256: `3c184483302ccb139513d7c5f2da1abeff11c7e66c0bef65e4bc4bdf4900868e`
  - size: 10996064 bytes
  - 重新获取:解压官方 `mHandPro_LinuxSDK.zip` → `mHandPro_LinuxSDK/lib/arm64/`(或 `so/ubuntu22.04_arm64/`)。

## 关键源码/头(已入库)
- `include/VDMocapSDK_mHandPro_DataType.h` — 数据结构 `_GloveMocapData_`
  (quaternion[20][4] wxyz / position / gyr / acc / velocity / sensorState),节点枚举 `_HandNodes_`(20)。
- `driver/Linux_3.6/xr_usb_serial_common.c` 等 — dongle 的 Exar/MaxLinear XR21V USB-UART 驱动源码,
  编出 `xr_usb_serial_common.ko` → 接收器枚举为 `/dev/ttyXRUSB0`。
- `main.cpp` / `libCodeTest.{h,cpp}` — 官方调用示例(dlopen .so → Initial → SetCallback → Connect)。

## 调用要点(给我们的 ctypes 封装参考)
1. `Initial(WS_Geo, initPosR[20][3], initPosL[20][3])` 必须先调。
2. `SetGloveDataCallBackFunc(cb)`,回调签名 `void cb(_GloveMocapData_ R, _GloveMocapData_ L)`。
3. `Connect()` → `_ConnectState_`。
4. 回调里取右手 `quaternion[20][4]`(wxyz),节点序:0手腕,1-3拇指,4-7食指,8-11中指,12-15环指,16-19小指。
5. 标定:`StartCalibration(CM_Apose, rootQuat[4])` / `FastCalibration` / 磁校准系列。
6. 串口权限:`sudo chown <user> /dev/ttyXRUSB0`(或用 udev dialout 规则)。

## License
见 `driver/Linux_3.6/LICENSE.txt`(驱动部分)。SDK 二进制版权归 Virdyn,勿外传。
