# Game Transfer · 通用游戏转换器

把 Windows 小游戏变成 Mac 上双击就能玩的游戏。不装虚拟机，不用 Wine，也不用懂技术：把游戏拖进来，选“直接玩”或“转换成 Mac App”。

> 只用于你自己拥有的游戏。转换结果里有游戏本身的内容，请自己留着玩，不要分享或上传。

## 现在能做什么

需要一台 Apple 芯片（M1 或更新）的 Mac。图形界面、RPG Maker MV/MZ、Unity 和 Godot 4.8 需要 macOS 13 或更新，其他引擎的 Mac 版从 macOS 11 起就能用。目前只在 macOS 26.2 上测试过。

| 引擎 | 转换成 App | 直接玩 | 验证到哪一步 |
|---|---|---|---|
| RPG Maker MV | ✓ | ✓ | 一个开源的 MV 1.6.1 工程：转换、启动、进到第一张地图。自制示例：由脚本按键，走路、对话、战斗、存档、读档、视频都正常；还没有真人玩过 |
| RPG Maker MZ | ✓ | ✓ | 一个开源的 MZ 1.8.0 演示工程：转换、启动、画面；由脚本按键，走路、菜单、存档、退出、读档都正常。还没有真人玩过 |
| RPG Maker XP、VX、VX Ace | ✓ | ✓ | 一个开源的 VX Ace 游戏（Spring End）：转换、启动；由脚本按键，新游戏、26 张地图、对话、战斗、存档、退出、读档都正常，作者在 Windows 上的存档也能读。**XP 和 VX 只用自制小游戏试过**。还没有真人玩过 |
| RPG Maker 2000、2003 | ✓ | ✓ | EasyRPG 的两个官方测试游戏：新游戏、存档、退出、读档 |
| Godot 3.0 到 4.8 | ✓ | ✓ | 真实游戏 `Natsumajo.exe`（Godot 4.6.1）：转换、启动、标题画面。开源游戏 ROTA（Godot 3.6.1）：转换后的数据和作者自己的 Mac 版完全相同，但还没有启动过。另外 16 个版本用自制小游戏启动过。C# 游戏还不行 |
| 其他用 NW.js 做的网页游戏 | ✓ | ✓ | 自制示例：启动、存档 |
| Unity 2020.2 到 6000.4（64 位；6000.5 起还不行） | ✓ | — | 原项目 game-porter 转换过 5 个游戏（[列表](engines/unity/README.md#tested-games)）；在本项目里完整转换过一个开源游戏（Unity 6000.3.10f1），**但还没有启动过** |

**目前全部属于“实验性”**。我们只在一种情况下写“支持”：真人用真实游戏玩过，存档、退出、再读档都没问题。上表写的是现在有什么证据，没写的就是没试过。每种引擎的细节和“还没测过什么”在 [docs/](docs/) 里。

老游戏（日文、中文、韩文等）在 Mac 上解压后，文件名常常变成乱码，游戏就找不到自己的图片和音乐。转换和直接玩时会自动把名字改回来，原来的文件不动；实在改不回来的，检查时会告诉你。

加密的 Godot 游戏包、反作弊、正版验证：不支持，也不会去破解。RPG Maker 自带的加密素材没问题，引擎自己会读。

## 怎么用

下面的命令都在“终端”里输入（在“应用程序”的“实用工具”里），并且要先进入 Game Transfer 所在的文件夹：输入 `cd` 和一个空格，把这个文件夹拖进终端窗口，按回车。第一次使用前，先安装 Apple 的命令行工具：`xcode-select --install`。编译 App 要用到它，命令行也用它带的 Python。

### 图形界面

```sh
zsh app/build_app.sh                    # 第一次使用：编译 App
open app/build/GameTransfer.app
```

1. 把游戏的 `.exe` 或整个游戏文件夹拖进窗口。
2. App 会认出它是用什么引擎做的，并列出还缺什么。
3. 点“直接玩”马上开始；或点“转换成 Mac App”，得到一个以后双击就能打开的 `.app`（默认放在 `~/Applications/Games`）。
4. 想把存档放到别的地方（移动硬盘、iCloud 云盘……）？在“游戏存档”那一行选一个文件夹就行，转换前后都可以改，原来的存档会一起搬过去。同一行的菜单里可以“导入存档”：接着玩 Windows 上的进度或备份。

界面有中文和英文，跟随系统语言，也可以在菜单里切换。

有些转换好的 Unity 3D 游戏每次启动会先问用哪种画面：“原版画质”和原来的游戏一样；“流畅优先”把 3D 画面画小一些再放大，帧数更高。直接按回车就是上次选的那种。

### 命令行

```sh
./game-transfer check   "游戏文件夹或.exe"                       # 这是什么引擎？能转换吗？
./game-transfer play    "游戏文件夹或.exe"                       # 不转换，直接玩
./game-transfer convert "游戏文件夹或.exe" output                # 转换成 output/游戏名.app
./game-transfer saves   "游戏.app"                               # 存档在哪里？
./game-transfer saves   "游戏.app" --move-to "/Volumes/我的硬盘/存档"   # 换个地方放存档
./game-transfer saves   "游戏.app" --default                     # 放回默认位置
./game-transfer saves   "游戏.app" --use "存档文件夹"            # 接着玩别处的存档：Windows 上的、备份……
```

转换时加 `--saves "文件夹"` 可以一开始就指定存档位置。

第一次遇到某个引擎版本时，会从引擎的官方网站下载它的 Mac 版（十几到两百 MB，放在 `tools/`；Unity 约 700 MB，放在 `engines/unity/tools/`）。每个版本只下载一次。

有两种游戏要先在自己的 Mac 上准备一次，之后就不用管了（缺什么，`check` 会提醒）：

- **RPG Maker XP、VX、VX Ace**：运行时（mkxp-z）没有能用的官方成品，要自己编译：`bash scripts/build_mkxpz.sh`（需要 Xcode、cmake 和 ninja，后两个可以用 Homebrew 安装；要下载源码，按网速大约 6 到 15 分钟，结果放进 `tools/`）。不少游戏还要用到 RPG Maker 的标准素材包（RTP，图片和音乐）；游戏文件夹里没有时，`check` 会告诉你去哪里找、放到哪里。
- **Unity**：先安装 Python 3.10 或更新的版本，用 IL2CPP 做的游戏要 3.11 或更新（macOS 自带的太旧，可以从 python.org 或用 Homebrew 安装）；再运行 `zsh engines/unity/setup.sh`（需要网络）。

## 原理

大多数小游戏由两部分组成：游戏自己的数据，和游戏引擎的 Windows 程序。数据本身不分平台，所以我们保留数据，把引擎换成 Mac 版，再打包、签名成 Mac App。Godot 和 Unity 换成同一版本的官方 Mac 版；RPG Maker MV、MZ 和其他网页游戏换成较新的官方 NW.js；RPG Maker XP 到 VX Ace 和 2000、2003 没有官方 Mac 版，用的是免费开源的重制引擎（mkxp-z、EasyRPG Player）。

引擎本身就是 Mac 程序，不用模拟 Windows，所以速度和原生游戏差不多。只有 Godot 3.0 到 3.2 的 Mac 版是给 Intel 芯片做的，要通过 Rosetta 运行；还没装的话，`check` 会告诉你怎么装。

每次转换后会自动试运行一次：断网、用空白的家目录、读不到你的文件和存档，确认游戏真的能启动，再把结果写进报告（App 旁边的 `游戏名-report.md`）。试运行没有声音；引擎做得到时也不显示窗口，只有这样查出问题（或者引擎做不到）时才会开几秒钟窗口。**Unity 游戏是例外：试运行一定会开几秒钟窗口，也有声音**。想看第一个画面就加 `--test window`，不想试运行就加 `--test off`。

## 项目需求

1. **通用**：一个工具处理各种引擎的 Windows 小游戏，自动识别，用户不需要知道引擎是什么。
2. **直接能玩**：结果是普通的 Mac App，双击就开；也可以不转换直接运行。
3. **先做好 RPG Maker**：全系列（2000 到 MZ）的转换和直接运行。
4. **融合 Unity 转换**：并入已有的 game-porter 项目，用同一个界面、同一套命令。
5. **存档可以自定义位置**：任何引擎都可以，随时能改，不丢存档。
6. **安全**：原游戏只读不改；已有的文件和存档不覆盖、不删除；不破解任何加密或版权保护。
7. **说实话**：做不到的明确说明原因和下一步；没有验证过的不说“支持”。
8. **知识沉淀**：踩过的坑记在 [agent.md](agent.md)（英文），重大原则在 [CLAUDE.md](CLAUDE.md)，技术细节在 [docs/](docs/)。

## 项目目标

- **第一阶段（现在）**：RPG Maker 全系列、Godot、Unity 共用一套识别、转换、存档和检查流程。
- **第二阶段**：用真实游戏逐个验证每个引擎，把“实验性”变成“已验证”；补上常见插件和字体的问题。
- **第三阶段**：更多引擎。已经能认出但还不能转换的有：Ren'Py、KiriKiri、GameMaker、Wolf RPG Editor、NScripter、LÖVE、XNA/MonoGame、Electron 等。

**不做的事**：不破解加密的游戏包，不绕过正版验证和反作弊，不分发任何游戏或引擎文件，不做大型 3D 商业游戏。

## 目录

| 位置 | 内容 |
|---|---|
| `game-transfer` | 命令行入口 |
| `app/` | Mac 图形界面（SwiftUI） |
| `converter/` | 识别、转换、运行、存档（Python 标准库，兼容 3.9） |
| `engines/unity/` | 导入的 game-porter（Unity 转换），原样保留 |
| `scripts/` | 维护脚本：更新 Unity 部分、编译 RPG Maker XP/VX/Ace 的运行时 |
| `docs/` | 技术文档，按主题分开 |
| `tools/`、`output/` | 下载的引擎和转换结果，不进版本库 |

开发和测试见 [docs/testing.md](docs/testing.md)，整体结构见 [docs/architecture.md](docs/architecture.md)。

## 许可证

本项目以 [GNU GPL 3.0](LICENSE) 发布。`engines/unity/` 来自 game-porter，沿用它自己的 [MIT 许可证](engines/unity/LICENSE)。转换出来的游戏里还有各个引擎自己的程序，它们的许可证见 [docs/licenses.md](docs/licenses.md)。游戏本身的版权属于游戏作者。
