# 主题色矢量 Logo

- `gakumas-wordmark.svg` 与 `shiny-wordmark.svg` 是根据高清位图描摹、整理的主题色版本，不是官方提供的矢量母版。原始 `gakumas-logo.png`、`shiny-logo.png` 保留原字节。
- 学园采用用户素材目录里的 `学马仕.png`（4416×1664），备份为 `gakumas-logo-hires.png`；横幅 HATSUBOSHI GAKUEN 和底部 THE iDOLM@STER 都沿原始字形重描，清理小黑点、断裂与孤立针孔。
- 闪耀色彩采用用户提供的 5466×2187 带羽毛大图重描品牌与羽毛内轮廓，保留星形镂空、羽轴细线和羽片切口。Song for Prism 字样来自[该游戏官网透明 Logo](https://shinycolors-song-for-prism.idolmaster-official.jp/assets/img/common/logo.png)（881×338，备份为 `shiny-logo-hires.png`）；没有替换成通用日文副标题。来源与 SHA256 见 `WORDMARK-SOURCES.json`。
- 路径描摹使用 [VTracer](https://github.com/visioncortex/vtracer) 0.6.15 的二值曲线输出。学园拆分文字、横向色带、校徽/装饰三层；闪耀拆分文字、羽毛底色与羽片深色三层，并清理渐变中的散点。SVG 只含曲线路径，没有内嵌位图，也没有需要用户安装的字体。
- `generate_game_wordmarks.py` 使用标准库及同目录现有的 SVG 路径解析函数，将这两份 SVG 转为 `GameWordmarks.cs`。如调整 SVG，请先执行该脚本，再运行 `build.ps1`。普通构建直接编译生成的 C#，不需要安装 VTracer 或其他 SVG 渲染库。
- `GameLogo` 使用原生 GDI+ 路径，在实际 DPI 下绘制并缓存结果；尺寸、游戏或配色改变才更新，不在动画帧里读取 SVG、描摹或重新生成路径。
- 学园使用三色构成主义配色：日间文字墨黑 `#1E2726`、色带朱红 `#DE3923`、校徽与装饰赭黄 `#B18B2C`；夜间对应暖白 `#F6E8C9`、暗金 `#C7A963`、古金 `#956B2D`。分层沿原图的三种颜色区域，不把三个区域合为单色剪影。
- 闪耀色彩文字使用 `BrandPalette.HeaderInk`：包豪斯蓝 `#244E86`、夜间暗金 `#C7A963`；羽毛两层分别为日间 `#93BAD6` / `#5C87B0`，夜间 `#8A703E` / `#A98D4D`，让内轮廓保持可辨识的层次。
- 票面原有 SVG 徽记继续使用 `TicketEmblems.cs`，主题色由 `BrandPalette.TicketInk` 提供。日间沿用对应主题墨色；夜间采用深古铜 `#493916`，与金色票纸保持对比。原始徽记 SVG 不修改。
