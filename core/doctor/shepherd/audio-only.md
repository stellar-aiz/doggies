### 音声のみの会議後処理（#2484 実機修正）

- hostで全文認識し、`.post-meeting-input.txt`を作ってから隔離子へ渡す。
  子は`--prepared-input`指定時に再認識せず、未完の入力も注意書きごと使う。
- `flush_failed`と`TargetClosedError`が停止直後に出たら、ブラウザが先に
  終了していないか確認する。Ctrl+Cはhostで処理し、Playwrightの自動終了を無効にする。
