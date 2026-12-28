# 闪耀色彩衣橱

方向为 SCSP 本地服装与人物 → 学园偶像大师。衣橱使用本机的 [GakuActors](https://github.com/54yq/GakuActors) 和本地缓存。这个分支只提供启动器改动和配套工具。游戏、第三方运行环境、汉化、人物、服装和账号数据均需另备。本次验证用的是 GakuActors v1.1.0。

## 使用

1. 退出学园游戏，打开「闪耀色彩衣橱」快捷方式，或用启动器参数 `--wardrobe`。已有独立汉化时，先在「更多」中启用汉化和换装。切换前检查备份目录可写。
2. 在「人物」选择角色，再到「服装」筛选「可演出」。点服装可以预览。选择整套替换时优先使用该角色的专属搭配。标为「待检查」的服装不能用于整套演出。
3. 在本地模式进入 LIVE。可以在当前演出换人，也可以提前选「下场换人」并保持启动器运行。最小化窗口即可，下场任务最多等待 10 分钟。
4. 演出里用「还原」撤销换人。需要恢复独立汉化时，先退出游戏，再在「更多」里恢复原版汉化。这一步与撤销一次换人互相独立。

打开衣橱会检查本机 SCSP 缓存，新增或变化的模型会重新处理。首次扫描耗时较长。原缓存只读，缺少文件时先在 SCSP 内正常更新资源。新角色、文件格式变化、骨架或配件不匹配时需要重新适配。检查通过表示模型能转换并符合已检查的绑定条件，实际光照、眼神、裙摆、头饰等仍受演出影响。

## 演出卡的兼容处理

转换使用清单中选定的头部、头发、服装和配件。请用下方安装程序一起更新 `actors_live.py`、`actors_stage.py`、`actors_repair.py`、`actors_contour.py` 和 `actors_wardrobe.py`。版本 `stage-surfaces-4` 首次同步会从本机原始素材重新生成演出卡，旧版文件会保留，请预留一份新演出库的空间。之后输入和处理版本均未变化的合格演出卡可直接复用。静态试衣预览与 LIVE 使用独立的导出文件，预览无法反映唱歌时的口型或眼妆。

- 同一角色的完整妆面贴图直接随表情运动。生成时核对角色和配饰编号，将原 `SCSP.facewear` 及未上妆的底图保存在演出卡内的 `SCSP.source-facewear`，避免嘴、眼上再叠一层静止贴花。只在几何、骨骼和表情数据符合条件时去除重复的口腔、唇线、舌头和牙齿。带专属牙齿的服装另行核对角色和张口形状。
- 眼罩、帽子、耳饰、发带和随身体运动的饰件按贴图及实际蒙皮骨骼分配。保留造型指定的头发。带互斥造型的模型按已识别的原版部件组选择第一组，保留共用的网格。未知切换规则不推测。没有单独勾选框的妆面、随发饰物和服装挂件也可能已随整套生效。

- 帽子和连帽装会改变头发可见范围。根据原发网格和预制体校正反光中心，单独处理发光层及随配饰提供的后发。带眼罩的配饰可能附带另一套参考面部，只有能确认重复的渲染器才会排除。
- 即使穿整套，LIVE 仍会重新拼装头部和服装。高领里隐藏的第二圈开口可能导致颈部轮廓匹配失败。转换时检查颈部权重、边界大小和位置，封闭符合条件的内圈，并对齐相差不到 2.5 毫米的对应脸缘。主发束排在装饰材质前，防止反光贴图取错。
- 包手袖、手套和握拳造型按原有腕部和骨架分配权重。只合并兼容的手部接缝，保留独立指尖。裙装可调整内衬边界、分区、饰带和褶边的绑定。适配后的模型几何和动态表现可能与闪端有差异。
- 清单中标为 `modelOnly` 的通用服装沿用试穿模特。含多种互斥状态的 `VOYGER01` 采用第一组可见部件，保留各组共用的部分。演出卡只提供一个静态搭配。2108 至 2112 的 ADEC 模型自带固定的脸和头发。转换时按连通区域分离服装，接上试穿模特的可动头部。简化的手形和肘部仍保留原网格的局限。

遇到已识别的错误会从原始素材重试，每套最多追加五步处理。未知错误、文件损坏、空间不足或重复失败会中止该套转换。可以在 `LiveLibrary/live-cards.json` 查看 `cards`、`errors` 和每套的 `card.repaired`。演出卡的 `localModules` 保存实际选用的模块，`localLighting.stage` 记录妆面、口型、配饰分配和可见部件，`localLighting.sourceRepair` 记录重试调整。无需改动原版 Import 目录。

游戏接收请求后还要构建模型。启动器会在原连接上轮询，整套换装的等待窗口为 15 秒，局部替换和还原为 5 秒。等待期间不重复发送换装指令。若演员或场景变更，请在新场景重新选择。若没有收到新结果，请先查看游戏画面。

## 构建与安装

在仓库根目录用 Windows PowerShell 执行。需要 64 位 .NET Framework 编译器、WebView2 Runtime、Node.js 和 Python。预览器依赖用独立目录安装，构建脚本会核验 WebView2 SDK 的 SHA-256。

```powershell
$work = Join-Path $env:TEMP 'wardrobe-build'
New-Item -ItemType Directory -Force -Path $work | Out-Null
npm install --prefix $work --no-fund --no-audit three@0.187.0 esbuild@0.28.2
& .\src\ui\build.ps1 -OutputPath "$work\launcher.exe"
& .\src\wardrobe-viewer\build.ps1 -OutputPath "$work\viewer" -NodeModules "$work\node_modules"
```

下列命令中的 `$root` 指已有的学园启动器目录，`$actors` 指包含 GakuActors.Desktop.exe、Import 和 runtime 的桌面端目录，`$backup` 指新的独立备份目录，`$cache` 指本机 SCSP 的 D 目录。

```powershell
python .\tools\install_wardrobe.py $root $backup --launcher "$work\launcher.exe" --viewer "$work\viewer" --actors $actors
& "$actors\runtime\python.exe" -I -B -X utf8 .\tools\actors_sync.py $actors --cache $cache --index-only
```

第一条默认只检查安装计划。核对目标和目录后在该条末尾加 `--apply` 执行。还原前先关闭启动器和游戏，用 `python .\tools\install_wardrobe.py $root $backup --restore` 预检，确认后加 `--apply`。保留原备份以便核验，避免手工覆盖已变化的文件。

第二条仅索引。去掉 `--index-only` 可以完整刷新，`--audit` 可重新读取未变化的模型。可选的 `--catalog` 指向本地 CatalogV1。运行记录在桌面端上一级的 `ScspIndex/sync.log`。预览清单和演出清单分开保存。

## 闪耀色彩本地组件

四游戏启动器的组件更新与学园衣橱分开操作。`$four` 指四游戏启动器根目录，`$archive` 指本机的 12 月 20 日组件压缩包。这里要使用另一份独立备份目录。

```powershell
python .\tools\scsp_data_update.py $four $scBackup --archive $archive
python .\tools\scsp_data_update.py $four $scBackup --restore
```

两条命令分别预检更新和恢复，实际执行只给需要的那条加 `--apply`。工具只更新已核验的版本描述、公共道具模板和迁移记录，保留集成桥接程序及自定义道具存档。它不会安装游戏客户端。组件版本、已安装客户端版本和上一次运行的版本记录可能不同。

## 验证范围

- 用桌面端的 Python 分别运行 `tests/produce/test_actors_stage.py`、`tests/produce/test_actors_repair.py` 和 `tests/produce/test_actors_contour.py`，覆盖妆面与口腔、配饰、原版部件切换、误删保护、回执、反光、手部、裙摆、颈部边界及一体模型。几何和贴图测试使用 NumPy 与 Pillow。使用合成输入，无需打开游戏。
- 将 `tests/produce/StageResultCheck.cs` 与 `src/ui/GakuStageClient.cs` 一起编译，引用 `System.Web.Extensions.dll`，检查慢回执、旧消息、场景变化和换人中断。
- 实机验收分两步。先在单人 LIVE 中核对卡号、配件槽位和新的整套应用回执，再播放检查外观。单套导入通过无法证明游戏能完成拼装，应用成功也无法覆盖每个镜头的穿模情况。
- `tests/produce/test_wardrobe_refresh.py` 和 `test_scsp_data_update.py` 检查增量刷新、模板更新及恢复。
- `tests/produce/check-garments.cjs` 检查本地模型预览解析。`WardrobeUiCheck.cs` 和 `ViewportCheck.cs` 用于界面检查。
- `tools/public_master.py` 使用公开数据快照生成本地目录。它不更新游戏资源版本。遇到本地版本可能过旧的提示时，先核对版本和资源备份。

### LIVE 流畅模式与换人等待

在本地模式下打开「闪耀色彩衣橱 → 更多」，选择「闪耀色彩 · 开启流畅模式」。下次换人时，SCSP 模型会停用额外的发丝碰撞和动态反光。模型和贴图分辨率保持不变。长发贴近手臂时可能穿插，随视角变化的发丝高光也会减少。在同一菜单选择「恢复原始效果」并重新应用造型，即可撤销调整。

对 0858、0859、0689、0195 的指定款式，流畅模式会为整套或衣服单独生成一份演出配置，复用原模型并停用额外裙摆模拟。裙摆随动作的变化可能减少，大幅度动作可能穿插。原卡、手动指定的裙摆设置和其他款式都保持原样。

流畅模式仅覆盖 `TranslatorFit.json` 中 `sources.SCSP` 的两个字段。首次开启时，原设置保存在同目录的 `stage-pass-fit-before.json`。如果手动改动了这两项，恢复操作会停止，避免覆盖手动调整。

完成模型、动作与材质校验后，启动器会核对演出卡中的配饰槽位与发布清单。版本、来源、编号与槽位一致时复用生成阶段的检测结果。旧卡或记录不一致时重新运行 Fit 检测。游戏仍需要载入模型、生成材质和绑定骨骼。

完整同步先在内存中准备预览和演出清单。若原有演出卡消失、丢失已知槽位或映射不匹配，本次更新不会替换旧清单。正常发布后的上一个版本保存在 `ScspIndex/previous-wardrobe.json`。如果写到一半中断，下次同步会检查恢复记录。安装更新时要一起更新启动器与衣橱脚本，旧脚本不识别这些检查。

### 核对已安装的演出库

用下面的只读命令核对全部可演出造型的原始模块、演出卡版本、文件校验、口型分件、贴图和人物映射。检测器不需要运行游戏，也不负责生成实机记录。

```powershell
& "$actors\runtime\python.exe" -I -B -X utf8 .\tests\produce\verify_actors_live.py $actors
```

如果手头有同一批卡的实际 LiveQA 日志，可以在命令后附加 `--receipts "$logDir\live-results.jsonl" --stage env_3d_live_all001-00-noon`。只有舞台、造型编号、卡号、槽位均匹配，且同一演员整套应用成功后又还原成功，才计入实机通过。更换参考骨架后仍需用对应的 GakuActors 桌面工具重新拼装复核。演出日志和模型留在本机。
