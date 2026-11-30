# 七算法双功率正式矩阵验证报告

> 图表文件仅保留在本地，不随 Git 仓库分发；GitHub 页面可能无法显示下方配图。生成脚本与数据要求见对应批次报告及实验索引。

**后续更新：排序配对方案已获批准并实施；本报告保留 v1 原记录，见 [v2 修订与重算报告](SCORING_V2_20261129.md)。**

日期：2026-11-29。基线提交：`8582842718ea127d20041fd1174ca59ab2f864fd`。工作分支：`audit/algorithm-validation-round1`。

## 1. 完成内容

需求方已批准首轮报告第 5 节矩阵。本批全部 70 条件完成，每条件 500 次、七个算法配置，共 35,000 份观测、245,000 次估计。两条件各 50 次的先导运行独立保存，不计入正式结果。

- 六种传统配置：CBF、MVDR、MUSIC、Root-MUSIC、LS-ESPRIT、TLS-ESPRIT；另含正式 CNN 插件。
- M=16、d=0.5λ、N=200、K=2、独立等功率信源、无误差；五组角度、七个 SNR、双功率协议，详见[性能图谱](../算法性能图谱_首批70条件.md)。
- 保留固定网格 0.1°、关闭细化；CNN 原 1°输出、原特征/解码，CUDA FP32，AMP/TF32 关闭，eval，batch=1。
- 完成原始记录哈希检查、490 行指标独立重算、105 组观测尺度核查、60 个高 SNR 最差传统算法样本的独立公式对照，以及 210 组跨功率匹配诊断。
- 三张完整矩阵图均已人工查看 PNG，检查轴、图例和边界；另提供矢量 PDF。

没有为了符合预期删除失败试验或修改算法。原论文全链条审计、快拍/相关性/失配等扩展矩阵未在本批完成。

## 2. 怎么验收

从 Arena 根目录运行。正式运行需已存在的 CNN 模型与插件；不下载权重、不改环境。当前冻结模型 SHA-256：`80c3a782c9100251bfb75a9fd6dd95ecf4baa6b3174ae4c1780ad0670d36f816`。

```powershell
$cnnPython = 'D:/00_Inbox/Anaconda/envs/cnn-arena/python.exe'
$analysisPython = 'D:/10_Projects/DOA_Estimation/.venvs/arena-gpu/Scripts/python.exe'
$cnnRoot = 'D:/10_Projects/DOA_Estimation/Projects/Narrow_Band_CNN'
# 重新计算请使用新的输出目录，避免与冻结环境或历史证据混淆。
& $cnnPython scripts/run_algorithm_matrix.py --cnn-root $cnnRoot --output runs/algorithm_matrix_reproduce
# 只核查本次已有结果及重建图表：
& $analysisPython scripts/summarize_algorithm_matrix.py --input runs/algorithm_matrix_20261129/formal --figures docs/figures/algorithm_matrix_20261129
& $cnnPython scripts/audit_matrix_observations.py --input runs/algorithm_matrix_20261129/formal
& $analysisPython scripts/audit_matching_ambiguity.py --input runs/algorithm_matrix_20261129/formal
& $analysisPython -m pytest -q
Set-Location frontend
npm test
```

预期：70 条件全部完成；490 行重算一致；scale_passed=true、outlier_reference_failures=0；匹配诊断返回 210 组、18 组配对变化。后者是保留的发现，不要求将其调成零。

本地证据目录 `runs/algorithm_matrix_20261129/`：

| 路径 | 内容 |
|---|---|
| pilot/ | 独立先导运行，种子 2026112950–2026112954 范围，未并入正式统计 |
| formal/protocol.json | 环境、种子、模型、生产源码与运行脚本哈希 |
| formal/results.json | 70 条件清单、文件哈希、状态及耗时 |
| formal/experiments/*/ | 请求配置、实际配置、标准结果、逐次真值/估计/错误/耗时、每 100 次检查点 |
| formal/metrics.csv、summary.json | 490 行指标与独立重算汇总 |
| formal/anomaly_index.json | 未达成功判据的全部试验索引 |
| formal/observation_audit.json、outlier_observations.npz | 缩放核查及 60 个最差样本的原始观测与对照 |
| formal/matching_ambiguity.json | 全部 210 组比较及并列匹配诊断 |
| formal/runner_source.py、cnn_arena_plugin.py、cnn_model.py | 与冻结哈希核对过的运行源码快照 |
| regression.xml | 本轮完整 pytest 的 JUnit 结果 |

原始数据与模型不进入 Git，提交报告、可复现脚本及小型图表。正常样本观测可由种子与冻结生成器重建，未将全部观测矩阵重复存储。

## 3. 测试结果

- 正式矩阵执行错误 0、数量错误 0，245,000 次均有效；精度失败照常保留。
- 490 行独立重算与正式指标一致，RMSE 容差 atol/rtol=1e−10、概率 1e−12；重算使用独立 SciPy 匹配及统计表达式。
- 105 组跨功率观测抽查全部通过，最大缩放绝对误差 2.23×10⁻¹⁵，容差 atol/rtol=1e−12。
- 60 个高 SNR 最差传统算法样本全部通过原有 1e−6°对照容差，最大角度差 2.04×10⁻¹⁰°；没有放宽容差。
- 全套 pytest：230 passed、0 failed，283.93 秒；含 GPU/MATLAB 既有测试，未筛除慢测试。两个警告分别为 Starlette/httpx 弃用提示与 JUnit record_property 格式兼容提示，详见 regression.xml。
- 前端既有回归：19 passed，0 failed。

正式运行环境为 Python 3.11.18、NumPy 2.2.6、PyTorch 2.7.1+cu128、CUDA 12.8、RTX 5060 Laptop GPU、驱动 591.94。预热、BLAS/PyTorch 各单线程，串行执行；单次估计计时包含 CUDA 同步，不含初始化、生成和保存。70 条件累计墙钟 549.78 秒；各算法各条件平均值及中位数范围见图谱，不声称硬件无关效率排序。

重要数值：20 dB、±10°，CNN 默认协议 RMSE 14.8492°/成功率 0%，训练尺度协议 0°/100%；MUSIC 网格真值误差 0°、半网格偏移误差 0.05°。±85°默认协议下各方法仍严重失效，失败与异常均保留。

## 4. 与设计文档的偏离

无生产算法、生产指标或正式设计文档变更。新增研究脚本、证据分析和报告；独立参考公式是验证工具，不注册为竞技场基线。扩展研究没有改变既有项目验收门限。

匹配诊断另外计算排序配对 RMSE，仅用于定位并列解敏感性，不替换正式指标与图表。正式统计仍按当前规范执行。

## 5. 需要需求方决定的问题

**新增待审核：RMSE 配对规则的并列解处理。** 当前先最小化绝对误差总和，再计算平方误差；L1 并列最优配对可以产生不同 RMSE。210 组传统配置对照中 18 组发生配对变化。±85°、20 dB 的 Root-MUSIC 角度集合最大差仅 9.10×10⁻¹⁰°，22 次配对变化导致 RMSE 58.6294° 与 58.5741°；排序配对诊断两组均约 58.3042°。

可选方案：保留 L1 并明确确定性次级规则；或针对 RMSE 定义最小平方误差配对，并明确成功率/分辨概率是否共享此配对。建议先补充独立指标规范审查与反例测试，再提出版本化修订，不直接改分数。本次不实施，旧分数及完整证据保留。

下一批的置信区间、随机角域、快拍/相关性/失配矩阵仍需冻结协议。此次批准矩阵已经全部执行，无待批准的本批运行项。

## 6. 已知问题与建议

- 公式对照通过支持实现一致性，不能代替原始论文忠实性完整审计或独立生成器全覆盖。
- 固定网格真值的零误差不可用作连续参数估计整体优越性的证据；图谱保留零值和离网格组。
- CNN 有功率尺度敏感、离网格大误差及近端射局限；没有重新训练或优化。
- ±85°场景的半间隔判据允许很大误差，CNN 可出现分辨概率 100% 而成功率 0%；不能孤立解读分辨概率。
- Root-MUSIC 注释相位符号问题及原有 CPU/CUDA 1/895 logit 超容差证据保持原状；本轮不扩大修改范围。
- 本批不新增云端运行，不涉及 AutoDL 关闭操作，也不声称完成全部科研验证维度。

提交前检查记录：首次钩子检查发现旧版 Ruff 的 UP038 联合类型写法及文档行尾问题，已按要求修正并复检。运行脚本提交版本仅有等价类型判断/格式整理；实际执行源码快照及哈希保持不变。
