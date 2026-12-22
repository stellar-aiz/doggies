# PyInstaller spec — doggies core（browser extra 抜き）の
# **onedir** ビルド（epic #937 S3, #947 → #1657）。
#
# build extra が Windows だけに会議参加用の Playwright を含める。
# Chromium は取得せず、端末の Edge を利用する（#438）。
#
# 使い方: repo root から
#   uv sync --locked --extra build
#   uv run --no-sync pyinstaller scripts/doggies-desktop.spec
# 出力は `dist/doggies/`（exe + `_internal/`）というディレクトリ**ツリー**である。
#
# **onefile ではなく onedir なのは、spawn ごとの展開コストを撤去するため（#1657）。**
# onefile は PyInstaller の仕様として実行のたびに全量（当時 176MB）を `$TMPDIR/_MEIxxxxxx`
# へ展開し、終了時に消す。desktop は軽い問い合わせ（`--version` / `list-tree`）でも毎回
# doggies CLI を spawn するため、実測 8 秒の「荷解き・荷造り」が全操作に付いていた
# （v0.6.1 実測: `--version` 8.0s / `list-tree` 9.1s。仕事本体は約 1 秒）。凍結配布で
# confined run を回すと `reexec_confined` が同じバイナリを sandbox 内でもう一度実行する
# ため、この展開は 1 起動につき二度払われていた。
#
# onedir 化に伴い Tauri 側の同梱方法も変わっている（`externalBin` は単一ファイル前提の
# ため使えない）。`tauri.conf.json` の `resources` でツリーごと同梱し、capabilities の
# shell scope が `$RESOURCE/doggies-core/doggies` を許可する。詳細は
# `desktop/src-tauri/tauri.conf.json` と `desktop/src/lib/doggies.ts` を参照。
#
# `core/`（skills + schema）と claude_agent_sdk の bundled CLI バイナリ
# （~190MB、`_find_bundled_cli()` が `claude_agent_sdk/_bundled/{claude,claude.exe}` として
# 探索する。ファイル名は `subprocess_cli.py` の `cli_name = "claude.exe" if
# platform.system() == "Windows" else "claude"` と同じ規則）を、それぞれの相対構造を
# 保ったまま同梱する。`paths.py` の `resolve_repo_root()` が frozen 実行時に
# `sys._MEIPASS` を repo root として扱うため、`core/` は sys._MEIPASS 直下に置く必要がある
# （onedir では `sys._MEIPASS` が `_internal/` を指し、COLLECT が datas をそこへ置くので
# onefile と同じ相対構造が保たれる）。

import platform
from pathlib import Path

import claude_agent_sdk
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

block_cipher = None

REPO_ROOT = Path(SPECPATH).resolve().parent

# ③ 版数表示: frozen バイナリには git が無いので、ビルド時（ここ・repo root で git あり）に
# `build_info.json`（sha / commit 日時）を生成し、下の datas で `core/` 等と同じ要領で
# `resolve_repo_root()`（= sys._MEIPASS）直下へ同梱する。`doggies.build_info()` が frozen
# 実行時にこれを読み、`--version` と設定画面の版数表示に出す。生成物は `build/` 配下（.gitignore 済み）。
import sys as _sys  # noqa: E402

_sys.path.insert(0, str(REPO_ROOT / "scripts"))
import gen_build_info as _gen_build_info  # noqa: E402

BUILD_INFO_JSON = _gen_build_info.write_build_info(REPO_ROOT / "build", REPO_ROOT)

# 利用の許諾（activation key file）を確かめる公開鍵。fat のビルドだけが、env で渡された鍵を焼き込む
# （`doggies.services.activation.builtin_public_key()` が読む）。slim には入れない。
ACTIVATION_PUBLIC_KEY = _gen_build_info.write_activation_public_key(REPO_ROOT / "build")
activation_datas = [(str(ACTIVATION_PUBLIC_KEY), ".")] if ACTIVATION_PUBLIC_KEY is not None else []

# SBOM（#2052）。配布ビルドに `uv` も `npm` も無いので実行時生成はできず、`build_info.json` と
# 同じ要領でビルド時に焼き込む。生成は lockfile と pin の正本から行い（`scripts/gen_sbom.py`）、
# doggies を import しないので依存解決の失敗が SBOM の変化と混ざらない。
# fat / slim の自己申告（#1843 決定 10）は env `DOGGIES_BUILD_KIND` で切り替わる。
import gen_sbom as _gen_sbom  # noqa: E402

SBOM_JSON = _gen_sbom.write_sbom(REPO_ROOT / "build")

# 第三者ライセンスの告知（#2096）。SBOM と同じ正本から機械生成する。**同梱している OSS の
# license 条件（本文と著作権表示の同梱）を満たす器**なので、SBOM と同じ経路に載せる。
# 本文が無い SPDX id が 1 つでもあれば `write_notices()` はここで落ちる（fail-closed）——
# 告知に穴が開いたまま配布物が焼き上がるより、ビルドが止まる方がよい。
NOTICES_MD = _gen_sbom.write_notices(REPO_ROOT / "build")
LICENSE_TEXTS_DIR = NOTICES_MD.parent / _gen_sbom.LICENSE_TEXTS_DIRNAME

CORE_DIR = REPO_ROOT / "core"
CLAUDE_SDK_DIR = Path(claude_agent_sdk.__file__).resolve().parent
BUNDLED_CLI_NAME = "claude.exe" if platform.system() == "Windows" else "claude"

# #1275: Windows sidecar に git-bash（PortableGit の usr/ サブセットのうち Bash tool が触る
# 閉包、17 パッケージ・約26MB。#2161）を同梱し、
# Bash tool 利用に git-bash の別途インストールを不要にする。CI（desktop-sidecar-ci.yml /
# desktop-release.yml の windows-latest レッグ）が本ビルドの前段で
# `vendor/portable-git/{usr,etc,LICENSE.txt}` を用意する。ランタイム側の参照は
# `services/llm/backend/claude.py` の `_bundled_git_bash_path()`。git-bash は Windows 専用の
# 依存のため他 OS では同梱しない。ディレクトリが無ければ（ローカルで vendor 取得ステップを
# 実行していない等）同梱をスキップし、host の git-bash 前提の従来挙動へ degrade する。
PORTABLE_GIT_DIR = REPO_ROOT / "vendor" / "portable-git"
portable_git_datas = []
if platform.system() == "Windows" and PORTABLE_GIT_DIR.is_dir():
    portable_git_datas = [
        (str(PORTABLE_GIT_DIR / "usr"), "vendor/portable-git/usr"),
        (str(PORTABLE_GIT_DIR / "etc"), "vendor/portable-git/etc"),
        (str(PORTABLE_GIT_DIR / "LICENSE.txt"), "vendor/portable-git"),
    ]

# #1478: `shepherd listen` のシステム音声キャプチャ（WASAPI loopback）を担う Rust CLI。
# macOS の `swift/doggies-systap` と同じ役割・同じ stdout 契約で、Windows 専用の実体。
# PortableGit と同じ 3 点セット（CI が vendor/ へ用意 → ここで datas 同梱 → ランタイムが
# frozen 解決）で運ぶ。ランタイム側の参照は `models/settings.py` の `systap_binary_path()`。
# 未取得なら同梱をスキップし、システム音声なしの listen（マイクのみ）へ degrade する。
SYSTAP_WIN_DIR = REPO_ROOT / "vendor" / "doggies-systap"
systap_datas = []
if platform.system() == "Windows" and SYSTAP_WIN_DIR.is_dir():
    systap_datas = [(str(SYSTAP_WIN_DIR / "doggies-systap.exe"), "vendor/doggies-systap")]

# #2119: Windows の office shim（``rhodopsin``）の起動口（``rust/doggies-shim``）。Windows の
# ``CreateProcess`` は拡張子なしの名前に ``.exe`` しか補わないので、``subprocess.run(["rhodopsin", …])``
# が見つけられるのは exe だけである。systap と同じ 3 点セット（CI が vendor/ へ用意 → ここで datas 同梱 →
# ランタイムが frozen 解決）で運ぶ。ランタイム側の参照は ``services/husky_office.py`` の
# ``shim_launcher_path()``。未取得なら同梱をスキップし、preflight が ``rhodopsin`` の欠落を予告する。
SHIM_WIN_DIR = REPO_ROOT / "vendor" / "doggies-shim"
shim_datas = []
if platform.system() == "Windows" and SHIM_WIN_DIR.is_dir():
    shim_datas = [(str(SHIM_WIN_DIR / "doggies-shim.exe"), "vendor/doggies-shim")]

# #2900: 同梱 rhodopsin（PPTX → PNG の描画 CLI。rust/doggies-rhodopsin が上流を固定 rev で依存）。
# systap / shim と同じ 3 点セットだが、**macOS / Windows の両方**で同梱する初めての crate。
# ランタイム側の参照は `services/husky_office.py` の `rhodopsin_binary_path()`（`paths.rhodopsin_vendor_dir()`）。
# 未取得なら同梱をスキップし、preflight / doctor env が rhodopsin を not_built と報告する。
RHODOPSIN_DIR = REPO_ROOT / "vendor" / "rhodopsin"
rhodopsin_datas = []
if platform.system() in ("Windows", "Darwin") and RHODOPSIN_DIR.is_dir():
    rhodopsin_datas = [(str(RHODOPSIN_DIR), "vendor/rhodopsin")]

# #1557: 保存済み音声のファイル転写（`shepherd ingest`）が使う Apple SpeechAnalyzer CLI。
# systap と同じ 3 点セット（CI が vendor/ へ用意 → ここで datas 同梱 → ランタイムが frozen
# 解決）で運ぶ。ランタイム側の参照は `services/speech_analyzer.py` の `find_binary()`。
# 同梱しないと配布ビルドの macOS 利用者は常に whisper-cli 側へ落ちる（`make speech` は
# 開発者しか実行しないため）ので、CI 側は smoke test で欠落を落とす。SpeechAnalyzer は
# .app バンドルを要求するのでバンドルごと同梱する（onefile 展開時も実行ビットは保たれる）。
SPEECH_MAC_DIR = REPO_ROOT / "vendor" / "doggies-speech"
speech_datas = []
if platform.system() == "Darwin" and SPEECH_MAC_DIR.is_dir():
    speech_datas = [(str(SPEECH_MAC_DIR / "doggies-speech.app"), "vendor/doggies-speech/doggies-speech.app")]

# husky スキルの分析・描画スクリプトは `doggies tool exec --python` 経由で同梱
# インタプリタ上で実行される（#1148）。スクリプトは scipy.stats 等の任意サブモジュール
# を import するが、scipy/pandas は lazy loading のため modulegraph の静的解析では
# 到達しない。ルートでなく全サブモジュールを hiddenimports で同梱する（パッケージ
# 本体は core dependencies として pyproject.toml に既収載）。tests 配下は実行時に
# 不要なので除外してサイズ増を抑える。
# stellar:debt(test) CI smoke（desktop-sidecar-ci.yml）の import 一覧はこのリストの
# 手動コピー。upgrade: CI がこのリストを単一ソースとして読み smoke を生成する
ANALYSIS_RUNTIME_PACKAGES = [
    "pandas",
    "numpy",
    "scipy",
    "matplotlib",
    "openpyxl",
    "pptx",
    "lxml",
    "yaml",
    "markitdown",
]


def _without_tests(name: str) -> bool:
    return ".tests" not in name and ".conftest" not in name


analysis_runtime_hiddenimports = [
    submodule
    for package in ANALYSIS_RUNTIME_PACKAGES
    for submodule in collect_submodules(package, filter=_without_tests)
]

# connector（通知の外部部品。#2495）は `tool exec --python` で同梱インタプリタ上の別プロセスとして
# 動き、自分の依存を持ち込めない。connector 向けの同梱ライブラリ（#2495 D1）は、doggies 本体が
# import しなくても同梱されるよう hiddenimports で宣言する。cryptography は LINE WORKS connector の
# RS256 署名（Service Account の JWT）に使う（#2494）。署名に要るモジュールだけを挙げる。
# stellar:debt(test) CI smoke（desktop-sidecar-ci.yml の connector runtime）はこの一覧の手動コピー。
CONNECTOR_RUNTIME_MODULES = [
    "cryptography.hazmat.primitives.serialization",
    "cryptography.hazmat.primitives.hashes",
    "cryptography.hazmat.primitives.asymmetric.rsa",
    "cryptography.hazmat.primitives.asymmetric.padding",
]

# markitdown（`-m markitdown` でのテンプレ構造確認）は magika のモデルデータを
# 実行時に読む。collect_submodules はモジュールしか集めないため data を明示同梱する
# （欠けると frozen で MagikaError: model dir not found。実機確認済み）。
analysis_runtime_datas = collect_data_files("magika")

# #3637: Codex backend の CLI（`openai-codex-cli-bin`、import 名 `codex_cli_bin`）。SDK は
# `codex_cli_bin.bundled_codex_path()` で、パッケージ直下の `codex-package.json` と `bin/codex(.exe)` を
# 要求し、`codex-path/`（rg）と `codex-resources/` も同じ配置から引く。modulegraph は `__init__.py`
# しか拾わないので、配置のまま datas で同梱する（欠けると配布版だけ FileNotFoundError で Codex が
# 起動しない）。Claude CLI と同じく必須の同梱物なので、ビルド環境に揃っていなければここで落とす
# （collect_data_files は見つからなくても警告して空を返すため、それだけには頼らない）。
# 同梱できたかは frozen 側の smoke（scripts/smoke-codex-runtime.sh）が CI と release で確かめる。
try:
    import codex_cli_bin

    _codex_cli_entry = codex_cli_bin.bundled_codex_path()
except (ImportError, FileNotFoundError) as error:
    raise SystemExit(f"doggies-desktop.spec: Codex CLI（openai-codex-cli-bin）を同梱できない: {error}") from error
codex_cli_bin_datas = collect_data_files("codex_cli_bin", include_py_files=False)
_codex_cli_dir = codex_cli_bin.bundled_package_dir()
_codex_cli_collected = {Path(src).resolve() for src, _dest in codex_cli_bin_datas}
for _required in (_codex_cli_dir / codex_cli_bin.PACKAGE_METADATA_FILENAME, _codex_cli_entry):
    if _required.resolve() not in _codex_cli_collected:
        raise SystemExit(f"doggies-desktop.spec: Codex CLI の同梱物を集められない: {_required}")

# 会議後の文字起こしの実行基盤 transcribe.cpp（#3170）。doggies の処理の中に読み込む。
# 実体（native の部品）は `transcribe-cpp-native` が entry point（`transcribe_cpp.native`）で名乗り出て、
# `transcribe_cpp` が版と ABI を照合してから読み込む。frozen でもこの仕組みが働くよう、
# - 両方の dist-info（entry point と版）を `copy_metadata` で同梱する
# - native の部品を `transcribe_cpp_native/_native/` の配置のまま同梱する（descriptor がこの場所を返す）
# - entry point からしか import されない `transcribe_cpp_native` を hiddenimports に足す
# GPU の部品は使わない（CPU に限る）。外せるものは下の a.binaries の絞り込みで外す。
TRANSCRIBE_CPP_DISTRIBUTIONS = ("transcribe-cpp", "transcribe-cpp-native")
transcribe_cpp_datas = [entry for dist in TRANSCRIBE_CPP_DISTRIBUTIONS for entry in copy_metadata(dist)]
transcribe_cpp_binaries = collect_dynamic_libs("transcribe_cpp_native")

# #2076: `doggies` パッケージ自身が同梱するデータファイル。PyInstaller は **Python 以外の
# パッケージ同梱物を自動収集しない**ため、宣言しないと frozen ビルドから丸ごと消える。
# `src/` を直接読む dev 経路では露見せず、配布ビルドでだけ壊れる
# （`domain/shepherd/_prompts/**.md` が欠け、議事録生成が `FileNotFoundError` で必ず失敗していた。
# 2026-09-11 に ja-JP Windows 実機で観測）。
#
# **拡張子ごとに数え上げず、パターンで包む。** テンプレートを 1 枚足すたびにここへ追随する形に
# すると、今回と同じ「宣言し忘れ」を再生産するため（#2076 意思決定 #1）。README.md も巻き込むが
# 数 KB で無視できる。
#
# この定数は `tests/test_bundle_package_data.py` が **ast で読み**、`src/doggies` 配下の非 `.py`
# 実ファイルが全件どれかに一致することを検査する。別拡張子（`.json` 等）を足すとそのテストが
# 落ちるので、ここの更新が強制される。
PACKAGE_DATA_INCLUDES = ["**/*.md", "fonts/husky/*.ttf", "fonts/husky/*.json", "fonts/husky/*.txt"]

package_datas = collect_data_files("doggies", includes=PACKAGE_DATA_INCLUDES)

a = Analysis(
    [str(REPO_ROOT / "scripts" / "_doggies_entrypoint.py")],
    pathex=[str(REPO_ROOT / "src")],
    binaries=[*transcribe_cpp_binaries],
    datas=[
        (str(CORE_DIR), "core"),
        (str(CLAUDE_SDK_DIR / "_bundled" / BUNDLED_CLI_NAME), "claude_agent_sdk/_bundled"),
        # ③ 版数表示: build_info.json を root（resolve_repo_root() 直下）へ同梱する。
        (str(BUILD_INFO_JSON), "."),
        # SBOM（#2052）: 同梱物の監査と、同梱物のライセンス告知を果たす器。
        (str(SBOM_JSON), "."),
        # 第三者ライセンスの告知（#2096）: NOTICE は root、license 本文は `licenses/`。
        # NOTICE の相対リンク（`licenses/<id>.txt`）がそのまま解決する配置にする。
        (str(NOTICES_MD), "."),
        (str(LICENSE_TEXTS_DIR), _gen_sbom.LICENSE_TEXTS_DIRNAME),
        *activation_datas,
        *portable_git_datas,
        *systap_datas,
        *shim_datas,
        *speech_datas,
        *rhodopsin_datas,
        *analysis_runtime_datas,
        *codex_cli_bin_datas,
        *transcribe_cpp_datas,
        *package_datas,
    ],
    hiddenimports=[
        *analysis_runtime_hiddenimports,
        *CONNECTOR_RUNTIME_MODULES,
        "transcribe_cpp_native",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # ビルドツールの除外。 #2159 の `gen_sbom.py --diff-bundle` が
    # 「同梱しているのに SBOM の出荷集合に無い」ものを sidecar CI の両レッグで測るように
    # なり、`uv sync --extra build` の venv から **ビルドツールが 4 件** 紛れ込んでいたことが
    # 分かった（run 35046616809 の macOS レッグ: altgraph / macholib / pyinstaller /
    # setuptools）。いずれも実行時には要らない。同梱物を減らすのが先で（憲章 3）、申告漏れを
    # allowlist で認知する形は採らない。到達経路は build/xref-doggies-desktop.html の
    # "imported by" で特定した。実行時必要性の担保は既存の smoke（--help / systap /
    # tool exec --python の analysis runtime）。
    excludes=[
        # numpy 同梱の PyInstaller hook（numpy._pyinstaller.hook-numpy）が PyInstaller.compat を
        # import し、そこから PyInstaller 本体が graph に載る。ビルド時の機構で実行時には要らない。
        "PyInstaller",
        # PyInstaller.lib.modulegraph が引く。上と一緒に落ちる。
        "altgraph",
        "macholib",
        # cffi._shimmed_dist_utils と rthook（pyi_rth_setuptools）が引く。実行時は cffi の
        # ABI モードしか使わないので不要。Dependabot alert #52（setuptools < 83.0.0）の
        # 配布物への露出もこれで消える。
        "setuptools",
        "pkg_resources",
        "_distutils_hack",
    ],
    noarchive=False,
    optimize=0,
)
# sounddevice（#2638）の PyInstaller hook は Windows で PortAudio を 2 本集める。ASIO 有効版は
# Steinberg の ASIO SDK を含み、MIT の PortAudio とライセンスが異なる。sounddevice は
# SD_ENABLE_ASIO を立てない限り素の版しか読まず、doggies は立てないので同梱しない（憲章 3）。
a.binaries = [entry for entry in a.binaries if not Path(entry[0]).name.endswith("-asio.dll")]
# transcribe.cpp（#3170）の GPU の部品。Windows の `ggml-vulkan.dll`（約 44 MB）と Linux の
# `libggml-vulkan.so` は、後から読み込まれる部品で、どの DLL / so からも静的に参照されていない
# （PE / ELF の import 表で確認）。doggies は CPU に限って使う（`services/transcribe_cpp.py`）ので
# 同梱しない。macOS の `libggml-metal.dylib` は本体が直接リンクしているので外せない（読み込むが
# 初期化はさせない）。
TRANSCRIBE_CPP_GPU_MODULES = {"ggml-vulkan.dll", "libggml-vulkan.so"}
a.binaries = [entry for entry in a.binaries if Path(entry[0]).name not in TRANSCRIBE_CPP_GPU_MODULES]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="doggies",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

# onedir の実体（#1657）。binaries / datas は exe に埋め込まず、exe の隣の `_internal/` へ
# 展開済みで置く。実行時展開が無くなるので `runtime_tmpdir` も不要になる。
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="doggies",
)

# Playwright 同梱の公式 PyInstaller フックが収集するドライバーを検証する。
# 初回ダウンロードや .local-browsers の巻き込みは許さない。
if platform.system() == "Windows":
    import subprocess

    PLAYWRIGHT_NODE = "24.15.0"
    driver = Path(DISTPATH) / "doggies" / "_internal" / "playwright" / "driver"
    if (driver / "package" / ".local-browsers").exists():
        raise SystemExit("Windows 配布物にブラウザ本体が含まれています")
    node_version = subprocess.check_output([driver / "node.exe", "--version"], text=True, timeout=30).strip()
    if node_version != "v" + PLAYWRIGHT_NODE or not (driver / "LICENSE").is_file():
        raise SystemExit(f"会議参加用 Node.js の版またはライセンスを確認してください: {node_version}")
    subprocess.run([driver / "node.exe", driver / "package" / "cli.js", "--version"], check=True, timeout=30)
    size = sum(
        f.stat().st_size for root in driver.parent.parent.iterdir()
        if root.name.split("-")[0] in {"playwright", "pyee", "greenlet"}
        for f in root.rglob("*") if f.is_file()
    )
    print(f"Windows の会議参加用追加ファイルの展開サイズ（実行ファイル内の Python コードを除く）: {size} bytes")
