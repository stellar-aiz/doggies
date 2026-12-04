### 檻の子が親と別の版の doggies で動く（Windows、#3244）
- `confined_entrypoint{enforcement, source, path}` → 檻の子をどの実行ファイルで起動したかの記録。host 側に RunLog があればそこへ、無ければ子の run に 1 行残る（#3144）。
  - `source`: `frozen`＝凍結配布の実行ファイル自身／`runtime`＝親と同じ実行環境の `doggies.exe`／`path`＝親の実行環境に無かったので PATH の `doggies` を使った／`module`＝`python -m doggies`（成立しない。#970）。
  - `source: path` なら **子が親と別の実行環境の doggies で動いた（版が違いうる）**。子の `summary.json` の `build.git.commit` を親の版と見比べ、違えば、変更した指示やコマンドが子に届いていないことが症状の原因になりうる（`No such command` もこれで起きる）。host の stderr にも同じ警告が 1 行出る。
