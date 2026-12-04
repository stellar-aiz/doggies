"""Cross-dog shared kernel.

CLAUDE.md「犬ごとのスコープ分離」では ``domain/common/`` を「本当に不変なもの」
専用の置き場として位置付ける。本パッケージには以下を置く:

- ``ports.py``       — 全犬共通の Protocol (``StageBackend`` / ``StageContext``
  / ``PermissionPolicy`` / ``TurnResult``)。Obj-C の delegate パターンを採用し、
  backend は ``StageContext`` に問い合わせる形で domain に依存しない
- ``permissions.py`` — 共通の ``PermissionPolicy`` 実装と Bash 評価ヘルパ
  (``NoBashPolicy`` / ``DefaultBashDenyPolicy`` / ``ReadOnlyBashPolicy`` +
  ``_DANGEROUS_PATTERNS`` + ``_is_read_only_bash``)

新規追加は「3 犬以上に共通する不変則」を満たす場合のみ。1〜2 犬の事情は
``domain/{dog}/`` に閉じる。
"""
