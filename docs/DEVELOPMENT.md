# 开发、验收与发布

> 本文件于 2026-11-16 从 [`README.md`](../README.md) 拆出：正文与拆分前**逐字一致**，
> 只按新位置修正了相对链接与跨文件的「见…」引用。返回 [`README.md`](../README.md)。

## 验收

四道功能闸（禁词组 / 话术表外置 / `output_mode` / `time_low`）各自「改坏 → 红 → 还原 →
复绿」的实测记录、以及三道机闸的贴屏输出，全部结在
[`GATE_MATRIX.md`](GATE_MATRIX.md) —— 判断"某个功能有没有闸"先看那一页。
v2.12 新立的六处闸（分级表 / 打断开关 / `idle_fill` 闸 / `info_channel` / verbatim 出声 /
priority 降级）在同页的「v2.12」一节：§7.2 的改动矩阵已由 US-006 填实（6 处真实打红 + 还原
MD5 留证），其余行是否实测以表内「注 ①」的标注为准。

在本目录下：

```bash
uv run pytest tests -q                                    # 1197 passed + 1 skipped（真 SDK / 桩两条路都绿）
uv run ruff check --ignore-noqa --config ruff.toml .
uv run ruff format --check --config ruff.toml .
uv run python tests/manual_smoke_fake_mod.py --seconds 20 # 端到端冒烟，约 20 秒
```

CI 用的是**另一套** ruff 参数（不吃仓内 `ruff.toml`，本机还要额外排掉 `.venv`），
本地想完全对齐 CI 就跑这一条：

```bash
ruff check --ignore-noqa --isolated --no-respect-gitignore --target-version py311 \
           --line-length 120 --select E4,E7,E9,F,I --exclude vendor --exclude .venv .
```

打包闸在宿主仓根（`N.E.K.O/`）跑，见下方 Development 一节的 CLI 命令；
产物里 `payload/plugins/neko_wot/data/phrases.json` 必须与源文件逐字节相同
（大小/MD5 记在 `docs/GATE_MATRIX.md` §5.3）。

## Development

The plugin source and its Git repository live at:

```text
N.E.K.O/plugin/plugins/neko_wot
```

插件源码及其 Git 仓库直接位于：

```text
N.E.K.O/plugin/plugins/neko_wot
```

プラグインのソースと Git リポジトリは次の場所にあります：

```text
N.E.K.O/plugin/plugins/neko_wot
```

When publishing to the plugin market, use this GitHub repository name:

发布到插件市场时，请使用以下 GitHub 仓库名：

プラグインマーケットへ公開する際は、次の GitHub リポジトリ名を使用してください：

```text
n.e.k.o_plugin_neko_wot
```

From this plugin repository root:

```bash
uvx ruff==0.12.4 check --ignore-noqa --config ruff.toml .
```

From the N.E.K.O repository root / 在 N.E.K.O 仓库根目录中 / N.E.K.O リポジトリのルートで：

```bash
uv run neko-plugin sync neko_wot --clean
uv run neko-plugin check neko_wot
uv run neko-plugin check -r neko_wot
```

Python runtime dependencies are declared in `pyproject.toml` and synced into
`vendor/` for packaging. The generated `vendor/` directory is not committed;
local builds and CI recreate it before release checks.

Python 运行时依赖声明在 `pyproject.toml` 中，并在打包时同步到 `vendor/`。
生成的 `vendor/` 不提交；本地构建和 CI 会在发布检查前重新生成它。

Python ランタイム依存関係は `pyproject.toml` に宣言し、パッケージ化時に
`vendor/` へ同期します。生成された `vendor/` はコミットせず、ローカルビルドと
CI が公開前チェックで再生成します。

## Market release / Market 发布 / Market 公開

Publish the version declared in `plugin.toml`. By default this pushes the Git
tag, waits for the standard GitHub Release, and notifies the plugin market.

发布 `plugin.toml` 中声明的版本。默认会推送 Git tag、等待标准 GitHub
Release，然后通知插件市场。

`plugin.toml` で宣言されたバージョンを公開します。既定では Git tag を
push し、標準 GitHub Release を待ってからプラグインマーケットへ通知します。

```bash
uv run neko-plugin publish neko_wot
```

To run only one half explicitly / 如需仅执行一部分 / 一方のみを実行する場合:

```bash
uv run neko-plugin publish github neko_wot
uv run neko-plugin publish market https://github.com/owner/repo/releases/tag/v0.1.0
```

The generated `.github/workflows/release.yml` builds and uploads
`neko_wot.neko-plugin`. The market independently verifies that Release
before publishing it.

生成的 `.github/workflows/release.yml` 会构建并上传插件包；Market 会独立验证
该 Release 后再发布。

生成された `.github/workflows/release.yml` がプラグインパッケージをビルドして
アップロードし、Market はその Release を独立検証してから公開します。

> 市场提交发布的完整步骤（`.neko-plugin` 资产硬要求、从 tag 构建、稳定版发布）见 [RELEASING.md](./RELEASING.md)。

## Entry

```toml
entry = "plugin.plugins.neko_wot:NekoWotPlugin"
```
