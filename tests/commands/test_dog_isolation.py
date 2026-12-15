"""犬ごとのスコープ分離を import グラフで固定する（#1947 の設計原則 1 / 3）。

犬同士は project ディレクトリのファイル（議事録・``0_KeyContext/``）だけで結合し、
``commands/{dog}`` 間の Python import は 0 件でなければならない。旧 reframe verb（#1172）が
別の犬の chat verb の private シンボルを借り、verb を足すたびに複製が増えた構造（#1870 の
評価観点）を、テストで再発不能にする。共有したいものは犬名を持たない ``commands/`` 直下
（``edit_turn.py`` / ``wire_errors.py`` / ``project_stages.py``）へ出す。

``tests/services/llm/test_confinement_scope.py`` と同じく AST 走査で判定する（grep だと
docstring 内の言及まで拾う）。

犬はほかの犬を名前でも知らない（#3336）。犬の実装の文字列定数（docstring を除く）と、犬に渡す
指示文（``core/dogs/{dog}/*.md``）に、ほかの犬の名前（英字・カタカナ）を書かない。犬をまたぐ置き場や
ロックは、犬の名前を持たない共有の場所（``paths.py``・``commands/session_lock.py``）から得る。
コメントと docstring での言及は経緯の説明として残してよい。
"""

from __future__ import annotations

import ast
import textwrap
from pathlib import Path

import pytest

import doggies.commands as commands_pkg

COMMANDS_ROOT = Path(commands_pkg.__file__).resolve().parent
SRC_ROOT = COMMANDS_ROOT.parent
REPO_ROOT = Path(__file__).resolve().parents[2]

# 犬の名前（英字は大小を問わない）とカタカナ。犬パッケージ（``commands/{dog}/``）も同じ並び。
# 犬を足したらここへ 1 つ足す。
DOG_NAMES = {"shepherd": "シェパード", "husky": "ハスキー", "doberman": "ドーベルマン"}
DOGS = tuple(DOG_NAMES)


def _imported_modules(path: Path) -> list[str]:
    """モジュール内の全 import 文が参照する完全修飾モジュール名（``from x import y`` は ``x``）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.append(node.module)
    return names


def _dog_of(module: str) -> str | None:
    """``doggies.commands.{dog}...`` なら dog 名、それ以外は None。"""
    prefix = "doggies.commands."
    if not module.startswith(prefix):
        return None
    head = module[len(prefix) :].split(".", 1)[0]
    return head if head in DOGS else None


def _sources(dog: str) -> list[Path]:
    files = sorted((COMMANDS_ROOT / dog).rglob("*.py"))
    assert files, f"commands/{dog}/ に .py が無い"
    return files


@pytest.mark.parametrize("dog", DOGS)
def test_dog_package_does_not_import_other_dogs(dog: str) -> None:
    offenders = [
        f"{path.relative_to(COMMANDS_ROOT).as_posix()} -> {module}"
        for path in _sources(dog)
        for module in _imported_modules(path)
        if (other := _dog_of(module)) is not None and other != dog
    ]
    hint = "犬間 import は禁止（project のファイルで結合する。共有は commands/ 直下へ）"
    assert offenders == [], hint + ":\n" + "\n".join(offenders)


def test_shared_modules_do_not_import_dogs() -> None:
    """犬名を持たない共有モジュール（``commands/*.py``）は、どの犬にも依存しない。"""
    offenders = [
        f"{path.name} -> {module}"
        for path in sorted(COMMANDS_ROOT.glob("*.py"))
        for module in _imported_modules(path)
        if _dog_of(module) is not None
    ]
    assert offenders == [], "共有モジュールが犬へ依存している:\n" + "\n".join(offenders)


def test_react_imports_no_dog() -> None:
    """メンションに応える共通部分 ``commands/react/``（#177）は、どの犬も import しない。

    犬はコマンドとして起動する。
    """
    offenders = [
        f"{path.name} -> {module}"
        for path in sorted((COMMANDS_ROOT / "react").rglob("*.py"))
        for module in _imported_modules(path)
        if _dog_of(module) is not None
    ]
    assert offenders == [], "react が犬へ依存している:\n" + "\n".join(offenders)


def test_work_tools_import_only_doberman_records() -> None:
    """犬の名前を持たない ``commands/work/``（#3699）が import する犬は、Doberman の安全な読み書き ``records`` だけ。"""
    imported = set()
    for path in sorted((COMMANDS_ROOT / "work").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names if _dog_of(alias.name))
            elif isinstance(node, ast.ImportFrom) and node.module and _dog_of(node.module):
                prefix = f"{node.module}."
                if node.module.count(".") == 2:  # ``from doggies.commands.{dog} import x`` の x はモジュール
                    imported.update(prefix + alias.name for alias in node.names)
                else:
                    imported.add(node.module)
    assert imported == {"doggies.commands.doberman.records"}


def test_work_tools_do_not_import_dog_domains() -> None:
    """``commands/work/`` は犬の domain（``doggies.domain.{dog}``）を import しない（Issue #106）。"""
    found = set()
    for path in sorted((COMMANDS_ROOT / "work").rglob("*.py")):
        found.update(
            f"{path.name} -> {module}"
            for module in _imported_modules(path)
            if any(f"{module}.".startswith(f"doggies.domain.{dog}.") for dog in DOGS)
        )
    assert found == set()


def test_doberman_init_has_no_imports() -> None:
    """``commands/doberman/__init__.py`` は docstring のみ（re-export しない。原則 3）。"""
    tree = ast.parse((COMMANDS_ROOT / "doberman" / "__init__.py").read_text(encoding="utf-8"))
    statements = [node for node in tree.body if not isinstance(node, ast.Expr)]
    assert statements == [], "__init__.py に docstring 以外の文（import / 代入）がある"


# ---------------------------------------------------------------------------
# 名前を知らない（#3336）
# ---------------------------------------------------------------------------


def _other_dogs(dog: str, text: str) -> list[str]:
    """``text`` に現れる、``dog`` 以外の犬の名前。"""
    lowered = text.lower()
    return [other for other, kana in DOG_NAMES.items() if other != dog and (other in lowered or kana in text)]


def _docstrings(tree: ast.AST) -> set[int]:
    """モジュール・クラス・関数の先頭の文字列（docstring）の node の id。"""
    owners = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    return {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, owners)
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    }


def _named_constants(path: Path, dog: str) -> list[str]:
    """docstring 以外の文字列定数（f-string の定数部分を含む）で、ほかの犬の名前を含むもの。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    skip = _docstrings(tree)
    return [
        f"{node.lineno}: {node.value!r}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in skip
        and _other_dogs(dog, node.value)
    ]


def _implementation(dog: str) -> list[Path]:
    """犬の実装: ``commands/{dog}/``・``domain/{dog}/``・``services/{dog}_*.py``・``tui/{dog}/``。"""
    return sorted(
        [
            *(SRC_ROOT / "commands" / dog).rglob("*.py"),
            *(SRC_ROOT / "domain" / dog).rglob("*.py"),
            *(SRC_ROOT / "services").glob(f"{dog}_*.py"),
            *(SRC_ROOT / "tui" / dog).rglob("*.py"),
        ]
    )


def _prompts(dog: str) -> list[Path]:
    """犬に渡す指示文。診断の手引き（``doctor.md``）も含む（どの犬のものでもない読み方は ``core/doctor/``、#3355）。"""
    core = REPO_ROOT / "core"
    return sorted([*(core / "dogs" / dog).glob("*.md"), *(core / "doctor" / dog).glob("*.md")])


@pytest.mark.parametrize("dog", DOGS)
def test_dog_implementation_does_not_name_other_dogs(dog: str) -> None:
    offenders = [
        f"{path.relative_to(SRC_ROOT).as_posix()}:{found}"
        for path in _implementation(dog)
        for found in _named_constants(path, dog)
    ]
    hint = "犬の実装がほかの犬を名前で指している（犬をまたぐ置き場やロックは paths.py・commands/session_lock.py へ）"
    assert offenders == [], hint + ":\n" + "\n".join(offenders)


@pytest.mark.parametrize("dog", DOGS)
def test_dog_prompts_do_not_name_other_dogs(dog: str) -> None:
    prompts = _prompts(dog)
    assert prompts, f"core/dogs/{dog}/ に指示文が無い"
    offenders = [
        f"{path.name}:{number}: {line}"
        for path in prompts
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _other_dogs(dog, line)
    ]
    hint = "犬の指示文がほかの犬を名前で指している（「他の犬が作る。書き換えない」のように書く）"
    assert offenders == [], hint + ":\n" + "\n".join(offenders)


def test_name_check_flags_constants_but_not_docstrings_or_comments(tmp_path: Path) -> None:
    """検査が効いていること: 分けて書いたパスと f-string は拾い、docstring・コメント・自分の名前は拾わない。"""
    sample = tmp_path / "sample.py"
    sample.write_text(
        textwrap.dedent(
            '''\
            """Shepherd の置き場を読む。"""
            from pathlib import Path

            # shepherd のロック
            LOCK = Path(".doggies") / "shepherd"


            def where(x):
                """ハスキーと同じ形。"""
                return f"{x}/ハスキー", "doberman-own"
            '''
        ),
        encoding="utf-8",
    )
    assert sorted(_named_constants(sample, "doberman")) == ["10: '/ハスキー'", "5: 'shepherd'"]
    assert sorted(_named_constants(sample, "shepherd")) == ["10: '/ハスキー'", "10: 'doberman-own'"]
    assert _other_dogs("husky", "目次は `2_Data/INDEX.md`（Doberman が作る）") == ["doberman"]
    assert _other_dogs("husky", "目次は `2_Data/INDEX.md`（ドーベルマンが作る）") == ["doberman"]
    assert _other_dogs("husky", "目次は `2_Data/INDEX.md`（他の犬が作る。書き換えない）") == []
    assert _other_dogs("husky", "Husky が書く") == []
