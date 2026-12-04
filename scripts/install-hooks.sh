#!/bin/sh
# git の pre-commit / pre-push に、この checkout の scripts/pre-*.sh を呼ぶ転送スクリプトを置く（#3046）。
# symlink にしないのは、Windows（core.symlinks=false）では `ln -s` がコピーになり、scripts/ を
# 更新しても hook が古いまま残るため。利用者が手で置いた hook は書き換えずに exit 1 で止める。
set -eu

MARKER="doggies hook forwarder (make install-hooks, #3046)"
hooks_dir=$(git rev-parse --git-path hooks)

# core.hooksPath が repo の外（複数 repo で共有する置き場）を指していたら入れない。入れると、
# その置き場を使う別 repo でも commit / push のたびに、その repo の scripts/ が実行されてしまう。
mkdir -p "$hooks_dir"
case "$(cd "$hooks_dir" && pwd -P)/" in
"$(cd "$(git rev-parse --git-common-dir)" && pwd -P)"/*) ;;
*)
	echo "install-hooks: hook の置き場 $hooks_dir が この repo の外にあるため、入れずに止めました（core.hooksPath を確認してください）。" >&2
	exit 1
	;;
esac

# doggies が置いたもの（無い / scripts/ への symlink / 目印つき / scripts/ と同じ中身のコピー）か。
is_ours() {
	hook="$hooks_dir/$1"
	if [ -L "$hook" ]; then
		case "$(readlink "$hook")" in *scripts/"$1".sh) return 0 ;; *) return 1 ;; esac
	fi
	[ ! -e "$hook" ] || grep -qF "$MARKER" "$hook" || cmp -s "$hook" "scripts/$1.sh"
}

refused=""
for name in pre-commit pre-push; do
	is_ours "$name" || refused="$refused
  $hooks_dir/$name"
done
if [ -n "$refused" ]; then
	echo "install-hooks: doggies が置いたものではない hook があるため、書き換えずに止めました:$refused" >&2
	echo "  残したい場合は別名へ退避し（例: mv <hook> <hook>.local）、make install-hooks を再実行してください。" >&2
	exit 1
fi

for name in pre-commit pre-push; do
	hook="$hooks_dir/$name"
	rm -f "$hook" # symlink のまま書くと scripts/ 側を上書きする
	# git は hook を作業ツリーの root で起動するので、worktree ならその worktree の scripts/ が走る。
	cat >"$hook" <<EOF
#!/bin/sh
# $MARKER
exec ./scripts/$name.sh "\$@"
EOF
	chmod +x "$hook"
	echo "installed: $hook -> scripts/$name.sh"
done
