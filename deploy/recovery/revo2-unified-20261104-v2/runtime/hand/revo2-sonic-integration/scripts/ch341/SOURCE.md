# ch341.c 来源与校验

CH340 (`1a86:7523`) USB-转-串口驱动源码，用于在 Jetson Orin 内核 `5.15.185-tegra`
out-of-tree 编译 `ch341.ko`（本内核未编入该驱动）。

- 上游：Linux stable tree, tag **v5.15.185**
  `https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git/plain/drivers/usb/serial/ch341.c?h=v5.15.185`
- License：GPL-2.0（见文件头 SPDX）
- sha256：`f66d070eab6235b8a5c7a06a283d2feecb8fa3d81bc1323c847c2d2cbf7bd410`
- 行数：889

## 为什么 vendor 源码而不是 .ko
- `.ko` 是二进制产物，被 `.gitignore` 忽略（且仅对 `5.15.185-tegra` 有效）。
- vendor 源码 + Makefile 让构建可复现、可离线（不必每次联网拉源）。
- 选 v5.15.185 是为匹配运行内核版本；该驱动 upstream 长期稳定，5.15.x 各小版本一致。

## 更新办法
若内核升级，改取对应 tag 的 ch341.c，更新此处 sha256，重跑 `scripts/build_ch341.sh`。
