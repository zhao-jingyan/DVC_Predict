# DiskSim 容器构建与验证

采用 CMU 发布的 DiskSim 4.0 原版，源包 SHA-256 为 `399938e521f43fb0cdbb289e041ea2fe24641aae7a38806109fbd411fd40ced6`。不用宿主 macOS 的编译结果，也不自己实现寻道、旋转或队列模型。

## 复现

启动可用的 Docker 引擎，然后在仓库根目录运行：

```bash
uv run python scripts/probe_disksim.py --output artifacts/runs/disksim-new
```

输出目录必须不存在。脚本构建镜像，记录实际镜像 ID，再用这个 ID 在无网络容器中运行上游验证。已有镜像可加 `--skip-build`；仍会核对实际架构并记录 ID。构建日志、完整软件包版本、编译器信息、每项用例的日志及统计都留在输出目录。

也可以直接运行 Docker：

```bash
docker build --platform linux/amd64 -t dvc-predict-disksim:4.0 docker/disksim
mkdir -p artifacts/runs/disksim-manual
docker run --rm --platform linux/amd64 --network none \
  --mount "type=bind,src=$PWD/artifacts/runs/disksim-manual,dst=/results" \
  dvc-predict-disksim:4.0
```

`disksim-manual` 必须为空。验证失败会返回非零退出码。不要直接把 `valid/runvalid` 的退出码当作通过证明：其中前面的命令失败后，脚本仍可能继续并以成功结束。

## 固定内容与兼容处理

- 基础镜像：Debian bullseye-slim，固定摘要，见 `docker/disksim/Dockerfile`。
- 软件包：固定 Debian 2025-05-01 快照，保留 GPG 签名和包校验；关闭快照过期时间检查。容器中必要的软件包按该快照降级，避免与较新的基础镜像依赖冲突。
- 编译：GCC、`-m32 -std=gnu89 -fcommon -Wl,--no-as-needed`，按上游要求串行构建。最后一个参数保留旧 Makefile 提前列出的数学库，避免现代链接器将其丢弃。
- 唯一额外头文件 `compat.h`：补充上游 `ddbg_trace.c` 调用、但发布的 `bitvector.h` 没有定义的 `bit_zero` 和 `bit_setall`，大小遵循上游 `BVSIZE`。不改机械模型。
- 执行：验证器检查引擎是 ELF32 i386，再显式通过 `qemu-i386` 执行。这样 Apple Silicon 和 Linux x86_64 都使用同一程序及 ABI，无需修改宿主的 binfmt 配置。

QEMU 和 Docker 的实际运行时间只反映仿真运行开销，不能解释为 HDD 延迟。研究使用的是 DiskSim 输出的模拟时间与统计。

## 验收规则

`validate.py` 逐项运行上游 `valid/runvalid` 中启用的 23 项用例；参数、轨迹和期望值沿用上游，不复制仿真算法。

1. 十项磁盘验证：检查 DiskSim、上游 `rms` 工具均成功退出，RMS 与上游近似值的绝对差不超过 `0.002`。
2. 十三项组件验证：响应时间平均值与上游近似值的误差不超过 `max(0.05ms, 期望值的 1%)`。
3. 超时、崩溃、缺少输出、无法解析或非有限数值均判失败。不能用部分通过替代全部通过。

这些容差是运行前设定的工程验收标准。源包固定，但不同编译器、数学库和随机数实现仍可能影响结果；若失败，保存实际值并定位，不临时放宽容差。

## 证据与边界

脚本输出 `summary.json`，含每项的期望值、实际值、容差和退出码，以及源包、引擎、验证脚本和软件包清单的校验和。完整输入随上游源包取得；原始统计保留在 `validation/`。

本次首次完整运行通过 22/23 项，十项机械磁盘验证全部通过。`synthsimpledisk` 的平均响应为 `13.711596ms`，上游脚本写的是约 `13.5ms`，超过预设 `0.135ms` 容差。完整验证因此返回失败；不能称为全部通过。

同一二进制重复运行，以及另行用 `-msse2 -mfpmath=sse` 重编译该用例，均得到 `13.711596ms`。输出中的设备平均服务时间为配置指定的 `9.5ms`，偏差出现在系统响应时间。上述诊断尚未解释偏差根因，不据此认定上游期望值错误，也不修改期望值或放宽容差。

这些验证不能证明本项目的 DVC 布局策略有效，也不能校准某台现代 HDD。公开 MSR 块轨迹的格式转换、DVC 对象到区段的映射和实际应用读取的采集仍需单独验证。U04 的完整验收仍保留未完成状态。
