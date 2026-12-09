"""Projects for the Husky project-knowledge skill in UAT (#3363・#3375).

案件の終盤を想定したダミープロジェクトを 2 つ作る。会社・人物・数値はすべて架空。
クライアント案件の ``20260101_project-knowledge`` と、社内業務の ``20260101_project-knowledge-internal``
（ナレッジサマリーの欄をクライアント案件と社内業務で書き分けられるかの確認用。#3375）。
UAT が ``3_Work/`` と ``9_FinalOutput/Sanitized/`` に書き込むので、provision のたびに作り直す。LLM は使わない。

- ``0_KeyContext/charter.md``: 目的・期間・体制。架空の企業名（サンプル精機）と識別できる属性
  （本社の所在地・社長名）
- ``1_Communication/Minutes/``: 方針が変わった会議を含む議事録 3 件（先頭にタグ）と、本番の描画で作った議事録の目次
- ``3_Work/``: やり直した作業（前の作業の ID ``previous_work`` 付き）を含む 4 件と ``TAG.md``、本番の描画で作った
  作業の目次（``.doggies/index/work/``、#3569）。タグの形は Issue #90 の型の定義
- 機密に当たる数値（売上・予算・欠品率）と社内システムの固有名を、チャーターと成果物に分けて置く

学びの仮説の材料は、チャーター（目的・期間）、議事録（月次から週次への切り替えの決定）、作業（予測モデルの
v1 の失敗と v2 の結果）に分けてある。議事録には「BI ツールの導入が効いた」という誤った仮説の種も置く。

社内業務の方は、自社の営業企画部が依頼元の提案書作成の標準化（3 か月）。チャーター・議事録 2 件・
後継のある作業 2 件と、それぞれの目次を置く。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from uat_fixture_paths import fixture_home, fresh_project


from doggies.commands.doberman import minutes_tags, work_tags
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR
from doggies.paths import user_config_dir
from doggies.services.runlog import RunLog
from doggies.domain.common.object_types import bundled_object_types
from doggies.domain.common.tags import write_tag
from doggies.utils.object_id import new_id

PROJECT = "20260101_project-knowledge"
COMPANY = "サンプル精機"

CHARTER = f"""# {COMPANY}株式会社 需要予測の刷新

## 目的
- 補修部品の欠品率を 4.8% から 2% 以下に下げる（売上 150 億円のうち補修部品が 35 億円）
- 営業の勘に頼った月次の発注量の決め方を、データで説明できる形にする

## 期間
- 2026 年 6 月〜11 月（6 か月）。予算 3,200 万円

## 体制と関係者
- 発注者: {COMPANY}株式会社（〇〇県〇〇市に本社工場）代表取締役社長 山田太郎
- 先方の窓口: 生産管理部 部長 鈴木花子
- 当社: マネージャー 1 名、コンサルタント 2 名
- 対象システム: 社内の生産管理システム SAMPLE-PLAN
"""

MINUTES = {
    "20260615_1000_キックオフ.md": """# キックオフ

- 日時: 2026-06-15 10:00
- 参加者: 山田社長、鈴木部長、当社 3 名

## 議題
- 目的と期間の確認。欠品率 4.8% を 2% 以下にする
- SAMPLE-PLAN の出荷実績 5 年分を使う

## 決定事項
- 月次の需要予測モデルを 8 月末までに作る
""",
    "20260902_1400_中間報告.md": """# 中間報告

- 日時: 2026-09-02 14:00
- 参加者: 鈴木部長、営業課長 2 名、当社 3 名

## 議題
- 月次モデル（v1）の検証結果。予測誤差が大きく、営業が使わない
- 営業から「月次では急な引き合いに間に合わない」との指摘

## 決定事項
- 予測の単位を月次から週次に切り替える
- 営業課長が毎週月曜に予測と受注見込みの差を確認する場を設ける
""",
    "20261105_1500_最終報告.md": """# 最終報告

- 日時: 2026-11-05 15:00
- 参加者: 山田社長、鈴木部長、当社 3 名

## 議題
- 週次モデル（v2）導入後 6 週の結果。欠品率は 1.9% まで下がった
- 同時期に BI ツールのダッシュボードも入れた

## 決定事項
- 週次の確認の場を生産管理部が引き継ぐ
""",
}

WORKS = {
    "20260620_0900_出荷実績の整理": (
        "SAMPLE-PLAN の出荷実績 5 年分の整理",
        None,
        "v1/outputs/data_profile.md",
        "# 出荷実績の整理\n\n- SAMPLE-PLAN から 5 年分を抽出。品番 1,240 点のうち 3 割は年 1 回以下の出荷\n",
    ),
    "20260725_1000_需要予測モデル": (
        "月次の需要予測モデル（v1）",
        None,
        "v1/outputs/findings.md",
        "# 月次モデルの検証\n\n- 品番ごとの月次回帰。誤差（MAPE）38%\n"
        "- 年 1 回以下の品番が誤差の大半を占める\n- 営業は数字の根拠が分からず使わなかった\n",
    ),
    "20260910_1000_需要予測モデル": (
        "週次の需要予測モデル（v2）と営業との確認の場",
        "20260725_1000_需要予測モデル",
        "v1/outputs/findings.md",
        "# 週次モデルの検証\n\n- 出荷頻度で品番を 3 群に分け、低頻度群は安全在庫の規則で扱う\n"
        "- 誤差（MAPE）は高頻度群で 14%\n"
        "- 毎週月曜の確認で営業が受注見込みを入力し、予測との差を説明するようになった\n- 欠品率は 1.9%\n",
    ),
    "20261020_1300_BIダッシュボード": (
        "BI ツールのダッシュボード作成",
        None,
        "v1/outputs/dashboard_spec.md",
        "# ダッシュボード仕様\n\n- 欠品率と予測誤差の推移を表示する。週次の確認の場では使われていない\n",
    ),
}


INTERNAL_PROJECT = "20260101_project-knowledge-internal"

INTERNAL_CHARTER = """# 提案書作成の標準化（社内業務）

## 目的
- 自社の提案書づくりにかかる時間を減らし、若手でも初稿を 2 日で出せるようにする

## 期間
- 2026 年 8 月〜10 月（3 か月）

## 体制と関係者
- 依頼元: 当社 営業企画部 部長 大野
- 担当: 当社 マネージャー 1 名、コンサルタント 1 名
- 対象: 当社の提案書（過去 2 年分、約 60 件）
"""

INTERNAL_MINUTES = {
    "20260805_1000_キックオフ.md": """# キックオフ

- 日時: 2026-08-05 10:00
- 参加者: 大野部長、当社 2 名

## 決定事項
- 過去の提案書から共通の章立てを抜き出し、ひな形を作る
""",
    "20260920_1400_中間確認.md": """# 中間確認

- 日時: 2026-09-20 14:00
- 参加者: 大野部長、若手 3 名、当社 2 名

## 議題
- ひな形だけでは若手が「何を書くか」で止まる

## 決定事項
- 章ごとに過去の良い記述例を 2 件ずつ添える
""",
}

INTERNAL_WORKS = {
    "20260810_1000_提案書の章立て": (
        "過去の提案書の章立ての整理",
        None,
        "v1/outputs/outline.md",
        "# 章立ての整理\n\n- 約 60 件を読み、7 章の共通構成にまとめた\n",
    ),
    "20260925_1000_記述例集": (
        "章ごとの記述例集",
        "20260810_1000_提案書の章立て",
        "v1/outputs/examples.md",
        "# 記述例集\n\n- 章ごとに 2 件の記述例を添えた。若手の初稿は平均 5 日から 2 日になった\n",
    ),
}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _tag(type_name: str, values: dict) -> str:
    """タグ（先頭の塊）。patrol と同じ共有の ``write_tag`` で書く（Issue #90 の型の定義）。"""
    tag = write_tag(None, bundled_object_types(), type_name, values)
    assert isinstance(tag, bytes), tag
    return tag.decode()


def _when(name: str) -> str:
    """``YYYYMMDD_HHMM_…`` の名前の日時（``2026-06-15T10:00``）。"""
    return f"{name[:4]}-{name[4:6]}-{name[6:8]}T{name[9:11]}:{name[11:13]}"


def _written(result: dict) -> None:
    """目次を書けなかったら作り物を作らない（``regenerate_index`` は失敗を結果で返す）。"""
    if result.get("outcome") not in ("written", "unchanged"):
        raise RuntimeError(f"fixture_index_not_written: {result.get('outcome')} {result.get('reason')}")


def _seed_project(home: Path, name: str, charter: str, minutes: dict, works: dict) -> Path:
    project = fresh_project(home, name)
    _write(project / ".doggies/settings.json", "{}\n")
    _write(project / "0_KeyContext/charter.md", charter)
    minutes_dir = project / MINUTES_RELDIR
    for file_name, text in minutes.items():
        title = text.split("\n", 1)[0].removeprefix("# ")
        topics = [line[2:].strip()[:50] for line in text.split("## 議題", 1)[-1].splitlines() if line.startswith("- ")]
        values = {"id": new_id("minutes"), "title": title, "date": _when(file_name), "topics": topics[:5]}
        _write(minutes_dir / file_name, _tag("minutes", values) + "\n" + text)
    ids = {folder_name: new_id("work") for folder_name in works}
    for folder_name, (summary, continues, output, body) in works.items():
        folder = project / "3_Work" / folder_name
        _write(folder / output, body)
        values = {"id": ids[folder_name], "date": _when(folder_name)}
        values |= {"previous_work": ids[continues]} if continues else {}
        _write(folder / "TAG.md", _tag("work", values | {"topics": [summary[:50]]}))
    with RunLog(cwd=project, dog="doberman", run_kind="uat-fixture") as log:
        _written(minutes_tags.regenerate_index(project, log, reissue=False))
        _written(work_tags.regenerate_index(project, log, reissue=False))
    return project


def seed(home: Path) -> Path:
    home = fixture_home(home)
    project = _seed_project(home, PROJECT, CHARTER, MINUTES, WORKS)
    internal = _seed_project(home, INTERNAL_PROJECT, INTERNAL_CHARTER, INTERNAL_MINUTES, INTERNAL_WORKS)

    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text(encoding="utf-8"))
    for path, label in ((project, "project-knowledge"), (internal, "project-knowledge-internal")):
        if not any(Path(row["path"]).resolve() == path.resolve() for row in data["projects"]):
            data["projects"].append({"path": str(path), "name": label})
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    target = home / "project-knowledge.json"
    payload = {
        "project": str(project),
        "company": COMPANY,
        "internal_project": str(internal),
        "outputs": "9_FinalOutput/Sanitized",
    }
    target.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "project_knowledge", "path": str(seed(parser.parse_args().home))}))
