# 闪耀色彩衣橱

方向为 SCSP 本地服装与人物 → 学园偶像大师。衣橱使用本机的 [GakuActors](https://github.com/54yq/GakuActors) 和本地缓存。这个分支只提供启动器改动和配套工具。游戏、第三方运行环境、汉化、人物、服装和账号数据均需另备。本次验证用的是 GakuActors v1.1.0。

## 使用

1. 退出学园游戏，打开「闪耀色彩衣橱」快捷方式，或用启动器参数 `--wardrobe`。已有独立汉化时，先在「更多」中启用汉化和换装。切换前检查备份目录可写。
2. 在「人物」选择角色，再到「服装」筛选「可演出」。点服装可以预览。选择整套替换时优先使用该角色的专属搭配。标为「待检查」的服装不能用于整套演出。
3. 在本地模式进入 LIVE。可以在当前演出换人，也可以提前选「下场换人」并保持启动器运行。最小化窗口即可，下场任务最多等待 10 分钟。
4. 演出里用「还原」撤销换人。需要恢复独立汉化时，先退出游戏，再在「更多」里恢复原版汉化。这一步与撤销一次换人互相独立。

打开衣橱会检查本机 SCSP 缓存，新增或变化的模型会重新处理。首次扫描耗时较长。原缓存只读，缺少文件时先在 SCSP 内正常更新资源。新角色、文件格式变化、骨架或配件不匹配时需要重新适配。检查通过表示模型能转换并符合已检查的绑定条件，实际光照、眼神、裙摆、头饰等仍受演出影响。

## 演出卡的兼容处理

首次转换使用清单中选定的头部、头发、服装和配件。遇到已识别的校验错误时，`actors_live.py` 会调用同目录的 `actors_repair.py` 和 `actors_contour.py`，从原始素材重新组装并再次运行完整校验。通过下方安装程序同步更新启动器和这三个文件。增量刷新会重试上个适配版本拒绝的条目，已通过且输入不变的演出卡可直接复用。

- 帽子和连帽装会改变头发可见范围。根据原发网格和预制体校正反光中心，单独处理发光层及随配饰提供的后发。带眼罩的配饰可能附带另一套参考面部，只有能确认重复的渲染器才会排除。
- 即使穿整套，LIVE 仍会重新拼装头部和服装。高领里隐藏的第二圈开口可能导致颈部轮廓匹配失败。重试时会检查颈部权重、边界大小和位置，封闭符合条件的内圈，并对齐相差不到 2.5 毫米的对应脸缘。主发束排在装饰材质前，防止反光贴图取错。
- 包手袖、手套和握拳造型按原有腕部和骨架分配权重。只合并兼容的手部接缝，保留独立指尖。裙装可调整内衬边界、分区、饰带和褶边的绑定。适配后的模型几何和动态表现可能与闪端有差异。
- 清单中标为 `modelOnly` 的通用服装沿用试穿模特。含多种互斥状态的 `VOYGER01` 采用第一组可见部件，保留各组共用的部分。演出卡只提供一个静态搭配。2108 至 2112 的 ADEC 模型自带固定的脸和头发。转换时按连通区域分离服装，接上试穿模特的可动头部。简化的手形和肘部仍保留原网格的局限。

每套最多追加五步处理。未知错误、文件损坏、空间不足或重复失败会中止该套转换。可以在 `LiveLibrary/live-cards.json` 查看 `cards`、`errors` 和每套的 `card.repaired`。演出卡的 `localModules` 保存实际选用的模块，`localLighting.sourceRepair` 记录具体调整。故障排查时先核对模块和错误，再确认本机使用的工具版本。无需改动原版 Import 目录。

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

- 用桌面端的 Python 分别运行 `tests/produce/test_actors_repair.py` 和 `tests/produce/test_actors_contour.py`，覆盖重试范围、预制体筛选、反光、手部、裙摆、颈部边界及一体模型。几何测试依赖 NumPy。使用合成输入，无需打开游戏。
- 将 `tests/produce/StageResultCheck.cs` 与 `src/ui/GakuStageClient.cs` 一起编译，引用 `System.Web.Extensions.dll`，检查慢回执、旧消息、场景变化和换人中断。
- 实机验收分两步。先在单人 LIVE 中核对卡号、配件槽位和新的整套应用回执，再播放检查外观。单套导入通过无法证明游戏能完成拼装，应用成功也无法覆盖每个镜头的穿模情况。
- `tests/produce/test_wardrobe_refresh.py` 和 `test_scsp_data_update.py` 检查增量刷新、模板更新及恢复。
- `tests/produce/check-garments.cjs` 检查本地模型预览解析。`WardrobeUiCheck.cs` 和 `ViewportCheck.cs` 用于界面检查。
- `tools/public_master.py` 使用公开数据快照生成本地目录。它不更新游戏资源版本。遇到本地版本可能过旧的提示时，先核对版本和资源备份。
