# DVC 调研报告

记录日期：2026-12-10。当前完成固定版本的最小真实工作流、文件身份与对象变化观测、源码调用定位。DiskSim 已在 Docker 中构建并运行上游验证，22/23 项通过，完整验收仍未通过。尚未完成应用访问轨迹采集、空间竞争验证或 DVC 工作负载的 HDD 仿真，不报告性能收益。

## 环境与复现

| 项目 | 已验证记录 |
| --- | --- |
| Python / Git | 3.11.14 / 2.51.0 |
| DVC | 3.67.1；源码标签对应提交 `356dfa03278058b02df42124f243c2c345329dae` |
| 关键依赖 | dvc-data 3.18.3、dvc-objects 5.3.1、fsspec 2026.9.0、scmrepo 3.6.2、PyYAML 6.0.4 |
| 操作系统 | macOS 27.2.1、ARM64 |
| 文件系统／设备 | APFS、内置 SSD；设备块大小 4096 字节，文件系统分配单元大小未自动取得 |
| 主实验候选链接模式 | hardlink：本机已确认工作文件与缓存对象具有相同设备号与 inode |
| 正式负载来源 | 优先复用官方 dvc-bench；本次 tiny 的 6 项 add/checkout 原版测试全部通过 |
| 采集层 | DVC 主线程函数调用、底层链接函数返回结果、工作文件身份与内容哈希；不是块设备请求 |
| 最小改造点 | 候选为 `Output.add` / 对象传输完成后的差分及版本切换后的引用更新；在线适配尚未实现 |
| HDD 成本来源 | 现成 DiskSim 已完成容器构建，上游验证 22/23；尚无 DVC 布局成本结果，见 `DISKSIM.md` |

完整依赖锁定于 `uv.lock`。摘要见 [`research/dvc_observations.json`](../research/dvc_observations.json)，函数及源码哈希见 [`research/source_calls.json`](../research/source_calls.json)。公开轨迹与工具选择见 [复用调研](TRACE_REUSE.md)。

```bash
uv sync --locked
uv run dvc-predict research --output artifacts/runs/research-new
uv run dvc-predict research --output artifacts/runs/research-plain-new --modes hardlink --plain
uv run python scripts/summarize_research.py artifacts/runs/research-new \
  --plain artifacts/runs/research-plain-new --output research
```

运行目录必须不存在，以免覆盖证据。四种链接模式使用独立的 Git/DVC 项目，只在实验项目中清理。原始证据为各模式目录内的 `commands.json`、`snapshots.json`、`calls/*.json`、`calls/*.links.json`；摘要保存命令和快照文件的 SHA-256。`--plain` 直接运行原版 DVC，本次 hardlink 对照的对象、恢复、清理结果与探针版一致。

## 操作与对象变化

固定随机种子生成 `alpha.bin`（32 KiB）、`beta.bin`（64 KiB）、`shared.bin`（8 KiB）。这些文件只验证机制，不代表正式负载分布。记录保留命令、返回码、stdout、stderr 和宿主耗时。

| 阶段 | 操作 | 实际变化／校验 |
| --- | --- | --- |
| v1 | `dvc add data`，Git 提交元数据并打 v1 标签 | 3 个文件对象 + 1 个目录对象，共 4 个缓存对象 |
| v2 | unprotect 后只改 alpha，再 add、Git 提交 | 新增 alpha 和目录对象；总数 6；beta、shared 复用原对象 |
| 恢复 v1 | `git checkout v1`，`dvc checkout` | 三个文件内容哈希均与 v1 一致 |
| 恢复 v2 | 切回 main，再 checkout | 三个文件内容哈希均与 v2 一致，status 无变化 |
| 保留所有提交清理 | `dvc gc --all-commits --force` | 仍保留 6 个对象 |
| 仅保留工作区清理 | `dvc gc --workspace --force` | 删除 v1 独占的 alpha 和 v1 目录对象，共 2 个 |
| 清理后尝试 v1 | 再切元数据并 checkout | 四种模式均不能完整恢复；Git 历史不足以单独保留数据 |
| 实验结束 | 切回 main 并 checkout | 再次逐文件校验 v2 内容正确 |

四种模式得到相同的对象增量和共享关系。每次快照还重新计算缓存对象 MD5，避免修改 hardlink 工作文件时误改旧缓存却未察觉。

有一项版本特定现象需保留：清理后 copy、hardlink、reflink 的旧版 checkout 返回 255；symlink 返回 0，但 alpha 内容不匹配旧版本，另两个文件仍匹配。此处仅记录实测现象，尚未完成上游缺陷根因分析，不泛化到其他场景。恢复验收必须校验内容，不能只看退出码。

## 对象与版本关系

```mermaid
flowchart LR
    G1[Git v1 元数据] --> T1[v1 目录对象 .dir]
    G2[Git v2 元数据] --> T2[v2 目录对象 .dir]
    T1 --> A1[旧 alpha 对象]
    T2 --> A2[新 alpha 对象]
    T1 --> B[beta 对象]
    T2 --> B
    T1 --> S[shared 对象]
    T2 --> S
    W[当前工作目录] -->|实测 hardlink| A2
    W -->|实测 hardlink| B
    W -->|实测 hardlink| S
```

`.dvc` 中的目录 ID 指向 `.dvc/cache/files/md5/<前两位>/<其余字符>.dir`。目录对象是包含文件相对路径及内容 ID 的 JSON；文件对象采用同样的两级哈希路径，不带 `.dir`。脚本实际解析目录内容并核对对象哈希。

| 对象 | ID | 引用 |
| --- | --- | --- |
| v1 目录 | `4d8e86343164c0bc7c87117366f2d6dc.dir` | v1 |
| v2 目录 | `31a85f59d6f12f4613b2cdc48552f589.dir` | v2 |
| 旧 alpha | `cb9e7b3a8017de01ba0ca14c35d31730` | v1 |
| 新 alpha | `2faf43980e924c02cf23c0efaa27844d` | v2 |
| beta | `9a225e83d9f27807306283b62a2bdf2b` | v1、v2 |
| shared | `c80474ee1ae9986b031fc6cc4ac02e1a` | v1、v2 |

Git 保存版本元数据，DVC 本地缓存保存对象。本次机制实验未配置远程；官方 benchmark 数据下载另行记录。

## 链接与读取位置

| 显式配置 | 本机观测 | 结论边界 |
| --- | --- | --- |
| copy | 不同 inode、工作文件可写；恢复时从缓存到工作目录临时文件的 reflink 调用成功 | 配置 copy 不能证明物理区段完全独立 |
| hardlink | 相同设备号和 inode、链接数为 2，工作文件只读 | 文件身份层面，工作目录和缓存引用同一对象 |
| symlink | 工作文件为符号链接，指向缓存哈希路径，跟随后的身份一致 | 文件访问解析到缓存对象；迁移要考虑路径引用 |
| reflink | 不同 inode、工作文件可写，reflink 调用成功 | clone API 已执行，未取得物理共享区段映射 |

源码解释：`dvc_objects/fs/utils.py:154 copyfile` 优先尝试 `system.reflink`；Darwin 的 `dvc_objects/fs/system.py:86 reflink` 调用 `clonefile`。探针保留 source、target 和成功／errno，避免把一次尝试调用当成成功。

内容校验读取了工作文件，但这些读取属于验证活动，不标成应用热度。当前没有采集 OS 缓存命中或块设备请求，不能据此计算磁头移动、证明物理连续性，或把 SSD 访问当 HDD 测量。

## 固定版本源码路径

这些位置由实际调用与已安装源码交叉核对；行号对应函数首行或装饰器起点，文件 SHA-256 存于 `source_calls.json`。未把旧版本的 `Output.save/commit` 默认当作本版 add 的入口。

| 操作 | 路径／位置 |
| --- | --- |
| add | `dvc/repo/add.py:190` → `_add` → `Stage.add_outs` → `dvc/output.py:1362 Output.add` |
| 构建对象 | `dvc_data/hashfile/build.py:378 build`、`:241 _build_tree` |
| 写入缓存 | `dvc_data/hashfile/transfer.py:175 transfer`、`db/__init__.py:74 HashFileDB.add` |
| 工作区检出 | `dvc_data/hashfile/checkout.py:358 checkout`，部分模式经过 `:95 _checkout_file` |
| 版本切换 | `dvc/repo/checkout.py:109 checkout` → 索引变化及底层链接／复制 |
| 链接选择 | `dvc_objects/fs/generic.py:267 _try_links`、`:52 _link` |
| 打开文件 | 静态核对 `dvc_objects/fs/local.py:130 open`；应用直接打开工作文件时不要求经过此 DVC 函数 |
| 清理 | `dvc/repo/gc.py:54 gc` → `dvc_data/hashfile/gc.py:12 gc` |

主线程调用记录足够定位候选改造点，但不是完整并发调用图或读写 trace。实际热度采集仍需区分应用访问、DVC 维护和校验访问。

## 保留与冷热标注规则

先固定保留版本集合 `R`，本例 `{v1, v2}`；再固定活跃集合 `A`，本例 `{v2}`，要求 `A` 包含于 `R`。沿引用关系保留目录和文件对象，不能只保留文件却删掉恢复所需目录。

- `active_refs`：活跃版本对对象的引用集合。
- `historical_refs`：`R - A` 对对象的引用集合。
- `shared`：是否被多个保留版本引用，不直接决定冷热。
- 观测：最近访问、窗口内读写次数／字节、顺序性、事件来源；当前未实现采集，不填造数值。

只有 `active_refs` 为空且 `historical_refs` 非空，才属于历史独占候选。本例是旧 alpha 和 v1 目录；beta、shared 仍被当前版本使用。身份不直接等于访问热度；切回 v1 时更新活跃引用，不改变对象 ID。

## 待补证据

- 复用官方场景采集应用与维护访问，生成标明采集层的事件。
- 接入统一空间池；当前没有活跃读取经过受控模拟布局的证据。
- 跑通现成 HDD 引擎后验证空间压力与布局影响（R07）。
- reflink 物理共享区段尚未验证，因此完整 R04 保持未勾选。
- 得到布局成本结果后完成方向结论与汇报（R08）。

## 官方资料入口

- <https://dvc.org/doc/user-guide/data-management/large-dataset-optimization>
- <https://dvc.org/doc/user-guide/project-structure/internal-files>
- <https://dvc.org/doc/command-reference/checkout>
- <https://dvc.org/doc/command-reference/gc>
- <https://github.com/treeverse/dvc/tree/3.67.1>
