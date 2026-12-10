# 公开轨迹与现成工具调研

核对日期：2026-12-10。目标是在没有 HDD 的条件下，优先复用公开数据、DVC 官方测试和已有 HDD 仿真器。这里只把实际访问、下载或运行过的项目标成已验证。

## 当前结论

公开的存储 I/O trace 确实存在。MSR Cambridge、Alibaba Block Traces 等可以提供真实请求，但不直接提供本项目需要的 DVC 版本、对象哈希及历史保留关系。目前检查的 DVC 官方文档、源码测试和 benchmark 仓库中，未找到可以直接下载、同时包含上述语义和设备请求的完整 trace 数据集；这不等于证明全网不存在。

因此采用两条证据链：

1. 复用官方 `dvc.testing.benchmarks` 与 `dvc-bench` 数据，补充必要的对象清单、版本引用和访问观测。用于回答 DVC 语义和版本特征是否有效。
2. 复用公开块轨迹，验证格式适配和通用请求行为。用于额外的 I/O 对照，不给其中的块地址编造 DVC 版本身份。

HDD 成本优先接入 DiskSim。当前本机尚未编译运行成功，不能写成已具备模拟结果。先解决上游运行环境，不平行开发一套寻道、旋转和队列仿真器。

## 数据与负载候选

| 资源 | 实际包含什么 | 可复用部分 | 缺少什么／限制 | 本次验证状态 |
| --- | --- | --- | --- | --- |
| DVC 官方 `dvc-bench` / `dvc.testing.benchmarks` | 数据集元数据、命令测试、多阶段操作场景 | 原版 add、checkout 基准及 tiny 数据集 | 不是预先采好的块轨迹；训练读取负载和对象观测还需补充 | 固定提交，拉取 tiny，原版 6 项测试通过、无跳过 |
| MSR Cambridge 原始 CSV | 时间、主机、逻辑卷、读写、字节偏移、长度、原始响应时间 | 真实块请求序列、顺序性、读写比例 | 无文件和 DVC 对象身份；来自逻辑卷，不等于单个 HDD 的物理请求 | 从公开镜像 Range 下载 1 MiB，解出首个 gzip 前缀中的 9,237 条完整记录 |
| Alibaba Block Traces | 云块存储请求；2020 格式含设备、操作、偏移、长度、时间，2023 数据集另有格式说明 | 不同规模与访问模式的外部对照 | 大规模、无 DVC 语义；必须按具体版本解释单位，不能混用格式 | 核对发布者 README，未下载数据 |
| CloudPhysics | 虚拟磁盘层的 vSCSI 请求 | 外部虚拟磁盘负载对照 | 采样及虚拟化边界需保留；没有 DVC 引用关系 | 核对收集目录及原论文入口，未下载数据 |
| CacheMon 汇总的缓存格式 | 来自多来源的标准化缓存访问序列及教程 | 后续若研究缓存命中率，可复用 libCacheSim | 标准化后可能缺少原始偏移、读写等字段，不能自动拿来研究 HDD 布局 | 已读目录；本项目优先采用保留原始字段的 MSR 文本归档 |

MSR 原始论文描述的是 2007 年采集的生产服务器逻辑卷轨迹。不能拿它原有的 `ResponseTime` 直接校准一块模拟 HDD，也不能把它称为 DVC 工作负载。改变布局后的延迟必须由同一仿真配置重新计算。

## 实际下载与可复现记录

固定上游版本及数据入口见 [`research/upstream.json`](../research/upstream.json)，可提交的本次摘要见 [`research/reuse_probe.json`](../research/reuse_probe.json)。

```bash
uv sync --locked
uv run python scripts/probe_reuse.py --output artifacts/runs/reuse-new
```

输出目录必须不存在，以免覆盖证据。脚本优先使用 `artifacts/upstream/dvc-bench`；不存在时按固定 SHA 拉取，并校验 HEAD。它调用上游原版测试，不复制测试实现。

tiny 数据集：14 个数据文件、17,637,746 字节，目录对象 ID 为 `869bcff825707be457fd806573a61b52.dir`。测试关闭 benchmark 计时，只验证流程；SSD 上得到的执行时间不是 HDD 结果。

MSR 验证从第三方公开镜像取得，不代表原始发布站授权变更。SNIA IOTTA 原站此次访问遇到浏览器验证页，因此没有宣称从原站完成下载。首个 tar 归档约 3.28 GB，本次只请求前 1 MiB，没有下载整个归档。前缀 SHA-256 已固定，但未下载完整 `hm_0.csv.gz`，所以尚未核对归档内提供的完整文件 MD5。9,237 条记录只是格式探测样本，不用于正式性能结论。

归档内的 `DISCLAIMER.txt` 带有版权及复制限制，公开可下载不等于采用开源许可证。原始 trace、数据文件和不完整归档只存于被忽略的 `artifacts/`，不随代码重新分发。正式使用前按发布者条款核对引用与使用范围。

## 工具选择与边界

| 工具 | 本项目中的用途 | 决策 |
| --- | --- | --- |
| DVC 官方 pytest fixtures / benchmarks | 仓库初始化、命令场景、已有数据、基准框架 | 已复用，避免自建同类 benchmark 框架 |
| DVC `--cprofile-dump` / Python 调用观测 | 确定操作经过哪些源码函数 | 优先现有 profiler；小探针只补项目所需的对象与链接证据，不把函数调用当设备 I/O |
| DiskSim 4.0 | HDD 几何、寻道、旋转、缓存、调度和请求重放 | 首选候选；尚待完成兼容构建和上游 validation |
| fio | 读取或重放 I/O、以后做实盘负载 | 可用于后续实测，不把在 SSD 上运行 fio 说成模拟 HDD 机械成本 |
| blktrace / blkparse、bcc / eBPF | Linux 上的块请求、文件访问采集 | 等 Linux 采集环境确定后选用，不在当前 macOS 上伪造块事件 |
| libCacheSim | 缓存策略与命中率分析 | 需要缓存实验时再接入，不能替代 HDD 几何和对象布局模型 |

### DiskSim 的实际尝试

已下载 CMU 4.0 原始包，并检查 WD 64 位修订、CMake fork；版本均记录在上游清单。本机 macOS ARM64 + Apple Clang 的原始 `make` 在 `libddbg/ddbg_trace.c` 的 `bit_zero`、`bit_setall` 未声明处失败。CMake fork 完成配置，但编译还遇到缺失的 `libs/diskmodel/modules` 目录及上述声明问题。

原始日志留在 `artifacts/upstream/disksim-cmu-build.log`、`disksim-build.log`、`disksim-cmake-build.log`。本机 Docker 命令存在，但 daemon 未运行；此次未启动 Docker、安装系统组件或修改上游源码。

下一步先尝试有现成兼容补丁的版本或固定 Linux 构建环境，运行上游 `valid/runvalid` 后再接受该引擎。如果需要少量兼容补丁，单独记录补丁与验证；不因本机编译失败就宣称 DiskSim 不可用，更不立即重写其功能。

### 后续适配必须保留的信息

- MSR 时间采用 FILETIME 单位；先按每条独立逻辑卷归一化，不混合多个设备的地址空间。
- 原始偏移、长度单位是字节；输出给 DiskSim 前按其实际输入格式核对扇区单位与读写标志。
- 不用取模压缩地址来迁就较小磁盘模型；应选择容纳地址范围的模型或明确划分合法子轨迹。
- 对象分配实验需要对象及生命周期。公开块轨迹本身无法恢复这类信息，只用于它确实包含的信息层次。
- 先分别复现原始请求和上游自带验证结果，再接入我们自己的布局策略。

## 哪些代码确实需要自己写

只补上游没有直接提供的部分：DVC 对象与版本信息关联、对象到模拟区段的布局策略、输入输出适配、策略比较与结果整理。机制验证的三个小文件只是用于核对共享与恢复，不承担正式负载代表性。

暂不自写 HDD 引擎、通用 I/O 重放器、缓存模拟框架或完整文件系统。预测部分也先采用现有轻量模型库，等简单规则和数据链路跑通后再选型。

## 资料入口与检索范围

本次查阅 DVC 文档与固定版本源码、官方 benchmark 仓库、SNIA 入口、MSR 原始论文与归档 README、Alibaba 发布者仓库、CacheMon 数据目录，以及 CMU DiskSim 手册和上述 forks。使用过的检索词包括 `DVC I/O traces dataset`、`DVC workload traces`、`MSR Cambridge traces`、`DiskSim macOS`、`DiskSim Docker`。未对所有论文和全网仓库做穷尽检索。

- DVC 官方 benchmark：<https://github.com/treeverse/dvc-bench>
- DVC 3.67.1 测试与负载：<https://github.com/treeverse/dvc/tree/3.67.1/dvc/testing>
- MSR 原始论文，FAST 2008：<https://www.usenix.org/legacy/event/fast08/tech/full_papers/narayanan/narayanan.pdf>
- MSR / CloudPhysics 等目录与下载入口：<https://github.com/cacheMon/cache_dataset>
- Alibaba 发布者数据与格式：<https://github.com/alibaba/block-traces>
- CloudPhysics 原始论文，FAST 2015：<https://www.usenix.org/system/files/conference/fast15/fast15-paper-waldspurger.pdf>
- DiskSim 官方发布与手册：<https://www.pdl.cmu.edu/DiskSim/>
- WD 修订：<https://github.com/westerndigitalcorporation/DiskSim>
- CMake fork：<https://github.com/lccasagrande/DiskSim>
- fio 官方重放文档：<https://fio.readthedocs.io/en/latest/fio_doc.html#i-o-replay>
- libCacheSim：<https://github.com/1a1a11a/libCacheSim>
