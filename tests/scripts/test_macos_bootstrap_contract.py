"""macOS 開発者 bootstrap の静的契約（#2117）。``test_windows_bootstrap_contract.py`` と対を成す。

守りたいのは 2 つ。**macOS の手順書が在り、必要な項目を落としていないこと**と、
**doggies が利用者アカウント全体に効く macOS 設定を黙って書き換えないこと**である。

後者が本体である。効く範囲が doggies の外——その端末を使う人の全アプリ——の設定は、``make install`` に
混ぜない（2026-09-12 の決定。きっかけだった LibreOffice のクラッシュダイアログ抑止の案内は #2946 で消えた）。
"""

from __future__ import annotations

import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
MACOS_SETUP = REPO_ROOT / "docs" / "macos_development_setup.md"
DOCS_README = REPO_ROOT / "docs" / "README.md"


def _tracked_files_containing(pattern: str, *, exclude: tuple[str, ...] = ()) -> list[str]:
    """``pattern`` を含む追跡ファイルを repo 相対パスで返す。

    pre-push フックは ``GIT_DIR`` を common dir に設定して hook を起こすので、これを
    素通しすると ``git grep`` が main checkout を見にいき、この worktree の変更を検査
    しないまま「見つからない」を返す。``GIT_*`` の scrub は ``tests/conftest.py`` の
    ``isolate_git_env``（autouse fixture、#2239）に一本化したため、ここでは呼び出し元の
    ``os.environ`` をそのまま継承すればよい。
    """
    found = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "grep", "-l", pattern, "--", ".", *(f":(exclude){path}" for path in exclude)],
        capture_output=True,
        text=True,
    )
    return found.stdout.split()


class TestMacosDeveloperSetup:
    def test_guide_exists_with_guide_frontmatter(self) -> None:
        """``docs/macos_development_setup.md`` が ``kind: guide`` で在る。 # [LOGIC] AC-6

        ``docs/README.md`` の規約で、手順書は「今のコードで正しいことが求められる」側の
        frontmatter を持つ（``docs/history/`` の記録とは寿命が違う）。
        """
        assert MACOS_SETUP.exists()
        assert MACOS_SETUP.read_text(encoding="utf-8").startswith("---\nkind: guide\n---\n")

    def test_guide_covers_make_install_without_libreoffice(self) -> None:
        """``make install`` の前提が書かれ、LibreOffice は要求しない（#2946）。 # [LOGIC]"""
        text = MACOS_SETUP.read_text(encoding="utf-8")

        assert "make install" in text
        assert "libreoffice" not in text.lower()

    def test_guide_does_not_ask_for_poppler(self) -> None:
        """手順書は Poppler を要求しない（#2119 / #2946）。 # [LOGIC]"""
        text = MACOS_SETUP.read_text(encoding="utf-8")

        assert "brew install poppler" not in text

    def test_guide_documents_the_serial_escape_hatch(self) -> None:
        """並列実行を直列へ戻す手段（``-n0``）が書かれている。 # [LOGIC]

        並列実行下では ``-s`` も ``pdb`` も効かない。逃げ道を知らないと、対話デバッグを
        したい開発者が ``addopts`` ごと消しにかかる。
        """
        assert "-n0" in MACOS_SETUP.read_text(encoding="utf-8")

    def test_guide_is_listed_in_the_docs_index(self) -> None:
        """``docs/README.md`` の手順書一覧から辿れる。 # [LOGIC]

        README 側の案内は ``test_windows_bootstrap_contract`` の
        ``test_readme_documents_platform_specific_developer_paths`` が両 OS 分まとめて持つ。
        """
        assert "macos_development_setup.md" in DOCS_README.read_text(encoding="utf-8")


class TestInstallLeavesGlobalMacosSettingsAlone:
    """``make install`` の連鎖が macOS のグローバル設定を書かないこと。

    検査範囲は**実行面**（``Makefile`` と ``scripts/`` / ``src/`` が実際に走らせるもの）で、
    ``docs/`` と ``tests/`` は除く。手順書は利用者に ``defaults write`` を**勧める**し、この
    テスト自身もその綴りを持つ。勧めること・語ることと、黙って実行することの違いが
    この Issue の判断そのものなので、語っている側まで禁じると検査が自分に噛みつく。
    """

    def test_no_executable_file_writes_macos_user_defaults(self) -> None:
        """``defaults write`` を持つ実行面の追跡ファイルが 1 つも無い。 # [LOGIC] AC-7

        ``make install`` は ``systap speech rhodopsin doggies install-hooks`` の連鎖で、
        それぞれが ``scripts/`` や ``src/`` へ降りていく。Makefile だけを見る検査は、
        その先に 1 行足されたらすり抜ける。``com.apple.CrashReporter`` だけを禁じるのも
        同じ理由で足りない——posture は「doggies は doggies の中だけを構築する」であって、
        あの domain 名はその一例にすぎない。
        """
        offenders = _tracked_files_containing("defaults write", exclude=("docs", "tests"))

        assert offenders == [], f"defaults write を持つ実行面のファイル: {offenders}"

    def test_the_search_actually_reaches_this_worktree(self) -> None:
        """検査が空振りで緑になっていないこと。 # [LOGIC]

        ``git grep`` は呼び出し元の ``GIT_DIR`` 等に引きずられて別の worktree を見にいく
        （pre-push フックの環境が実際にそうなる）。その状態では「見つからない」と
        「見ていない」が区別できず、上の検査が理由もなく緑になる。手順書だけが持つ綴りで
        探索先がこの worktree であることを確かめる。
        """
        assert "docs/macos_development_setup.md" in _tracked_files_containing("xcode-select --install")
