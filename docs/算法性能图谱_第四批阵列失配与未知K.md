# 第四批算法性能图谱：阵列失配、故障与未知信源数

> 图表文件仅保留在本地，不随 Git 仓库分发；GitHub 页面可能无法显示下方配图。生成脚本与数据要求见对应批次报告及实验索引。

日期：2026-11-30。评分v2。正式893个配置及独立种子42个配置均完成，合计225.95万次测角尝试；另有3万份纯噪声观测。冻结协议、平台掩码修复、逐项结果与异常证据见[第四批报告](milestones/ALGORITHM_ROUND4_20261130.md)。以下展示全部批准矩阵，不按效果挑选曲线。

本批最有代表性的结论：失配会改变MUSIC与Root-MUSIC的相对表现；近端射对位置误差更加敏感；故障模式会改变白噪声假设；少快拍时MDL/AIC可能选中样本秩；正确计数仍不保证定位成功。7,371项参考对照中44项在退化故障子空间下超差，保留失败和诊断，不能称为全部独立一致性通过。

本批保持M=16、d=0.5λ、每源功率1、噪声功率10^(−SNR/10)。传统谱基线固定0.1°网格，无插值、加密、平滑或额外对角加载。CNN保留已批准CUDA FP32推理，只有真K场景参加；不支持故障掩码的算法不放进“已知位置”对照。理想阵列CRB不作为失配场景的精度验收下界。

另列“计数器恰好给对物理K”子集的RMSE和成功率，并与同一观测的真K路径逐次对照。这个子集本身经过选择，不能直接与真K路径全样本指标混排。完全相干时另列理论信号秩1，避免把物理双源数与协方差中的信号秩混为一谈。

图的两类指标必须一起看：条件RMSE只包含最终输出数等于真实K的有效试验，成功率把数量错误和执行错误保留为失败。缺少有效样本时RMSE留空；不把缺失值画成零。误差轴采用symlog（线性阈值0.01°）或对数色标，概率范围固定0～100%。图中仅用↑/↓标记方向。

除B组外，概率区间为95% Wilson、RMSE区间为2,000次试验bootstrap；B组先重采样设备，再重采样设备内试验。区间是逐点区间，不能用于不加校正地挑选“全场景赢家”。同一观测的真K/MDL/AIC、故障知情开关属于配对对照，不增加独立样本量。原始计数、角度、错误、均值/中位耗时和配对差值均保存在本地统计文件。

## A：四类单独失配

每幅图按三组角度和三个SNR分成九个子图；横轴零点复用同一无误差条件。幅相和位置每次试验重抽，互耦为确定性复对称Toeplitz矩阵。误差之后不重新归一化功率，因此增益和互耦还可能改变实际接收功率。

近源、20 dB时，理想阵列MUSIC/Root-MUSIC RMSE为0.0500°/0.0143°，相位误差5°后变为0.0867°/0.2110°；独立种子复核0.0904°/0.2106°。排序发生反转，且两者成功率仍为100%，说明粗成功阈值会掩盖精度差异。位置误差0.025λ下，MUSIC在近正侧向仍100%成功，在[60.35,63.35]°降至46%；不把某一角度的优势推广成总体排名。

| 扫描 | 条件RMSE | 全源成功率 | 矢量图 |
|---|---|---|---|
| 增益 | [PNG](figures/algorithm_round4_20261130/A_gain_rmse.png) | [PNG](figures/algorithm_round4_20261130/A_gain_success.png) | [PDF](figures/algorithm_round4_20261130/A_gain_rmse.pdf) |
| 相位 | [PNG](figures/algorithm_round4_20261130/A_phase_rmse.png) | [PNG](figures/algorithm_round4_20261130/A_phase_success.png) | [PDF](figures/algorithm_round4_20261130/A_phase_rmse.pdf) |
| 位置 | [PNG](figures/algorithm_round4_20261130/A_position_rmse.png) | [PNG](figures/algorithm_round4_20261130/A_position_success.png) | [PDF](figures/algorithm_round4_20261130/A_position_rmse.pdf) |
| 互耦 | [PNG](figures/algorithm_round4_20261130/A_coupling_rmse.png) | [PNG](figures/algorithm_round4_20261130/A_coupling_success.png) | [PDF](figures/algorithm_round4_20261130/A_coupling_rmse.pdf) |

## B：固定硬件的设备间差异

每组20个独立硬件误差实现，各100次信号/噪声试验。2,000次观测不能当成2,000台独立设备。无误差对照也保留20个数据块，但不把它解释为硬件变异。图中点和区间按设备层级计算；不同误差类别之间不连线。

近源、20 dB、固定相位5°，MUSIC各设备RMSE范围0.0500～0.1449°，TLS为0.0237～0.3034°。MUSIC层级汇总0.0806°，95%区间[0.0646,0.0954]°；20台新设备复核0.1234°，[0.0947,0.1473]°。新设备与原设备的结果不必相同。全成功或全失败时bootstrap区间可退化，不代表真实概率严格等于1或0。

![固定硬件条件RMSE](figures/algorithm_round4_20261130/B_hardware_rmse.png)

[全源成功率](figures/algorithm_round4_20261130/B_hardware_success.png) · [RMSE PDF](figures/algorithm_round4_20261130/B_hardware_rmse.pdf)

## C：故障模式与是否知道故障位置

zero使信号和噪声一起置零；noise_only只去除信号，仍保留接收噪声。CBF/MVDR/MUSIC的“已知”曲线删除故障通道并使用原标称位置，绝不把剩余阵元压缩成另一条均匀线阵。Root-MUSIC、ESPRIT和当前CNN未声明支持掩码，其“已知”版本记为不适用，没有额外补偿算法。

近源、0 dB、4故障时，MUSIC在noise_only未知/已知位置的成功率为28.0%/93.6%。zero在本批真K、无加载/平滑条件下，CBF/MVDR/MUSIC已知与未知位置可以有相同峰位；原因是零块结构及MUSIC分母的角度无关常数项，详见报告，不解释成掩码不起作用。20 dB的noise_only未知位置MUSIC由正式500次全成功，变为复核2,000次中2次失败，RMSE从0.0755°增至0.3224°；尾部风险仍须保留。

| 故障模式 | 条件RMSE | 全源成功率 | 矢量图 |
|---|---|---|---|
| 输出置零 | [PNG](figures/algorithm_round4_20261130/C_zero_rmse.png) | [PNG](figures/algorithm_round4_20261130/C_zero_success.png) | [PDF](figures/algorithm_round4_20261130/C_zero_rmse.pdf) |
| 仅噪声 | [PNG](figures/algorithm_round4_20261130/C_noise_only_rmse.png) | [PNG](figures/algorithm_round4_20261130/C_noise_only_success.png) | [PDF](figures/algorithm_round4_20261130/C_noise_only_rmse.pdf) |

## D：理想阵列的未知K

每个物理场景分别运行真K、MDL、AIC三条流水线。计数正确率直接读取计数器输出，独立于最终角度数；不能使用现有最终输出数量指标替代。N=8/16为秩不足或临界压力条件，N≥32单列为常规样本条件。热图每行/列保留实际N和SNR，不把跨条件混合均值称为总体排名。

K2、10 dB、N8时两种计数器全选8；真K路径MUSIC成功率100%，未知K路径0%，独立种子复核重复该现象。K8/N8的计数“100%正确”必须与F组一起看：纯噪声同样全选8，不能据此认定可靠识别了八源。K8/N32/0 dB的复核中，MDL计数正确率99.65%，MUSIC流水线成功率仍仅30.85%。正式与复核合计89,862次计数正确的路径试验，与同观测真K估计逐次一致。

![MDL与AIC计数正确率](figures/algorithm_round4_20261130/D_counter.png)

| 真实K | 全源成功率（三条流水线） | 条件RMSE（三条流水线） |
|---|---|---|
| 1 | [PNG](figures/algorithm_round4_20261130/D_K1_success.png) | [PNG](figures/algorithm_round4_20261130/D_K1_rmse.png) |
| 2 | [PNG](figures/algorithm_round4_20261130/D_K2_success.png) | [PNG](figures/algorithm_round4_20261130/D_K2_rmse.png) |
| 4 | [PNG](figures/algorithm_round4_20261130/D_K4_success.png) | [PNG](figures/algorithm_round4_20261130/D_K4_rmse.png) |
| 8 | [PNG](figures/algorithm_round4_20261130/D_K8_success.png) | [PNG](figures/algorithm_round4_20261130/D_K8_rmse.png) |

## E：未知K与失配、相干性交叉

相位/位置/互耦在本模型中只影响信号流形，接收噪声在其后叠加，不能一概视为有色噪声。输出置零却同时改变噪声协方差；完全相干使信号秩低于物理源数。这些失效来源须分别解释，计数器没有自动增加平滑、白化或故障检测。

20 dB的相位5°、位置0.025λ、互耦0.5及noise_only2条件，MDL仍100%计数正确；zero2则全部选14，完全相干双源则全部选1。前者违反全阵列白噪声假设，后者是物理K与信号秩不同。44项独立公式超差全部位于zero2/K_count=14，原失败、异常观测和数值诊断全部保留。

![交叉场景计数正确率](figures/algorithm_round4_20261130/E_counter.png)

| 计数方式 | 全源成功率 | 条件RMSE |
|---|---|---|
| 真K | [PNG](figures/algorithm_round4_20261130/E_true_success.png) | [PNG](figures/algorithm_round4_20261130/E_true_rmse.png) |
| MDL | [PNG](figures/algorithm_round4_20261130/E_mdl_success.png) | [PNG](figures/algorithm_round4_20261130/E_mdl_rmse.png) |
| AIC | [PNG](figures/algorithm_round4_20261130/E_aic_success.png) | [PNG](figures/algorithm_round4_20261130/E_aic_rmse.png) |

## F：纯噪声误报

真实K=0，仅运行计数器，不构造不允许K=0的生产实验配置，也不调用测角算法。图示正确判零率，即1−误报率。不同噪声方差共享同一标准化噪声样本，以检查尺度变化及特征值地板的影响。

N8时MDL/AIC误报率均100%，所有输出为8；N16为0.35%/37.05%；N32、200、1000分别为0%/1%、0%/2.25%、0%/5.30%。三个方差尺度的逐次计数一致。图中展示判零正确率，方向为↑，与本段误报率互补。

![纯噪声计数](figures/algorithm_round4_20261130/F_noise.png)

## 证据与限制

正式数据和源码/模型哈希在runs/algorithm_round4_20261130/formal，独立种子在confirm；相应_stats目录保存逐条件指标、原始计数混淆直方图、设备层级区间、配对差值和全部失败索引；_audit目录保存矩阵、计数候选代价、公式对照和异常观测；_diagnostic目录保留数值诊断，不覆盖原超差判定。模型及原始实验数据不提交。

算法成本沿用现有Runner计时边界：传统算法在CPU，CNN在CUDA；估计计时包含相应CUDA同步，不含模型加载、预热、生成、前置MDL/AIC计数及保存。运行错误的调用没有有效计时，统计文件另列n_timed；均值和中位数针对有计时的返回调用，不能把省略错误调用当成加速。共享协方差缓存和算法执行顺序仍会影响耗时，不能据此宣称完成端到端或独立冷/热缓存的公平成本专题。

本批不涵盖混合多类误差、校准算法、未知K平滑变体、CNN重训练、实测数据和原论文全链条忠实性审计。完成本批意味着扩大已核验条件范围，不等于证明所有算法在所有输入下正确或精度达标。

工程验证最终为Python245项、前端19项通过，类型检查、API类型同步、lint与构建通过。31幅PNG及对应矢量PDF均经过文件与视觉检查。首次MATLAB启动器退出超时、单项复测通过及最终全套通过的记录一起保留，见第四批报告第9节。
