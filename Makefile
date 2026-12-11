# このファイルは doggies 自体をビルド・開発するための開発者向けスクリプトである（#1233）。
# doggies の利用者（CLI/desktop 問わず）向けのオンボーディング手順としては使わない:
# - 重量アセット（whisper モデル・playwright chromium）の取得は `doggies shepherd setup`
#   に一本化されている（desktop の「あとで」ボタン付きセットアップモーダルの入口も同じ）。
# - Slack token 等のプロジェクト設定は desktop の SettingsPage、または
#   `doggies project settings set/get/list` で行う。
# `make install` は「doggies を開発する（この repo に手を入れる）」ための環境構築であり、
# CLI から `doggies` バイナリを叩くためだけの利用者にも `uv tool install` 部分は必要だが、
# それ以外（git hooks・テスト/lint 依存の同期・Swift ネイティブビルド）は開発者専用。
SYSTAP_DIR := swift/doggies-systap
SYSTAP_BIN := $(SYSTAP_DIR)/.build/release/doggies-systap
SYSTAP_APP := $(SYSTAP_DIR)/.build/release/doggies-systap.app

WINDOWS_PREFLIGHT_SCRIPT := scripts/windows-preflight.ps1
WINDOWS_SYSTAP_SCRIPT := scripts/systap-windows.ps1
WINDOWS_SHIM_SCRIPT := scripts/shim-windows.ps1
WINDOWS_INSTALL_SCRIPT := scripts/install-windows.ps1
WINDOWS_DESKTOP_PREPARE_SCRIPT := scripts/desktop-prepare-windows.ps1
WINDOWS_DESKTOP_CHECK_SCRIPT := scripts/desktop-sidecar-check-windows.ps1
WINDOWS_DESKTOP_SCRIPT := scripts/desktop-windows.ps1

RHODOPSIN_MANIFEST := rust/doggies-rhodopsin/Cargo.toml
RHODOPSIN_BIN := rust/doggies-rhodopsin/target/release/rhodopsin
RHODOPSIN_VENDOR := vendor/rhodopsin
WINDOWS_RHODOPSIN_SCRIPT := scripts/rhodopsin-windows.ps1

SPEECH_DIR := swift/doggies-speech
SPEECH_BIN := $(SPEECH_DIR)/.build/release/doggies-speech
SPEECH_APP := $(SPEECH_DIR)/.build/release/doggies-speech.app

.PHONY: install install-windows systap systap-windows systap-windows-ensure shim-windows rhodopsin rhodopsin-windows windows-preflight speech doggies desktop-prepare-windows desktop-prepare desktop-dev desktop-build desktop-build-fat release desktop-sidecar-check install-hooks lint update-deps clean reset purge

install: systap speech rhodopsin doggies install-hooks

speech:
	@if [ "$$(sw_vers -productVersion | cut -d. -f1)" -ge 26 ]; then \
		(cd $(SPEECH_DIR) && swift build -c release); \
		mkdir -p $(SPEECH_APP)/Contents/MacOS; \
		cp $(SPEECH_BIN) $(SPEECH_APP)/Contents/MacOS/; \
		cp $(SPEECH_DIR)/Info.plist $(SPEECH_APP)/Contents/; \
	else \
		echo "speech: skipped (macOS 26+ required, found $$(sw_vers -productVersion))"; \
	fi

# #2900: 同梱 rhodopsin（PPTX → PNG）。wrapper crate を cargo でビルドして vendor/ へ写す（CI と同じ置き場）。
# cargo の無い開発機では skip する（doctor env が rhodopsin を not_built と出す。install は止めない）。
rhodopsin:
	@if command -v cargo >/dev/null 2>&1; then \
		cargo build --release --locked --manifest-path $(RHODOPSIN_MANIFEST); \
		mkdir -p $(RHODOPSIN_VENDOR); \
		cp $(RHODOPSIN_BIN) $(RHODOPSIN_VENDOR)/rhodopsin; \
		$(RHODOPSIN_VENDOR)/rhodopsin --version; \
	else \
		echo "rhodopsin: skipped (cargo not found; doctor env reports rhodopsin as not_built)"; \
	fi

systap:
	cd $(SYSTAP_DIR) && swift build -c release
	mkdir -p $(SYSTAP_APP)/Contents/MacOS
	cp $(SYSTAP_BIN) $(SYSTAP_APP)/Contents/MacOS/
	cp $(SYSTAP_DIR)/Info.plist $(SYSTAP_APP)/Contents/

# Windows の system audio sidecar は Rust/WASAPI 実装を使う。Windows 固有の
# preflight・quoting・filesystem 操作は PowerShell 側へ閉じ込め、既存 macOS の
# `systap` target には分岐を持ち込まない。
windows-preflight:
	pwsh -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $(WINDOWS_PREFLIGHT_SCRIPT)

systap-windows:
	pwsh -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $(WINDOWS_SYSTAP_SCRIPT)

# Windows の開発bootstrap。macOS向けinstallとは分離する。git hooks は両 OS 共通の install-hooks で入れる（#3046）。
shim-windows:
	pwsh -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $(WINDOWS_PREFLIGHT_SCRIPT) -Scope Systap
	pwsh -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $(WINDOWS_SHIM_SCRIPT)

# #2900: Windows の同梱 rhodopsin。systap-windows と同じく cargo で作り vendor\rhodopsin\ へ写す。
rhodopsin-windows:
	pwsh -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $(WINDOWS_PREFLIGHT_SCRIPT) -Scope Systap
	pwsh -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $(WINDOWS_RHODOPSIN_SCRIPT)

install-windows: windows-preflight systap-windows shim-windows rhodopsin-windows install-hooks
	pwsh -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $(WINDOWS_INSTALL_SCRIPT)

doggies:
	# --extra dev はテスト/lint依存（pytest/ruff/pyright等）。本ターゲットは開発者向けの
	# ため、CLI-onlyな利用者向けに削ぎ落とす必要はない（#1233）。
	uv sync --locked --extra browser --extra dev
	uv run --no-sync python scripts/report_python_environment.py --extras dev,browser
	# 独立した CLI 環境も、追加 extras と推移依存を含む同じ lock の固定集合を使う。
	@requirements=$$(mktemp); trap 'rm -f "$$requirements"' EXIT; \
	uv export --locked --extra browser --no-emit-project --no-hashes --output-file "$$requirements" && \
	uv tool install . -e --force --with-requirements "$$requirements" --constraints "$$requirements" && \
	tool_dir=$$(uv tool dir) && "$$tool_dir/doggies/bin/python" scripts/report_python_environment.py --extras browser --requirements "$$requirements"
	# whisper モデル・playwright chromium 等の重量アセット取得は `doggies shepherd setup`
	# に一本化した（#1233。旧来はここで whisper モデル取得 / playwright install chromium /
	# chromium smoke test を直接実行していた）。初回 `shepherd listen`/`join` 実行時、
	# または desktop の「あとで」ボタン付きセットアップモーダルから取得される。

# desktop（./desktop/, Tauri v2）は Node + Rust ツールチェーンを要求するため、
# desktop 開発に関わらない contributor に強制しないよう `install` の依存には含めない
# 独立オプトインとする（#949 意思決定 #5）。systap/speech と同じ「ターゲット内部で
# cd する」パターンを踏襲し、repo root から直接 `make desktop-dev`/`make desktop-build`
# で操作できるようにする。
# resources（tauri.conf.json: "binaries/doggies" → 同梱先 "doggies-core"）は
# desktop/src-tauri/binaries/doggies/ という PyInstaller onedir ツリーの実在を build.rs
# （tauri_build::try_build().expect(...)）が前提にする。無いと ResourcePathNotFound で
# 生の Rust panic になる。このディレクトリは .gitignore 対象（CI が release ビルド時に
# PyInstaller 出力からコピーする生成物）で worktree ごとに独立するため、新規 worktree
# では常に欠落する（#1010）。
# #1657 で onefile → onedir にしたので target triple 付きの命名は不要になった
# （externalBin の規約であって resources には無い）。
desktop-prepare-windows: systap-windows
	pwsh -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $(WINDOWS_DESKTOP_PREPARE_SCRIPT)
	$(MAKE) desktop-sidecar-check

ifeq ($(OS),Windows_NT)
desktop-sidecar-check:
	pwsh -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $(WINDOWS_DESKTOP_CHECK_SCRIPT)

systap-windows-ensure:
	pwsh -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $(WINDOWS_SYSTAP_SCRIPT) -IfStale

desktop-dev: desktop-sidecar-check systap-windows-ensure
	pwsh -NoProfile -ExecutionPolicy Bypass -File $(WINDOWS_DESKTOP_SCRIPT) -Action Dev

desktop-build: desktop-sidecar-check
	pwsh -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $(WINDOWS_DESKTOP_SCRIPT) -Action Build

# fat（本体 + 依存パックを 1 つのインストーラに固めた配布物。Windows x64 のみ。起動時に利用の許諾を求める）。
# 同梱 core の作り直し・依存パックの用意・tauri build を scripts/desktop-windows.ps1 がまとめて行う。
desktop-build-fat:
	pwsh -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $(WINDOWS_DESKTOP_SCRIPT) -Action BuildFat
else
desktop-sidecar-check:
	@case "$$(rustc --print host-tuple 2>/dev/null)" in \
	  "") echo "desktop-sidecar-check: rustc が見つかりません。Rust toolchain をインストールしてください"; exit 1 ;; \
	  *windows*) ext=".exe" ;; \
	  *) ext="" ;; \
	esac; \
	tree="desktop/src-tauri/binaries/doggies"; \
	if [ ! -x "$$tree/doggies$$ext" ]; then \
	  common_git_dir=$$(git rev-parse --git-common-dir); \
	  case "$$common_git_dir" in /*) : ;; *) common_git_dir="$$PWD/$$common_git_dir" ;; esac; \
	  main_root=$$(cd "$$common_git_dir/.." && pwd); \
	  echo "desktop-sidecar-check: 同梱 doggies core（onedir ツリー）が見つかりません: $$tree/doggies$$ext"; \
	  echo "  tauri の resources は、release ビルドでこのツリーの実在を前提にします。.gitignore 対象（生成物）のため新しい clone / worktree には無く、make desktop-build は先に作り直します。"; \
	  echo "  開発の起動（make desktop-dev）は、このツリーを要求しません。"; \
	  echo "  対処: make desktop-prepare（PyInstaller でビルドして置く）"; \
	  if [ "$$main_root" != "$$PWD" ] && [ -x "$$main_root/$$tree/doggies$$ext" ]; then \
	    echo "  または main checkout からコピー:"; \
	    echo "    mkdir -p desktop/src-tauri/binaries"; \
	    echo "    cp -R $$main_root/$$tree desktop/src-tauri/binaries/"; \
	  fi; \
	  exit 1; \
	fi

# macOS / Linux で同梱 core を作り直す入口（Windows の desktop-prepare-windows の対、#51）。
# 中身は scripts/desktop-prepare.sh。同梱 core が要るのは release と同じ中身を作る
# desktop-build だけで、desktop-dev は呼ばない（下の desktop-dev のコメント）。
desktop-prepare:
	./scripts/desktop-prepare.sh
	$(MAKE) desktop-sidecar-check

# worktree（隔離開発）では desktop dev server の port を env_provisioner
# （scripts/env-provision）が <id>（worktree dir basename）単位で予約した port に
# 差し替える。複数 worktree で `make desktop-dev` を並列実行しても port が衝突しない
# （#1042）。tauri.conf.json は書き換えず、tauri CLI の -c（インライン config merge）で
# devUrl / beforeDevCommand を上書きする。あわせて provision が払い出す fixture HOME
# （fixtures.desktop_home、~/.doggies/config/projects.json 相当・#1225）を
# VITE_DOGGIES_FIXTURE_HOME として注入する。desktop（lib/doggies.ts の spawnDoggies）が
# これを doggies CLI 子プロセス（`doggies project list` 等）の env の HOME にだけ差し込み、
# `~/.doggies/config/projects.json` レジストリ（Path.home() 解決）の解決先を worktree ごと
# に隔離する。プロセス全体の HOME を差し替えないのは、`npm run tauri -- dev` 自体が
# asdf/nvm/rustup 等のバージョンマネージャ経由で node/cargo を解決しており、HOME を丸ごと
# 差し替えるとそれらのツールチェイン解決が壊れるため（#1225 実装時に asdf 環境で実測）。
# main checkout（worktree 外）では provision を呼ばず、従来通り固定 5173・fixture 注入なし
# （ユーザの実レジストリ）で起動する。
# 同梱 core（#51）: 開発の起動は同梱 core を前提にしない。開発ビルドは repo のコードを
# `uv run` で動かし、同梱 core を実行しない（desktop/src-tauri/src/core_command.rs）ので、
# 起動のたびに scripts/desktop-dev-observe.py が渡す開発専用の設定
# （desktop/src-tauri/tauri.local-dev.conf.json）が `bundle.resources` を null で外す。
# そのため desktop-sidecar-check も desktop-prepare も、ここでは呼ばない。
desktop-dev:
	@common_git_dir=$$(git rev-parse --git-common-dir); \
	if [ "$$common_git_dir" = ".git" ]; then \
	  cd desktop && npm install && python3 ../scripts/desktop-dev-observe.py launch; \
	else \
	  id=$$(basename "$$(git rev-parse --show-toplevel)"); \
	  provision_json=$$(./scripts/env-provision provision "$$id"); \
	  endpoint=$$(printf '%s' "$$provision_json" | python3 -c "import json,sys; print(json.load(sys.stdin)['endpoints']['desktop_dev'])"); \
	  fixture_home=$$(printf '%s' "$$provision_json" | python3 -c "import json,sys; print(json.load(sys.stdin)['fixtures']['desktop_home']['path'])"); \
	  port=$${endpoint##*:}; \
	  config=$$(python3 -c "import json,sys; print(json.dumps({'build':{'devUrl':sys.argv[1],'beforeDevCommand':'npm run dev -- --port '+sys.argv[2]+' --strictPort'}}))" "$$endpoint" "$$port"); \
	  echo "desktop-dev: worktree検知（id=$$id）→ $$endpoint（env_provisioner隔離、fixture HOME: $$fixture_home）"; \
	  cd desktop && npm install && VITE_DOGGIES_FIXTURE_HOME="$$fixture_home" python3 ../scripts/desktop-dev-observe.py launch --config "$$config"; \
	fi

# release と同じ中身を同梱するため、毎回 core を作り直してから tauri build する（#51）。
desktop-build: desktop-prepare
	cd desktop && npm install && npm run tauri build
endif

# リリース: 全配布先（CLI = pyproject/__init__/uv.lock、desktop = package.json/lock/
# tauri.conf.json5/Cargo.toml/Cargo.lock）の version を対話的に統一更新し、commit + tag して
# push を確認する。引数なしで現在版を提示 → 次版入力待ち → 更新 → tag → push 確認（y/n/q）。
# 非対話なら `make release VERSION=0.8.0`。人手の sed で lockfile を取りこぼす事故（#1256）を封じる。
release:
	python3 scripts/release.py $(VERSION)

# Git hooks: scripts/pre-{commit,push}.sh を呼ぶ転送スクリプトを hook の置き場に書く（#3046）。
# symlink にしない理由と、利用者の hook を上書きしない規則は scripts/install-hooks.sh が正本。
# - pre-commit: ruff check --fix + ruff format（CI lint と同じ）
# - pre-push:   push する範囲の秘密情報・顧客名の検査（gitleaks、#110）+ make lint（型検査含む）。全量テストは CI で実行
install-hooks:
	chmod +x scripts/pre-commit.sh scripts/pre-push.sh
	sh scripts/install-hooks.sh

# CI（.github/workflows/ci.yml）と同じ lint / 型検査を手元で 1 コマンドにまとめたもの（#2054）。
# 以前はこの検査列の正本が CI と scripts/pre-push.sh の 2 箇所に分かれており、受入条件に
# 「`make lint`」と書かれても実在しなかった（実行者ごとに読み替えが起きていた）。
#
# **ruff は check / format --check で、working tree を書き換えない。** pre-push.sh がこの
# target を呼ぶため、--fix にすると push の最中に手元の内容が変わり、「push した内容と手元が
# 違う」という pre-commit.sh が塞いでいる事故を push 側で再現してしまう。整形して直す役割は
# 従来どおり pre-commit.sh（ruff check --fix / ruff format）が持つ。
#
# pytest は含めない（target 名の責務に収める）。全量テストは CI で実行する。
# 検査前に dev/browser を lock から同期する。--inexact は provision の build extra を保持する。
#
# 個々の検査の由来:
# - pyright src/doggies … #636: property の () 呼び出し等の型エラー（#635）を push 前に検出する。
# - pyright scripts/uat_fixture_*.py … #3409: UAT の fixture が、改名された import や引数を
#   読んだまま壊れても気づけなかったので、0 errors を要求する。
# - check_pyright_baseline.py … #1666: tests/ のファイル単位ベースライン
#   （増えたら落ちる・減ったのに古いままでも落ちる）。
lint:
	uv sync --locked --inexact --extra dev --extra browser
	uv run --no-sync python scripts/report_python_environment.py --extras dev,browser
	uv run --no-sync ruff check .
	uv run --no-sync ruff format --check .
	uv run --no-sync pylint --disable=all --enable=too-many-lines src/doggies
	uv run --no-sync pyright src/doggies
	uv run --no-sync pyright scripts/uat_fixture_*.py
	uv run --no-sync python scripts/check_pyright_baseline.py

# 依存を 1 つ上げる: make update-deps PKG=claude-agent-sdk==0.2.166
# 依存の更新は機能変更と分け、専用ブランチ・PR で行う。宣言の変更が要るなら pyproject.toml を先に直す。
# 配布に影響する更新は、同じブランチで
#   gh workflow run desktop-sidecar-ci.yml --ref <branch> -f build_desktop=true
# も回す。型検査の失敗は baseline の件数を認め直して通さず、型の変化を直す。
update-deps:
	@test -n "$(PKG)" || { echo 'usage: make update-deps PKG=claude-agent-sdk==0.2.166' >&2; exit 1; }
	uv lock --upgrade-package $(PKG)
	$(MAKE) lint
	uv run --no-sync pytest tests/ --cov=doggies --cov-fail-under=60 -q
	git diff --stat -- pyproject.toml uv.lock

# repo ローカルの build 成果物を掃除する（安全・冪等。ホームディレクトリは触らない）。
clean:
	rm -rf $(SYSTAP_DIR)/.build .pytest_cache .ruff_cache .coverage htmlcov
	find src tests -type d -name __pycache__ -exec rm -rf {} +
	@echo "cleaned: build artifacts"

# 検証補助: doggies が provision した state（home の GGML / chromium、
# uv tool）を消し、`make install` を「素の環境」から検証できるようにする。
# 何度もテストした手元では provisioning がスキップされ fresh env の穴を見逃すため。
# リポジトリ内は触らない（それは clean）。破壊的なので必ず y/N 確認する。
# 粒度: WHAT=all|models|chromium|tool（既定 all、空白区切りで複数可）。
# 確認せず対象だけ見るには DRY=1。再取得は make install。
WHAT ?= all
reset:
	@WHAT="$(WHAT)" DRY="$(DRY)" bash scripts/reset.sh

# doggies が過去に外部へ残した stale な注入物を掃除する。
# 現状は ~/.claude/agents/ の旧アーキ agent 残骸（#467 で agent 注入は全廃したが、
# 過去に注入されたファイルは残るため #468）。今後 agents 以外の外部残骸が出た場合も
# このターゲットに集約する。
# 削除対象（doggies の犬名 prefix を持つ .md）を一覧表示し、y/N 確認の上で削除する。
# 同 prefix の自作 agent があれば、一覧で気付いて N で中止できる。
purge:
	@files=$$(ls -1 $(HOME)/.claude/agents/poodle*.md \
	                $(HOME)/.claude/agents/shepherd*.md \
	                $(HOME)/.claude/agents/hoge.md 2>/dev/null); \
	if [ -z "$$files" ]; then echo "purge: 削除対象なし"; exit 0; fi; \
	echo "以下の stale な注入 agent を削除します ($$(printf '%s\n' "$$files" | grep -c .) 件):"; \
	printf '%s\n' "$$files" | sed 's|^|  - |'; \
	printf "続行しますか? [y/N] "; read ans; \
	case "$$ans" in \
	  [yY]*) printf '%s\n' "$$files" | xargs rm -f; \
	         echo "purged: ~/.claude/agents/ の旧アーキ残骸を削除しました";; \
	  *) echo "purge: 中止しました";; \
	esac
