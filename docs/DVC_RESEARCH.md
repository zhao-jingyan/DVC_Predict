# DVC 调研报告

记录日期：2026-12-10。当前完成固定版本的最小真实工作流、文件身份与对象变化观测、源码调用定位，并采集官方 small 上受控应用的逻辑读取。DiskSim 已在 Docker 中构建并运行上游验证，22/23 项通过，完整验收仍未通过。尚未完成维护字节 I/O 采集、空间竞争验证或 DVC 工作负载的 HDD 仿真，不报告性能收益。

## 环境与复现

| 项目 | 已验证记录 |
| --- | --- |
| Python / Git | 3.11.14 / 2.51.0 |
| DVC | 3.67.1；源码标签对应提交 `356dfa03278058b02df42124f243c2c345329dae` |
| 关键依赖 | dvc-data 3.18.3、dvc-objects 5.3.1、fsspec 2026.9.0、scmrepo 3.6.2、PyYAML 6.0.4 |
| 操作系统 | macOS 27.2.1、ARM64 |
| 文件系统／设备 | APFS、内置 SSD；设备块大小 4096 字节，文件系统分配单元大小未自动取得 |
| 主实验候选链接模式 | hardlink：本机已确认工作文件与缓存对象具有相同设备号与 inode |
| 负载来源 | 官方 dvc-bench；tiny 的 6 项 add/checkout 原版测试通过，small 用于受控应用读取与版本恢复 |
| 采集层 | DVC 函数与链接探针、文件身份和设备映射、受控应用 pread 返回记录；不是块设备请求 |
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

本次新建仓库的 `.dvc` 目录 ID 指向 `.dvc/cache/files/md5/<前两位>/<其余字符>.dir`。目录对象是包含文件相对路径及内容 ID 的 JSON；文件对象采用同样的两级哈希路径，不带 `.dir`。脚本实际解析目录内容并核对对象哈希。上游 benchmark 的旧元数据仍使用旧缓存布局，由 `Output.cache_path` 解析，不能把新仓库路径泛化到所有 DVC 仓库。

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
| copy | 不同 inode、工作文件可写；恢复时从缓存到工作目录临时文件的 reflink 调用成功 | APFS 映射显示工作文件与缓存共享同一设备字节范围 |
| hardlink | 相同设备号和 inode、链接数为 2，工作文件只读 | 文件身份层面，工作目录和缓存引用同一对象 |
| symlink | 工作文件为符号链接，指向缓存哈希路径，跟随后的身份一致 | 文件访问解析到缓存对象；迁移要考虑路径引用 |
| reflink | 不同 inode、工作文件可写，reflink 调用成功 | APFS 映射显示工作文件与缓存共享同一设备字节范围 |

区段证据：对真实 DVC 最终版本中的 12 对工作文件和缓存文件，使用 macOS `F_LOG2PHYS_EXT` 查询文件偏移到设备字节偏移的映射；每对查询前后映射稳定，内容 MD5 与 DVC 对象 ID 一致。四种配置下，工作路径与缓存路径报告的映射范围均相同。hardlink 共享 inode；symlink 打开后直接落到缓存路径；copy/reflink 是不同 inode 但映射范围相同。独立克隆对照也观察到：写入 clone 后源文件 hash 和映射不变，clone 的映射偏移变化，符合写时复制。

源码解释：`dvc_objects/fs/utils.py:154 copyfile` 优先尝试 `system.reflink`；Darwin 的 `dvc_objects/fs/system.py:86 reflink` 调用 `clonefile`。因此本次 APFS 上，配置为 `copy` 也观察到共享的区段映射，cache.type 的名字不保证底层分配方式。原始逐文件映射与对照位于忽略的运行目录；简表和原始记录校验和见 `research/dvc_extent_observations.json`。

边界：`F_LOG2PHYS_EXT` 提供文件系统报告的设备字节映射，不是 SSD NAND 芯片上的物理地址，也不是块层读取 trace。探针为计算 MD5 读取了文件，但该读取可能命中页缓存，不标成应用访问热度。不能据此计算磁头移动，或把 SSD 访问当 HDD 测量。实际读取的文件描述符通过 `F_GETPATH` 核对：hardlink/copy/reflink 打开工作文件路径，symlink 解析到缓存对象路径。

在 macOS 上复现区段核对（`research-new` 应先由上面的 DVC 调研命令生成）：

```bash
uv run dvc-predict extents --run artifacts/runs/research-new --output artifacts/runs/extents-new
```

API 与结构布局核对本机 SDK 的 `sys/fcntl.h`：`F_GETPATH=50`、`F_LOG2PHYS_EXT=65`，`log2phys` 使用 `pack(4)`，输入为文件偏移和查询长度，输出为设备偏移和连续长度。探针只查询本次隔离实验的文件，克隆写入对照另建文件，不修改已有 DVC 缓存或版本。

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

主线程调用记录足够定位候选改造点，但不是完整并发调用图或读写 trace。新增应用驱动把 pread 与对象 ID 关联，维护命令和校验快照另行分类；DVC 维护字节 I/O 仍未采集。

## 保留与冷热标注规则

先固定保留版本集合 `R`，本例 `{v1, v2}`；再固定活跃集合 `A`，本例 `{v2}`，要求 `A` 包含于 `R`。沿引用关系保留目录和文件对象，不能只保留文件却删掉恢复所需目录。

- `active_refs`：活跃版本对对象的引用集合。
- `historical_refs`：`R - A` 对对象的引用集合。
- `shared`：是否被多个保留版本引用，不直接决定冷热。
- 观测：最近访问、窗口内读写次数／字节、顺序性、事件来源；现已采集受控应用读取的偏移与字节数，维护字节 I/O 和设备访问未采集。

只有 `active_refs` 为空且 `historical_refs` 非空，才属于历史独占候选。本例是旧 alpha 和 v1 目录；beta、shared 仍被当前版本使用。身份不直接等于访问热度；切回 v1 时更新活跃引用，不改变对象 ID。

## 官方 small 上的应用读取

tiny 的 14 个文件中，约 98% 的字节来自两个 Thumbs.db，不适合直接代表图像读取的布局收益。因此保留 tiny 做上游机制验证，新增官方 small 做受控读取：2226 个文件、93108255 字节，真实 add 后的目录 ID 与上游完全一致。

v2 固定删去排序后每十个中的首个文件，共 223 个；当前剩余 2003 个文件、85694562 字节。保留 v1 和 v2 的对象共 2228 个，其中 2003 个被两版共享，224 个仅供历史版本使用（含旧目录对象）。切回 v1 后，它的完整扫描内容摘要与初始 v1 相同，再切回 v2 内容也正确。

两次独立运行各采集 8112 次应用 pread，实际返回共 272955369 字节。独立核验逐请求比较缓存切片及内容摘要，去掉宿主时间的请求序列 SHA-256 均为 `5bf16376781ff16163246605cabcecd187c50896869a635fcc1122003947ae2a`。摘要见 `research/workload_observations.json`，流程、事件字段与命令见 [轨迹格式](TRACE_FORMAT.md)。

这是一条可重复的受控扫描／随机窗口负载，不是生产 ML trace。它未经过可控布局，没有绕过页缓存，不能由宿主耗时推导 HDD 性能；DVC 保存与恢复目前只记录命令和对象差分，不能计算完整维护成本。

该 subset 场景新增数据对象为零，不适合直接测试新数据分配竞争。已补 churn 场景：保留历史并换入 223 个官方文件，实际新增 7474745 字节数据，1780 个数据对象跨版本共享；两次请求序列一致。按 4096 字节模型单元计算，同时保留两版需计费 97935360 字节；相同空闲总量下，连续空间和单元小洞对新增数据的区段需求可分别为 223 和 1938。这里只是容量与形状的理论边界，未得到 HDD 性能结果。详见 [空间场景核对](CAPACITY_GATE.md)。

## 待补证据

- 已采集官方 small 上的受控应用逻辑读取；继续补 DVC 维护字节 I/O，不能只计应用收益。
- 接入统一空间池；当前没有活跃读取经过受控模拟布局的证据。
- 跑通现成 HDD 引擎后验证空间压力与布局影响（R07）。
- 已完成本机 APFS 场景中四种配置的设备区段核对，R04 勾选；结果不外推到其他文件系统或 HDD。
- 得到布局成本结果后完成方向结论与汇报（R08）。

## 官方资料入口

- <https://dvc.org/doc/user-guide/data-management/large-dataset-optimization>
- <https://dvc.org/doc/user-guide/project-structure/internal-files>
- <https://dvc.org/doc/command-reference/checkout>
- <https://dvc.org/doc/command-reference/gc>
- <https://github.com/treeverse/dvc/tree/3.67.1>
