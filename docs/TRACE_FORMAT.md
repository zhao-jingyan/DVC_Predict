# DVC 版本与应用逻辑读取轨迹

当前是 schema 1 的最小可验证采集格式。复用固定版本的官方 dvc-bench small 数据和原版 DVC，额外提供一个受控读取驱动。没有复制 DVC benchmark 框架或实现 HDD 时序算法。

## 复现

先按 `TRACE_REUSE.md` 拉取固定提交的 dvc-bench 并安装本项目锁定依赖。在该上游仓库中，用本项目虚拟环境的 Python 下载 small：

```bash
# 从本项目根目录运行；使用绝对 Python 路径，避免 uv 在上游项目另建环境。
PROJECT_PYTHON="$PWD/.venv/bin/python"
(cd artifacts/upstream/dvc-bench && "$PROJECT_PYTHON" -m dvc pull data/small/dataset.dvc)
uv run dvc-predict capture --output artifacts/runs/workload-new
uv run python scripts/verify_capture.py artifacts/runs/workload-new
uv run dvc-predict capture --scenario churn --output artifacts/runs/churn-new
uv run python scripts/verify_capture.py artifacts/runs/churn-new
uv run python scripts/probe_capacity.py artifacts/runs/churn-new
```

输出目录必须不存在。small 固定为 2226 个文件、93108255 字节、目录 ID `dd6db8e6668087827e32a45fd903c719.dir`，由真实 `dvc add` 再次校验。原始图像、逐请求记录、宿主绝对路径和缓存只保存在忽略的 `artifacts/`；提交运行摘要与校验和。

## 真实操作顺序

默认 `--scenario subset` 保留原来的恢复 smoke 场景：

1. 将官方 small 复制到隔离的 Git/DVC 项目，配置 hardlink，add 并提交 v1。
2. 按路径排序，完整扫描 v1，每次 `os.pread` 最多 64 KiB。
3. 从实验工作区删除排序后的 `files[::10]`，共 223 个文件，其余内容不变；真实 add 并提交 v2。上游数据集不受修改。
4. 完整扫描 v2，再通过 Git 与 DVC 恢复 v1、扫描并核对内容，最后恢复 v2。
5. 用种子 20261210 在 v2 做 256 次随机窗口读取：先均匀选择文件，再在文件内选择最多 4096 字节的窗口。不同请求之间没有人为设置时间局部性。

扫描为文件字节读取，不做图像解码或模型训练。这个负载用于确认版本、对象和读取能够关联，不声称代表训练服务或生产业务。包含上游的 Thumbs.db；不能把整个数据集字节数当作有效图像字节数。

`--scenario churn` 用于准备空间竞争实验：v1 预先排除完整输入排序后的 `files[1::10]`，v2 排除 `files[::10]`。实际删除 223 个文件、换入此前未进入 v1 的 223 个官方文件，产生新的数据对象，同时保留旧缓存。读取与恢复步骤相同，内容仍来自同一固定的官方 small。当前没有模型训练阶段或策略收益比较。

采集前逐文件核对完整输入与官方目录对象。上游仓库仍使用旧缓存布局，目录对象路径交由固定版本的 `Output.cache_path` 解析；不能把新建实验仓库的 `files/md5` 路径硬套到所有已有仓库。

## 公共字段

每行一个 JSON，公共字段为 `schema`、连续的 `seq`、`phase`、`kind`、`source` 和 `observed_ns`。最后一个字段是相对采集起点的宿主单调时间，表示记录观测到的时间。对象差分和维护命令在操作结束后记录，不提供内部对象分配或请求到达时间。

| kind | source | 已有字段与含义 |
| --- | --- | --- |
| phase.begin / phase.end | control | 阶段边界；结束时有 success，异常结束保留失败记录 |
| dataset.observed | validation | 校验后的完整官方输入目录 ID、文件数和字节数 |
| command.observed | maintenance | 原版命令、返回码、commands.json 索引；不是维护字节 I/O |
| objects.observed | validation | 真实快照中的引用、相邻快照新增／消失的对象；时间范围内的差分，不能解释为精确生命周期事件 |
| version.observed | validation | 当前版本、实际 Git 提交 ID、当时已知的保留版本引用和活跃引用；不包含未来版本信息 |
| read | application | 版本、路径、OID、字节 offset、requested_bytes、returned_bytes、返回内容的 SHA-256、host_elapsed_ns |

read 的 `layer` 固定为 `application_syscall_return`。每个事件对应实际调用 `os.pread` 的返回结果，使用同一文件描述符核对文件大小、设备号、inode 与缓存对象。短读按实际返回字节记录并继续；提前 EOF 保留零字节事件并失败。完整扫描另外核对 MD5 与 DVC OID。

本格式尚无 DVC 维护读写偏移、设备请求、迁移或空间释放事件。因此它是 B01 的初版，不能宣称完整 test bench 已完成。全文件哈希验证和快照扫描属于 validation，未逐次记录其读取偏移，不计入 application 热度。

## 身份与复核

`references.json` 保存最终 v2 活跃时每个对象的 active_refs、historical_refs 和 shared。保留目录对象；共享对象只要仍有活跃引用，就不能标为历史独占。身份没有附带人为热度值。历史切换时的引用集合保存在 version.observed 中，可按相同规则重新计算。

`verify_capture.py` 独立检查连续序号、阶段闭合、命令记录、版本切换顺序、读取范围、每条记录与实际缓存切片的 SHA-256，以及各阶段请求数、字节数、完整内容摘要。它还生成去掉宿主时间的规范化请求 SHA-256，供不同运行比较。

这仍然不是块 trace：页缓存、预读、请求合并、文件系统元数据和设备队列都没有被观察。宿主读取耗时不能直接作为 HDD 延迟。接入 DiskSim 时还需要可控对象布局、按区段拆分与扇区对齐，并明确队列、缓存和到达时间假设；不能把这次宿主时间直接重放成 HDD 到达时间。
