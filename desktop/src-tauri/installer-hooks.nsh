; #1275 で同梱 doggies core（doggies.exe）に git-bash を同梱したが、PyInstaller 製バイナリは
; Windows バージョンリソースを持たないため、NSIS の「新しい場合のみ上書き」判定が
; 効かず、旧バージョンからのアップグレード時に古い実体がそのまま残ることがある
; （tauri-apps/tauri#15134）。実行中のプロセスを強制終了し、既存ファイルを明示的に
; 削除してから新しいバイナリのコピーへ進むことで、確実に置き換える。
;
; #1657 で onefile → onedir にしたので、消す対象は 1 ファイルではなく resources 配下の
; ツリー全体（$INSTDIR\resources\doggies-core）になった。**ここを 1 ファイル削除のままに
; すると、版が変わって減った / 名前が変わった同梱物（dylib・_internal 配下の bundled CLI 等）が
; 旧版のまま残り、新しい版の実体と混ざる**。上書きは効くが削除は効かないため、
; ディレクトリごと落としてから入れ直す。
!macro NSIS_HOOK_PREINSTALL
  nsExec::Exec 'taskkill /F /IM doggies-desktop.exe'
  nsExec::Exec 'taskkill /F /IM doggies.exe'
  Sleep 500
  RMDir /r "$INSTDIR\resources\doggies-core"
  ; #1657 以前の版から上げたときに残る onefile 時代の実体も落とす。
  Delete "$INSTDIR\doggies.exe"
!macroend
