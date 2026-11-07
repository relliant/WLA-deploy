# 本地清理与归档索引

2026-11-07 的本地清理将以下 C 类物料完整复制到仓库外目录：

`/home/sia_luo/archives/md_wla_brainco/cleanup-20261107T022334Z`

这是**仅位于当前机器的本地副本，不是远端备份**。归档包含 68 个文件、11 个目录，文件内容共 6,990,888 字节。`manifest.jsonl` 记录每项的仓库相对路径、类型、POSIX mode、大小和文件 SHA-256；其 SHA-256 为：

`7c7133f6f6b971a7fa1f61ef7b526c6cf6726fbe0d4f24e7e246f2c796a59a6a`

归档范围：

- `deploy/receipts/`
- `deploy/g1/evidence/`
- `releases/native-standing-r17d/`
- `artifacts/task17-thor-delivery-v2-20261105/`
- `artifacts/thor-direct-observation-a36bbb962b9e/`
- `runtime-deps/20261014-local-reference/receipt.json`
- `docs/cleanup_log.md`

归档根目录中的 `RECOVERY.txt` 给出验证和恢复命令。恢复前应先验证 `manifest.jsonl` 自身 SHA-256，并逐项校验 payload；全量恢复会把 `payload/` 下的仓库相对路径复制回本仓库，但不会恢复 Git index 状态。

同时删除但**没有归档**的本地内容包括 A/D 类目标、`artifacts/gr00t-client-wheels-task17-v2-20261105/` 和除上述 C3 外的整个本地 `releases/`。因此 `deploy/environments/local-deploy-runtime.txt` 所述本地 0.1.0 wheel 已不在工作树内，不能再暗示可就地复现。部署主机上的 `releases/`、默认远端模型路径及远端环境未由这次本地清理修改。

`artifacts/gr00t-client-wheels-direct-observation-v1/` 最初因比已归档的 C5 `wheels/` 多出 `validate_installed.py` 而保留。2026-11-07 用户追加明确授权后，已删除整个 B2 目录（8 个文件，301,711 字节），包括该脚本；本次追加删除未另行归档。归档中的首次 `final-validation.json` 保留当时状态，本段记录后续变更。
