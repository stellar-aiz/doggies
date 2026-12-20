### 檻の子が親と別の版の doggies で動く（Windows、#3244）
- `confined_entrypoint{enforcement, source, path}` → 檻の子をどの実行ファイルで起動したかの記録。host 側に RunLog があればそこへ、無ければ子の run に 1 行残る（#3144）。
  - `source`: `frozen`＝凍結配布の実行ファイル自身／`runtime`＝親と同じ実行環境の `doggies.exe`／`path`＝親の実行環境に無かったので PATH の `doggies` を使った／`module`＝`python -m doggies`（成立しない。#970）。
  - `source: path` なら **子が親と別の実行環境の doggies で動いた（版が違いうる）**。子の `summary.json` の `build.git.commit` を親の版と見比べ、違えば、変更した指示やコマンドが子に届いていないことが症状の原因になりうる（`No such command` もこれで起きる）。host の stderr にも同じ警告が 1 行出る。

### 檻の子に Skill が見えない・古い（Windows、#382）
- `child_skills_bridged{backend, junction, copied, unlinked}` → host の user scope skills を子の config home へどう届けたかの記録。記録先は `confined_entrypoint` と同じ。
  - `junction`: host の Skill を Skill ごとの Junction で見せた名前。子は host の現行版を読む（会話ごとのコピーは無い）。`.` で始まる entry（`.doggies` など）は渡さない。
  - `copied`: Junction を作れずコピーした名前。host の stderr に理由（OS のエラー）が 1 行出る。この Skill だけはターン開始時の写し（毎ターン作り直す）。
  - `unlinked`: 会話側から外した名前。Claude は host から消えた Skill の Junction、Codex は前の版が置いた Junction とコピー。
  - Claude で一覧に Skill が無いのに `junction` に名前があるなら、届けた後の問題（Provider の読み込み）。`junction` にも `copied` にも無ければ、host の skills に無い（install 側を見る）。
  - `backend: codex` では `junction` と `copied` は常に空。Codex は会話側の `CODEX_HOME/skills`（`.system` だけが入る）とは別に host の `~/.agents/skills` を自分で探す。Codex で Skill が見えないときは、host の skills と RunLog の skill 絞り込みを見る。
