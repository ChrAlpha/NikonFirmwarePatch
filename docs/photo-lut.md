# 照片 LUT / Photo LUT

[简体中文](#简体中文) · [English](#english)

**开发版功能，尚未通过实机验收。** Development feature without physical-camera acceptance.

## 简体中文

照片 LUT 用 3D LUT 给 JPEG 加上风格。它是叠加在 v0.5.1 四个功能组之上的第五组 `photo-lut`，可与任意组同时选择；不选它时，构建出的固件与上游 v0.5.1 逐字节相同。每个风格声明其 LUT 制作时针对的输入基准：

- **`nikon-sdr`**（默认）：LUT 作用于相机已渲染的照片，即 JPEG 在当前优化校准（Picture Control）之后、所选色彩空间中的 8 位 Y'CbCr 值。实时取景和 JPEG 使用同一风格。
- **Log 基准**（N-Log、S-Log3、Log3G10、F-Log2、LogC3、LogC4 或 V-Log，各带其色域）：照片和照片模式的实时取景由相机自身的 Log 处理链显影，所用参数表在电脑上针对该风格拟合，再由一个小的残差网格完成 JPEG 和实时取景画面。见 [Log 风格](#log-风格)。

**NEF 原始数据不变。**

### 风格库文件

风格库是一个可携带文件 `Z8LUTLIB.BIN`，与固件分开管理，最多 8 个风格：

- 前段是相机读取的运行数据（格式 `Z8LUT004`，总计不超过 2 MiB）：每个风格的输入基准、渲染方式（`cpu-3d` 或 `isp+residual`）、Log 风格的显影参数表（相机原生格式）及其网格（17/33/65 点）；
- 后段保存每个风格原始 `.cube` 的完整字节，Log 风格另含拟合设置与报告，只供电脑端使用。

每个风格有一个**变换标识**：对相机实际应用的全部内容（语义、基准、参数表和网格）计算的 SHA-256。改名、调整顺序都不改变它；内容不同则标识不同。旧格式 `Z8LUT003` 的库按 `nikon-sdr` 风格读入，标识不变，下一次修改或 `library card` 时保存为 `Z8LUT004`。风格名为 1–63 字节 UTF-8（可用中文），不能含控制字符或首尾空格。

```sh
python photo_lut.py library create looks.bin                        # 空库
python photo_lut.py library add looks.bin film.cube --name "胶片 A"   # 可选 --grid 17|33|65、--position N
python photo_lut.py library add looks.bin provia.cube --basis f-log2/f-gamut-c   # Log 风格（见下文）
python photo_lut.py library list looks.bin                          # 顺序、名称、标识、来源
python photo_lut.py library rename looks.bin "胶片 A" "胶片 B"
python photo_lut.py library move looks.bin "胶片 B" 1
python photo_lut.py library remove looks.bin 2                      # 可删到空库
python photo_lut.py library export looks.bin 1 原始.cube --source    # 与导入时逐字节相同
python photo_lut.py library export looks.bin 1 运行.cube --runtime   # nikon-sdr：相机实际应用的重采样网格
python photo_lut.py library verify looks.bin                        # 从原始 .cube 重新推导或重新测量并核对（较慢）
```

每次修改都先完整写入并读回临时文件，再替换原文件；输入错误时原文件保持不变。

**菜单显示。** 相机菜单以“序号. 名称”显示风格，长名称被截断时可按序号区分。尼康菜单字体只含相机自身菜单用到的字，一个标签只能用一种字体；固件先用当前界面语言的菜单字体，缺字时依次改用英文、简体中文、繁体中文、日文、韩文菜单字体中能完整显示该标签的一种。`library add`、`list`、`card` 会提示这些字体都缺少的字（例如“冬”“季”），这类字可能显示为方框；名称本身仍完整保存在库、导出文件和照片元数据中，需要时可改用能显示的名称。

**输入基准。** `--basis` 声明 LUT 期望的输入：

| `--basis` | Log 编码 / 色域 |
|---|---|
| `nikon-sdr`（默认） | 相机渲染后的 SDR JPEG 值 |
| `n-log/bt2020` | N-Log / ITU-R BT.2020 |
| `s-log3/s-gamut3.cine` | S-Log3 / S-Gamut3.Cine |
| `log3g10/redwidegamutrgb` | Log3G10 / REDWideGamutRGB |
| `f-log2/f-gamut-c` | F-Log2 / F-Gamut C |
| `arri-logc3/awg3` | ARRI LogC3 / ARRI Wide Gamut 3 |
| `arri-logc4/awg4` | ARRI LogC4 / ARRI Wide Gamut 4 |
| `v-log/v-gamut` | V-Log / V-Gamut |

也可用简称（`--basis s-log3`）。未指定 `--basis` 时，看起来为其他输入制作的 cube 会被拒绝：文件名、TITLE 或注释中出现 Log 编码或色域名（V-Log、N-Log、S-Log3、LogC、F-Log2、RWG 等）、HLG、PQ、BT.2100/2020，或带 `#LUMIXPHOTOSTYLE`（松下注释，缺省即 V-Log），或 DOMAIN 超出 0..1。提示会说明发现了什么：请声明基准；若 LUT 确为相机渲染 SDR 制作，加 `--accept-input-basis`（原因记录在库中）。声明 Log 基准时，cube 自身文字不得与之矛盾：写明另一种 Log 编码、HLG/PQ、S-Log2/F-Log 或松下照片风格的 cube 会被拒绝；Rec.709 等输出名称不影响。不支持 `.vlt` 文件，也不支持尼康 NP3 或其他相机的照片风格。

### Log 风格

Log LUT 需要场景参考的 Log 输入，渲染后的 8 位 SDR JPEG 无法提供。对 Log 基准的风格，相机改为用自身的 N-Log 处理链（M1 矩阵、RGB 色调曲线、NLG、M2 矩阵和 32 节点 Cpxs 色相环）显影照片，所用的是**在电脑上针对该风格拟合的参数表**，再对 8 位 JPEG 输入应用一个接近恒等的**残差网格**，修正这些环节表达不了的部分。

```sh
python -m pip install -r requirements-photo-lut-log.txt              # numpy、scipy、colour-science：仅编译需要
python photo_lut.py library add looks.bin provia.cube --basis f-log2/f-gamut-c
python photo_lut.py library add looks.bin teal.cube --basis arri-logc3 --grid 65 --grey 400 --smoothness 3
```

编译约需一分钟，并输出**拟合报告**，报告也保存在库中、由 `library list` 显示：

- **dE00 p50/p95/p99，仅 ISP**：只用拟合参数表、不加残差时的 JPEG；
- **dE00 p50/p95/p99，ISP + 残差**：最终 JPEG 路径，经过 8 位 Y'CbCr 和相机的整数运算；
- **残差斜率 p50/p99**：照片实际落入区域中，残差输出变化与 8 位输入变化之比（1 = 恒等；越大越可能出现色带）；
- **渐变最大台阶（仅 ISP / 加残差）**：平滑渐变（按档和按整数曲线单位取样的中性灰阶、天空、肤色、高饱和色相环）上，8 位输入每变一级时输出的最大 dE00 跳变；仅 ISP 时就是相机自身的 8 位台阶；
- **参数表比风格陡出的最大值**：同一组渐变上，相邻样本之间参数表输出（8 位交接之前）的 dE00 跳变超出风格自身跳变的最大量；
- 可达网格节点比例（`--isp-only` 时不构建残差，不测量）、Cpxs 色相环色度映射的最小行列式（逐段精确计算，大于 0 即不折叠颜色）、M1/M2 条件数。

误差在 15,000 个留出的场景颜色上测量（灰点附近 −7…+3.5 EV、自然饱和度、BT.2020 色相），参照为对场景精确 Log 编码后应用该 LUT 的结果。编译器在相机的 229 节点曲线网格上为 R、G、B 各拟合一条有界单调曲线（只在风格需要分通道色调时才彼此分开：通道增益与 M2 的列几乎可以互换，为此加有通道差惩罚），保持色相环可逆（行列式下限、节点间平滑 `--smoothness`，默认 3）并控制矩阵条件数；**先把各表量化到固件整数格式**，量化后的表须满足硬性限制（色相环色度映射处处不折叠且只绕灰轴一圈、矩阵条件良好、任何平滑渐变上相邻样本间都不比风格自身陡出 1 dE00 以上），否则拒绝编译；再在每个网格节点对量化后的模型求逆，得到残差。只有当残差在独立的验证样本上（经相机 8 位 JPEG 路径）同时降低 dE00 p50、p95、p99，且不让任何平滑渐变的最大台阶比仅 ISP 时高出 1 dE00 以上，才保留残差；否则或使用 `--isp-only` 时改为恒等网格，相机跳过 CPU 处理。

两个真实 cube 的实测结果（33 点或 65 点残差网格结果相同）：

| Cube（基准） | 仅 ISP p50/p95/p99 | 渐变最大台阶 | 残差 |
|---|---|---|---|
| 富士 F-Log2 C → Provia（`f-log2/f-gamut-c`） | 1.11 / 3.07 / 4.77 | 1.80 | 不保留（33 点候选）：可降到 0.41 / 1.50 / 3.23，但最大台阶升到 3.66 |
| ARRI LogC3 → Film Teal & Orange（`arri-logc3/awg3`） | 0.80 / 3.14 / 4.67 | 1.80 | 不保留（33 点候选）：p99 变差，最大台阶升到 4.00 |

两个风格的 JPEG 都只由参数表生成，相机不经过 CPU。Teal & Orange 阴影偏青、高光偏暖，中性色上的这种分色只能由分通道曲线表达：三条曲线相同时，仅 ISP 为 1.29 / 5.04 / 8.53。仅 8 位 Y'CbCr 交接本身就带来约 0.2 dE00 的中位误差；其余尾部来自被拟合环节折叠或截断的颜色，任何残差都无法再把它们分开。

**相机如何使用参数表。** M1 基础矩阵由相机与机身自身的矩阵和增益合成，方式与 Log 视频模式完全相同；编译器由本项目 Log 功能已校准的 S-Log3 基础矩阵推导（M1 输入 → S-Gamut3.Cine，再 S-Gamut3.Cine → 风格色域），因此每台机身使用自己的校准。18% 灰放在原厂 N-Log 曲线编码 0.18 的位置（`--grey 400` 曲线单位，也是 S-Log3 校准点）；数值越大画面越亮。照片显影把三条 RGB 曲线分别复制到相机的三个 R2yLut1 通道（原厂 N-Log 的三条曲线相同），NLG 跟随绿色曲线。

**哪些改变，哪些不变。**

- 拍摄时的照片显影使用这些参数表。JPEG 再应用残差；**NEF 内嵌预览带有拟合风格但不含残差**（二者来自同一次显影），NEF 原始数据保持原样。SDR HEIF 同样来自这次显影，带有拟合风格而不含残差，也不写照片 LUT 元数据（见[与其他功能组](#与其他功能组)）。
- **照片模式的实时取景**（EVF、液晶屏和 HDMI 输出）也用同一套参数表：相机每次更新取景参数时（约每帧一次），这两次参数构建同样走原厂 N-Log 处理链并使用该风格的参数表。经 CPU 预览路径显示的画面（即 `nikon-sdr` 风格在取景中生效的同一路径，同一 65×65 色度缓存，开销相同）另外应用同一残差网格，使取景接近 JPEG；只有连续两次取景参数构建都已使用该风格的参数表后才开始应用，避免残差落到仍按原参数显影的画面上。残差为恒等时不经过 CPU。不经过该路径的输出只带参数表部分，精度见上表“仅 ISP”一栏。
- 录像模式、回放、菜单以及 `nikon-sdr` 风格或“关闭”时，取景保持原厂行为；录像模式下 Log 功能组的 N-Log、S-Log3、Log3G10 监看不受影响。切换菜单库、风格或关闭照片 LUT 后，下一次取景参数构建即恢复原厂参数。
- 显影选择开关（N-Log 色调）只在这几次构建期间打开，结束后立即恢复，测光、直方图、斑马纹和元数据看到的始终是原厂 SDR 设定。照片显影与实时取景各用一份参数表副本和各自的通道，可在不同 CPU 上同时进行；载入新库不会释放正在使用的参数表。
- 与所有风格一样，所选 Log 风格可用时才允许拍摄。JPEG 只在最近一次照片显影使用了该次拍摄所锁定风格的参数表时才应用残差并声明风格；否则（例如正在发布新库）JPEG 保持原样，元数据也不声明风格。
- 只有 SDR 色调的显影和取景使用参数表。HLG 色调模式记录 HLG HEIF、取景为 HLG，照片 LUT 在其中不起作用。
- Log 风格不能用 `--runtime` 导出：其网格是相机参数表之后的残差，不是独立变换；`--source` 可导出原始 cube。

**尚未实机验证。** QEMU 模拟器运行原厂固件，但其图像管线只做功能模拟、不应用颜色参数表，因此只能证明显影使用了该风格的参数表、JPEG 精确应用了残差，不能证明颜色。仍需实机确认：照片 ISO 下 18% 灰的曝光位置、照片路径和实时取景最终的 Y'CbCr 编码（残差按 JPEG 的 8 位全范围 BT.601 编码制作，与 `nikon-sdr` 预览路径的前提相同）、取景参数从构建到画面的延迟、各机身校准是否与视频相同地合成、平滑渐变中的色带，以及分通道曲线。

### 固件与存储卡风格

1. **固件只需构建一次**：`python patch.py Z_8_0311.bin --features photo-lut --version NN.NN --tag p0 --output 目录`（可与其他功能组同时选择，例如 `--features still-photo-tools photo-lut`；macOS 应用中勾选“照片 LUT”）。固件不含任何风格，以后增删改风格都不必重新构建。
2. **写入存储卡**：`python photo_lut.py library card looks.bin /存储卡根目录`，在卡根目录生成 `Z8LUTLIB.BIN`。
3. **在相机中载入**：照片拍摄菜单 > 照片 LUT > **从存储卡载入 LUT**。

A–D 拍摄菜单库分别保存完整变换标识，改名或调整顺序后仍能对应原风格；移除或改变网格的风格会显示不可用。单个菜单库重置把该库设为“关闭”，仍保留当前库来源。全局重置把所有菜单库设为“关闭”，并卸载已载入的库。

存储卡载入规则：

| 情况 | 结果 |
|---|---|
| 只有一张卡有有效文件 | 载入（卡槽 1 = CFexpress `A:`，卡槽 2 = SD `B:`） |
| 两张卡文件的运行部分（相机读取的前段）完全相同 | 载入；只含原始 .cube 的后段不同不影响 |
| 两张卡文件的运行部分不同 | 拒绝：“两张卡的 Z8LUTLIB.BIN 不同” |
| 任一卡的文件无效、截断、过大或读取失败 | 拒绝并指出卡槽，即使另一张卡有效 |
| 没有文件 | 拒绝：“两张卡上都没有 Z8LUTLIB.BIN” |

选择“从存储卡载入 LUT”后，菜单页不关闭而是立即重建：该行改为显示结果（如“存储卡 LUT：已载入 8 个（卡槽 1）”），下方列出新风格。拒绝时当前风格和各菜单库选择都不变。

**导入一次，正常关机后自动恢复。** 相机内部保存当前风格库来源和 A–D 各菜单库的完整变换标识；风格网格仍保存在卡上的 `Z8LUTLIB.BIN`。下次开机无需进入菜单、载入或重选，固件会自动读取存储卡并恢复选择。选择“关闭”只关闭效果，保留已导入库的来源；即使四个菜单库都关闭，下次开机仍自动载入该库。原厂菜单的“复制”同时复制该菜单库的 LUT 选择，之后修改来源菜单库不会影响副本。

菜单只列出当前库中的风格：显式载入存储卡库会替换已载入的库；重启继续使用同一来源。原来选择的风格若不在当前库中，会保留原标识并显示不可用，不会误用同位置或同名风格。卡缺失、延迟就绪、文件损坏或两卡冲突时，固件保留选择并自动重试；启动工作任务暂时缺少内存或系统资源时，也由原厂设置任务自动重试。只在当前菜单库需要恢复或尚未载入导入库时重试，未使用菜单库缺少风格不会反复读卡。风格恢复前阻止拍摄，选择“关闭”即可拍摄。已载入的库留在 RAM 中，取出卡不会改变其风格。

从在各菜单库中保存库标记与风格序号、尚无菜单库记录的照片 LUT 开发版升级时，非关闭选择无法还原完整标识，会要求重新选择；带会话标记的关闭选择仍保持关闭。两种情况无法与当前格式区分：会话标记恰为 255、且各菜单库只选过“关闭”或第 1 个风格的相机读作记录已丢失，所有菜单库都要求重新选择，选过第 1 个风格的菜单库在 SDR HEIF 中显示为 HEIF；只用过内置风格库、且只选过“关闭”或内置风格 1 的相机读作从未设置，照片 LUT 为“关闭”，选过内置风格 1 的菜单库同样显示为 HEIF。全零的配置按从未设置处理，采用固件默认值“关闭”；从 v0.5.1 升级的相机保留各菜单库的 JPEG/HEIF 选择。返回原厂固件后，原厂设置仍可读取，原厂保存会清除本功能的扩展记录。

每次拍摄在分配输出时锁定所选风格：复制其网格、标识、名称和基准，之后改选或载入新库都不影响已开始拍摄的 JPEG 处理。Log 风格的照片显影使用显影开始时所选的风格；只有在连拍中途重新发布风格库时，二者才可能不同，此时 JPEG 保持原样（见上文）。

### 与其他功能组

- **照片拍摄菜单。** “照片 LUT”位于“扩展拍摄菜单库”下方。同时选择 `still-photo-tools` 时，“像素位移合成”入口照常显示，照片菜单的刷新先由像素位移处理，再更新照片 LUT 一行。
- **照片裁切。** 4:3、2.39:1、65:24 和原厂 DX、1:1、16:9 的 JPEG 按裁切后的尺寸应用风格，所有尺寸都在照片 LUT 的预留容量之内。
- **SDR HEIF。** `nikon-sdr` 风格只作用于 JPEG，HEIF 不带风格。Log 风格作用于照片显影，因此 HEIF 带有拟合风格（不含残差，不写照片 LUT 元数据），与 NEF 内嵌预览相同。实时取景照常显示所选风格。需要完整风格时请选择 JPEG。每个拍摄菜单库的 JPEG/HEIF 选择与照片 LUT 的选择分别保存，互不影响。
- **HLG 色调模式。** 照片 LUT 不作用于 HLG HEIF 和 HLG 取景；所选风格不可用时仍会阻止拍摄，与其他情况相同，选择“关闭”即可拍摄。
- **Log 色彩组（`log-colour`）。** 录像模式的 N-Log、S-Log3、Log3G10 不受影响：照片 LUT 只在自己的照片显影和照片模式取景构建中提供参数表，其余构建原样交给 Log 色彩组处理。

### 照片元数据

应用了风格的 JPEG 在其原有 XMP 包中多一个 `photolut` 命名空间（`https://github.com/ChrAlpha/NikonFirmwarePatch/ns/photo-lut/1.0/`，`Schema=1.1`）的描述：`LookName`、`TransformSHA256`（即变换标识，可在 `library list` 中对照）、`Applied`、`Rendering`（nikon-sdr 风格为 `baked-into-jpeg-pixels`，Log 风格为 `isp-fitted+residual`）、`InputBasis`（声明的基准，如 `nikon-sdr` 或 `f-log2/f-gamut-c`）、`FitSHA256`（Log 风格：拟合参数表的标识）、`Strength`/`StrengthScale`、`Grid`、`Algorithm`、`Schema`。只占用原包的空白填充，XMP 包、APP1 段和 Exif 偏移的长度都不变；尼康 MakerNote、优化校准、色彩空间、ICC、用户注释和版权信息不动。

- 只在该 JPEG 的主图确实带风格成功编码时写入（像素已变换；Log 风格则已用其参数表显影）；编码失败、Log 风格未按其参数表显影或风格为“关闭”时不写。
- 无变化（恒等）的 nikon-sdr 风格写入 `Applied=False`、`NoOp=True`。
- **NEF 不写**，其图像与元数据保持原样。
- 这是来源记录，不是给 Lightroom 或 NX Studio 的重新套用指令；这些软件不会因此自动套用风格。

查看：`exiftool -XMP-photolut:all DSC_0001.JPG`（ExifTool 13.59 以该命令读出全部字段）。

### 开发者验证

需要 Python 3.10+、`requirements.txt` 中的依赖和 `unicorn==2.1.4`；编译器测试另需 `requirements-photo-lut-log.txt`，缺少时自动跳过。固件代码是 `z8photolut/src/unit.c` 单一编译单元（含 `hooks.S`），由 `tools/compile_units.py --units photo-lut` 用 clang-19 编译并由仓库自带的链接器链接，审核后的字节记录在 `resources/compiled.json` 与 `resources/photo-lut.bin`；测试执行的就是这份字节。颜色链测试还执行 v0.5.1 的 `log.bin`，菜单测试读取 `pixelshift` 的符号，这些上游单元从 v0.5.1 工具包取得。测试用的原厂主程序由官方固件取出：

```sh
python -m pip install -r requirements.txt unicorn==2.1.4
python tools/compile_units.py --output build/units --compiler clang-19 --units photo-lut
cp build/units/photo-lut.bin resources/                              # Git 源码不含单元字节；加载时仍按审阅记录核对
cp /path/to/NikonFirmwarePatch-v0.5.1/resources/*.bin resources/     # 其余单元与 v0.5.1 工具包逐字节相同
python -c "from z8prores.package import Package; open('z8-main-payload.bi','wb').write(Package(open('Z_8_0311.bin','rb').read()).eg[:-2])"
Z8_PHOTO_LUT_ROM=z8-main-payload.bi python -B -m unittest discover -s tests -p 'test_photo_lut*.py'
```

未设置 `Z8_PHOTO_LUT_ROM` 时只运行宿主测试；`Z8_PHOTO_LUT_SAMPLE_JPEG` 可额外指定一张原厂 JPEG 供 XMP 辅助测试使用；`Z8_PHOTO_LUT_SLOW=1` 在有真实 cube 时以正式设置编译一次。

### 验证范围

宿主测试覆盖库格式、编辑、导出、错误输入、输入基准规则、编译器（固件整数格式、每通道一条曲线、解析雅可比、硬性限制、先量化后求逆、残差的精度与渐变门槛、相机运算核）和与相机校验代码的一致性；自动恢复、延迟读取时的选择合并、菜单库默认值、拍摄锁定、照片显影与实时取景构建包装、两个参数表通道（含同时显影）、取景模式判断、选择开关恢复、颜色链钩子（含回退到 Log 色彩组钩子的路径）、照片菜单刷新、仅 SDR 色调的门控、残差 JPEG 与取景路径和 XMP 写入由实际编译的固件代码在 Unicorn 中执行（文件系统和 XMP 合成器为桩）。原厂设置代码测试还在模拟 NOR 上执行第 16 节读写、模式 4 恢复及默认值，覆盖中断写入和原厂前缀保留；原厂曲线构建、MIPU 参数设置和 R2yLut1 写入代码证明风格的三条曲线各自进入自己的通道。QEMU 模拟器另行运行原厂菜单、存储卡、带显影和取景构建追踪的 Log 风格拍摄、录像模式，以及新增裁切区域和 HLG 色调下的取景；裁切区域和 SDR HEIF 的拍摄未能在模拟器中完成。实机菜单显示、存储卡读取、色彩、速度及 Lightroom/NX Studio 的显示均未验证。

## English

Photo LUT gives JPEGs a look from a 3D LUT. It is the fifth build group, `photo-lut`, layered on the four groups of v0.5.1 and combinable with any of them; without it the firmware is byte-identical to upstream v0.5.1. Each look declares the input its LUT was made for:

- **`nikon-sdr`** (default): the LUT acts on the photo the camera has already rendered, the JPEG's 8-bit Y'CbCr after the active Picture Control, in the selected colour space. Live view and JPEG use the same look.
- **A Log basis** (N-Log, S-Log3, Log3G10, F-Log2, LogC3, LogC4 or V-Log, each with its gamut): the still and photo-mode live view are developed through the camera's own Log chain with tables fitted to the look on the computer, then a small residual grid finishes the JPEG and the live picture. See [Log looks](#log-looks).

**NEF raw data is never changed.**

### Library file

A library is one portable file, `Z8LUTLIB.BIN`, managed independently of firmware, holding up to eight looks:

- its first part is the runtime bundle the camera reads (format `Z8LUT004`, at most 2 MiB in total): per look its input basis, rendering (`cpu-3d` or `isp+residual`), for a Log look its still-develop tables in the camera's own formats, and its grid (17/33/65 points);
- the rest keeps each look's exact original `.cube` bytes and, for a Log look, its fit settings and report, for the host only.

Each look has a **transform identity**: SHA-256 over everything the camera applies (semantics, basis, tables and grid). Renaming and reordering keep it; different content changes it. Libraries in the earlier `Z8LUT003` format are read as `nikon-sdr` looks with unchanged identities and saved as `Z8LUT004` by the next change or `library card`. Names are 1–63 bytes of UTF-8 (Chinese works) without control characters or outer spaces.

```sh
python photo_lut.py library create looks.bin                       # empty library
python photo_lut.py library add looks.bin film.cube --name "Film A"  # optional --grid 17|33|65, --position N
python photo_lut.py library add looks.bin provia.cube --basis f-log2/f-gamut-c   # a Log look (see below)
python photo_lut.py library list looks.bin                         # order, names, identities, sources
python photo_lut.py library rename looks.bin "Film A" "Film B"
python photo_lut.py library move looks.bin "Film B" 1
python photo_lut.py library remove looks.bin 2                     # down to an empty library
python photo_lut.py library export looks.bin 1 original.cube --source  # byte-identical to the import
python photo_lut.py library export looks.bin 1 runtime.cube --runtime  # nikon-sdr: the resampled grid the camera applies
python photo_lut.py library verify looks.bin                       # re-derive or re-measure from the sources (slow)
```

Every change writes and reads back a complete temporary file before replacing the library; bad input leaves the previous file unchanged.

**Menu labels.** The camera menu shows looks as "N. Name", so clipped long names stay distinguishable. Nikon's menu fonts hold only the characters the camera's own menus use, and a label uses one font: the firmware uses the UI language's menu font, and if that lacks a character, the first of the English, Simplified Chinese, Traditional Chinese, Japanese and Korean menu fonts that has the whole label. `library add`, `list` and `card` point out characters that all of these lack (for example 冬 and 季); they may show as boxes. The name itself is kept in full in the library, exports and photo metadata; rename the look if you want a readable menu label.

**Input basis.** `--basis` declares what the LUT expects:

| `--basis` | Log encoding / gamut |
|---|---|
| `nikon-sdr` (default) | camera-rendered SDR JPEG values |
| `n-log/bt2020` | N-Log / ITU-R BT.2020 |
| `s-log3/s-gamut3.cine` | S-Log3 / S-Gamut3.Cine |
| `log3g10/redwidegamutrgb` | Log3G10 / REDWideGamutRGB |
| `f-log2/f-gamut-c` | F-Log2 / F-Gamut C |
| `arri-logc3/awg3` | ARRI LogC3 / ARRI Wide Gamut 3 |
| `arri-logc4/awg4` | ARRI LogC4 / ARRI Wide Gamut 4 |
| `v-log/v-gamut` | V-Log / V-Gamut |

Short names work too (`--basis s-log3`). Without `--basis`, a cube that looks made for something else is refused: a file name, TITLE or comment naming a Log encoding or gamut (V-Log, N-Log, S-Log3, LogC, F-Log2, RWG, …), HLG, PQ, BT.2100/2020, a `#LUMIXPHOTOSTYLE` comment (Panasonic; missing means V-Log), or a DOMAIN outside 0..1. The message names what it found; declare the basis, or, if the LUT really was made for camera-rendered SDR, add `--accept-input-basis` (the reason is recorded in the library). With a Log basis, the cube's own text must not contradict it: a cube naming another Log encoding, HLG/PQ, S-Log2/F-Log or a Panasonic Photo Style is refused; output names such as Rec.709 are fine. `.vlt` files and Nikon NP3 or other cameras' picture styles are not supported.

### Log looks

A Log LUT expects scene-referred Log input, which the rendered 8-bit SDR JPEG cannot provide. For a look with a Log basis the camera instead develops the still through its native N-Log chain (M1 matrix, RGB tone curves, NLG, M2 matrix and the 32-node Cpxs hue ring) with **tables fitted to the look on the computer**, then applies a near-identity **residual grid** to the 8-bit JPEG input to correct what those stages cannot express.

```sh
python -m pip install -r requirements-photo-lut-log.txt              # numpy, scipy, colour-science: compiling only
python photo_lut.py library add looks.bin provia.cube --basis f-log2/f-gamut-c
python photo_lut.py library add looks.bin teal.cube --basis arri-logc3 --grid 65 --grey 400 --smoothness 3
```

Compiling takes about a minute and prints a **fit report**, also kept in the library and shown by `library list`:

- **dE00 p50/p95/p99, ISP only**: the fitted tables alone, as the JPEG would be without the residual;
- **dE00 p50/p95/p99, ISP + residual**: the final JPEG path, through 8-bit Y'CbCr and the camera's integer kernel;
- **residual slope p50/p99**: residual output steps per 8-bit input step where photos land (1 = identity; higher values risk banding);
- **largest gradient step, ISP only / with residual**: on smooth gradients (neutral wedges in stops and in whole curve units, sky, skin, saturated hue sweep), the largest dE00 jump of the output for one 8-bit input step; ISP only, this is the camera's own 8-bit step;
- **tables steeper than the look, at most**: on the same gradients, the largest dE00 by which the tables' output (before the 8-bit hand-off) steps between neighbouring samples beyond the look's own step;
- reachable grid nodes (not measured with `--isp-only`, which builds no residual), the smallest determinant of the Cpxs hue ring's chroma map (exact, segment by segment; above 0: it folds no colours) and the M1/M2 condition numbers.

Errors are measured on 15,000 held-out scene colours (−7…+3.5 EV around grey, natural saturation, BT.2020 hues) against the LUT applied to the exact Log encoding of the scene. The compiler fits one bounded monotone curve each for R, G and B on the camera's 229-node curve grid (they part only where the look needs a per-channel tone: per-channel gains are nearly interchangeable with M2's columns, so a channel-spread penalty applies), keeps the hue ring invertible (determinant floor, inter-node smoothness `--smoothness`, default 3) and the matrices well conditioned, and **quantises every table to its firmware integer format first**; the quantised tables must then hold hard limits (the hue ring's chroma map folds nowhere and turns around grey exactly once, the matrices are well conditioned, and no smooth gradient steps between neighbouring samples more than 1 dE00 beyond the look's own step) or the look is refused. It then builds the residual by inverting the quantised model at each grid node. The residual is kept only if, on separate validation samples through the camera's 8-bit JPEG path, it lowers dE00 p50, p95 and p99 and raises no smooth gradient's largest step more than 1 dE00 above the ISP fit's own; otherwise, or with `--isp-only`, it becomes the identity grid, which the camera skips.

Measured on two real cubes (the same with a 33- or 65-point residual grid):

| Cube (basis) | ISP only p50/p95/p99 | Largest gradient step | Residual |
|---|---|---|---|
| Fujifilm F-Log2 C → Provia (`f-log2/f-gamut-c`) | 1.11 / 3.07 / 4.77 | 1.80 | not kept (33-point candidate): 0.41 / 1.50 / 3.23, but its largest step is 3.66 |
| ARRI LogC3 → Film Teal & Orange (`arri-logc3/awg3`) | 0.80 / 3.14 / 4.67 | 1.80 | not kept (33-point candidate): worse p99, largest step 4.00 |

Both looks' JPEGs come from the tables alone and skip the CPU. Teal & Orange tints neutrals (teal shadows, warm highlights), which only per-channel curves express: with three identical curves its ISP only error is 1.29 / 5.04 / 8.53. The 8-bit Y'CbCr hand-off alone costs about 0.2 dE00 at the median; the remaining tail comes from colours the fitted stages fold or clip, which no residual can separate again.

**How the camera uses the tables.** The M1 base is composed by the camera with its own body matrix and gain exactly as the Log video modes compose theirs; the compiler derives it from the calibrated S-Log3 base of this project's Log feature (M1 input → S-Gamut3.Cine, then S-Gamut3.Cine → the look's gamut), so each body applies its own calibration. 18 % grey is placed where the stock N-Log curve encodes 0.18 (`--grey 400` curve units, also the S-Log3 calibration point); a larger value renders brighter. The still develop copies the three RGB curves to the camera's three R2yLut1 channels (stock N-Log stores three identical ones), and NLG follows the green curve.

**What changes and what does not.**

- The still develop of a capture uses the tables. The JPEG gets the residual; **NEF embedded previews carry the fitted look without the residual** (one develop feeds both), while the NEF raw data stays original. SDR HEIF comes from the same develop and likewise carries the fitted look without the residual and without Photo LUT metadata (see [With the other groups](#with-the-other-groups)).
- **Photo-mode live view** (EVF, LCD and HDMI output) uses the same tables: whenever the camera updates its live-view parameters (about once per frame), those two builds also run the native N-Log chain with the look's tables. Frames shown through the CPU preview path (the path through which `nikon-sdr` looks reach live view, with the same 65×65 chroma cache and cost) additionally get the same residual grid, so live view approaches the JPEG; it starts only after two consecutive live builds used the look's tables, so the residual never lands on frames still developed with the previous ones. An identity residual skips the CPU. Outputs outside that path carry the tables only, with the "ISP only" accuracy in the table above.
- Movie mode, playback, menus, `nikon-sdr` looks and Off keep native live view; the Log feature group's N-Log, S-Log3 and Log3G10 monitoring in movie mode is unaffected. After a bank or look change, or turning photo LUT off, the next live-view build is native again.
- The develop selector (N-Log tone) is set only for the duration of these builds and restored right after, so metering, histogram, zebras and metadata always see the native SDR setting. The still develop and live view each use their own table copy and lane and may build at the same time on different CPUs; loading a new library never frees tables in use.
- A capture is admitted only when the selected Log look is available, as for every look. The JPEG gets the residual and claims the look only when the most recent still develop used the tables of the look the capture latched; otherwise (for example during a library publication) the JPEG stays native and its metadata claims no look.
- Only SDR-tone develops and live builds use the tables. The HLG tone mode records HLG HEIF with HLG live view, where Photo LUT has no effect.
- The `--runtime` export is refused for Log looks: their grid is a residual after the camera's tables, not a standalone transform. `--source` exports the original cube.

**Not verified on a camera.** The QEMU emulator runs the original firmware with a functional image pipeline that does not apply colour tables, so it proves the develop uses the look's tables and the JPEG gets exactly the residual, not the colours. The physical-camera checks still open: exposure placement of 18 % grey at still ISOs, the final Y'CbCr encoding of the still path and of live view (the residual is built for the JPEG's 8-bit full-range BT.601 encoding, the same premise as the `nikon-sdr` preview path), the delay from a live build to its frames, whether each body's calibration composes as for video, banding in smooth gradients, and per-channel curves.

### Firmware and card looks

1. **Build the firmware once**: `python patch.py Z_8_0311.bin --features photo-lut --version NN.NN --tag p0 --output DIR` (other feature groups may be selected too, for example `--features still-photo-tools photo-lut`; in the macOS app tick Photo LUT). The firmware carries no looks, so changing looks never needs a rebuild.
2. **Copy to a card**: `python photo_lut.py library card looks.bin /card/root` writes `Z8LUTLIB.BIN` to the card root.
3. **Load in the camera**: Photo shooting menu > Photo LUT > **Load LUTs from card**.

Shooting banks A–D save full transform identities: renaming or reordering preserves the choice; a removed or changed transform remains unavailable. Individual bank reset sets that bank to Off and retains the current library source. Whole-settings reset sets every bank to Off and unloads the library.

Card load rules:

| Situation | Result |
|---|---|
| One card has a valid file | Loaded (slot 1 = CFexpress `A:`, slot 2 = SD `B:`) |
| Both files have an identical runtime part (the part the camera reads) | Loaded; differences only in the host source part are ignored |
| The runtime parts differ | Refused: "Slots 1 and 2 differ" |
| Either file is invalid, truncated, oversized or unreadable | Refused naming the slot, even if the other card is valid |
| No file | Refused: "No Z8LUTLIB.BIN on either card" |

After Load LUTs from card the page does not close; it is rebuilt at once, that row showing the result (for example "Card LUTs: 8 loaded (slot 1)") with the new looks below it. A refusal keeps the current looks and every bank's selection.

**Import once; normal power cycles restore automatically.** Internal settings retain the active library source and each A–D bank's full transform identity; the grids stay in `Z8LUTLIB.BIN` on the card. Startup restores the library and choices without a menu visit, Load or reselection. Off disables the effect and retains the imported library source: even with all four banks Off, startup still reloads that library. The native bank Copy command copies its LUT choice too; later source-bank edits do not change the copy.

The menu lists the active library only. Explicitly importing a card library replaces the loaded one, and restart restores that same source. If a bank's chosen transform is absent, its identity stays saved and the look is unavailable; a same-name or same-position look never replaces it. Missing, delayed, corrupt or conflicting cards retain choices and trigger automatic retries. The native settings task also retries startup when the restore worker temporarily lacks memory or task resources. Retries stop once the active bank is resolved and the imported library has loaded; an unused bank's missing look causes no repeated card reads. Capture is blocked until the selected look restores or Off is chosen. A published library remains in RAM when its card is removed.

When upgrading from a Photo LUT development build that stored a library tag and look position in each bank, before the bank record was introduced, non-Off choices need a new selection because their full identities cannot be reconstructed; tagged Off choices stay Off. Two states cannot be told from the current format: a camera whose session tag is exactly 255 and whose banks chose only Off or look 1 reads as a lost record, asks for a choice in every bank, and shows HEIF in SDR HEIF for the banks that chose look 1; a camera that used only the built-in library and chose only Off or built-in look 1 reads as never set, so Photo LUT is Off, and the banks that chose built-in look 1 likewise show HEIF. An all-zero configuration is treated as never set and takes the firmware default, Off; a camera upgraded from v0.5.1 keeps each bank's JPEG/HEIF choice. Stock firmware can still read its original settings; saving with stock firmware clears this feature's extension record.

Each capture latches its look when its output is reserved: it copies the grid, identity, name and basis, so changing the selection or loading a library never affects the JPEG processing of a capture already under way. A Log look's still develop uses the look selected when the develop starts; the two can differ only when a library is republished during a burst, and the JPEG then stays native (see above).

### With the other groups

- **Photo shooting menu.** Photo LUT sits below Extended menu banks. With `still-photo-tools` the Pixel shift merge entry stays visible; the photo menu refresh runs pixel shift's first, then updates the Photo LUT row.
- **Still crops.** JPEGs in 4:3, 2.39:1 and 65:24 and in the stock DX, 1:1 and 16:9 areas get the look at their cropped size; every size fits Photo LUT's reserved capacity.
- **SDR HEIF.** `nikon-sdr` looks apply to JPEG only; HEIF files carry no look. Log looks act on the still develop, so HEIF carries the fitted look (without the residual and without Photo LUT metadata), like NEF embedded previews. Live view shows the selected look as usual. Choose JPEG for the full look. Each shooting bank's JPEG/HEIF choice and its Photo LUT choice are saved separately and do not affect each other.
- **HLG tone mode.** Photo LUT does not act on HLG HEIF or HLG live view; a selected look that is unavailable still blocks capture, as everywhere else, and Off allows it.
- **Log colour (`log-colour`).** Movie N-Log, S-Log3 and Log3G10 are unaffected: Photo LUT supplies tables only to its own still develop and photo-mode live builds and passes every other build to the Log colour group unchanged.

### Photo metadata

A JPEG with a look applied carries one more description in its existing XMP packet, in the `photolut` namespace (`https://github.com/ChrAlpha/NikonFirmwarePatch/ns/photo-lut/1.0/`, `Schema=1.1`): `LookName`, `TransformSHA256` (the transform identity shown by `library list`), `Applied`, `Rendering` (`baked-into-jpeg-pixels` for nikon-sdr looks, `isp-fitted+residual` for Log looks), `InputBasis` (the declared basis, e.g. `nikon-sdr` or `f-log2/f-gamut-c`), `FitSHA256` (Log looks: identity of the fitted tables), `Strength`/`StrengthScale`, `Grid`, `Algorithm` and `Schema`. It uses only the packet's space padding, so the XMP packet, APP1 segment and Exif offsets keep their lengths; Nikon MakerNotes, Picture Control, colour space, ICC, user comment and copyright are untouched.

- It is written only when the JPEG's main image was successfully encoded with the look (transformed pixels; for a Log look, developed through its tables); a failed encode, an undeveloped Log look or Off writes nothing.
- A no-op (identity) nikon-sdr look is recorded as `Applied=False`, `NoOp=True`.
- **NEF files get nothing**; their image and metadata stay original.
- This records provenance; it is not an instruction for Lightroom or NX Studio, which will not re-apply the look from it.

Read it with `exiftool -XMP-photolut:all DSC_0001.JPG` (checked with ExifTool 13.59).

### Developer checks

Python 3.10+, the dependencies in `requirements.txt` and `unicorn==2.1.4` are required; the compiler tests also need `requirements-photo-lut-log.txt` and skip without it. The firmware code is one translation unit, `z8photolut/src/unit.c` (including `hooks.S`), compiled with clang-19 by `tools/compile_units.py --units photo-lut` and linked by the in-house linker; its reviewed bytes are recorded in `resources/compiled.json` and `resources/photo-lut.bin`, and the tests execute those bytes. The colour-chain tests also run v0.5.1's `log.bin` and the menu test reads `pixelshift` symbols; take those upstream units from the v0.5.1 toolkit. The tests take the original main payload from the official firmware:

```sh
python -m pip install -r requirements.txt unicorn==2.1.4
python tools/compile_units.py --output build/units --compiler clang-19 --units photo-lut
cp build/units/photo-lut.bin resources/                              # Git source has no unit bytes; loading still checks the reviewed record
cp /path/to/NikonFirmwarePatch-v0.5.1/resources/*.bin resources/     # the other units are byte-identical to the v0.5.1 toolkit
python -c "from z8prores.package import Package; open('z8-main-payload.bi','wb').write(Package(open('Z_8_0311.bin','rb').read()).eg[:-2])"
Z8_PHOTO_LUT_ROM=z8-main-payload.bi python -B -m unittest discover -s tests -p 'test_photo_lut*.py'
```

Without `Z8_PHOTO_LUT_ROM` only host tests run; `Z8_PHOTO_LUT_SAMPLE_JPEG` may name an original JPEG for the XMP helper tests, and `Z8_PHOTO_LUT_SLOW=1` also compiles a real cube at production settings when one is available.

### Evidence

Original-ROM settings tests additionally execute section-16 read/write, mode-4 restore and defaults over modelled NOR, including interrupted writes and stock-prefix preservation; the original curve build, MIPU parameter setup and R2yLut1 writes show each of a look's three curves reaching its own channel. Host tests cover the library format, editing, exports, malformed input, input-basis rules, the compiler (firmware integer formats, a curve per channel, the analytic Jacobian, hard limits, quantise-then-invert, the residual's accuracy and gradient gate, the camera kernel) and parity with the camera's validator; automatic restore, pending-change merges, bank defaults, capture latching, the still-develop and live-view build wrappers, both provider lanes (including simultaneous builds), the live-view mode gate, the SDR-tone gate, selector restore, the colour-chain hooks (including their fallback to the Log colour group's hooks), the photo menu refresh, the residual JPEG and live-view paths and XMP insertion run the actual compiled firmware code in Unicorn with stubbed file system and XMP composer. The QEMU emulator separately runs the original menus, card, a Log-look capture with traced still-develop and live-view builds, movie mode, and live view in the added crops and the HLG tone; crop and SDR HEIF captures could not be completed in the emulator. Physical menu drawing, card reads, colour, speed and Lightroom/NX Studio display are not verified.
