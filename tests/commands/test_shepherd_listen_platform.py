"""``shepherd listen`` の platform 依存ガード（#1478）。

`--stt native` は macOS 26+ の SpeechAnalyzer 実装しか無い。Windows で受理してしまうと
systap binary が引数を蹴って「起動したのに [remote] が一生出ない」になり、原因が
transcript からは読み取れない。CLI の入口で断って、`--stt whisper` へ誘導する。
"""

from __future__ import annotations

from unittest.mock import patch

from click.testing import CliRunner

from doggies.cli import cli


def _invoke(stt: str, system: str):
    """``platform.system()`` だけを差し替える。

    ``sys.platform`` をグローバルに patch すると、CLI 起動中に遅延 import される
    stdlib（ssl の Windows 証明書ストア読み込み等）まで巻き込んで壊れる。
    """
    runner = CliRunner()
    with (
        patch("doggies.services.systap.platform.system", return_value=system),
        patch("doggies.commands.shepherd.listen.run_listen") as run_listen,
    ):
        result = runner.invoke(cli, ["shepherd", "listen", "--stt", stt, "."])
    return result, run_listen


class TestNativeSttGuardOnWindows:
    def test_windows_native_is_rejected_before_the_run(self):
        """#1478-AC8: subprocess を起こす前に落とし、`--stt whisper` を案内する。 # [LOGIC]"""
        result, run_listen = _invoke("native", "Windows")
        assert result.exit_code != 0
        assert "not supported on Windows" in result.output
        assert "Use --stt whisper." in result.output
        assert "github.com" not in result.output
        run_listen.assert_not_called()

    def test_windows_whisper_is_accepted(self):
        """#1478-AC8: 既定の whisper は Windows でも通る（ガードが広すぎない）。 # [LOGIC]"""
        result, run_listen = _invoke("whisper", "Windows")
        assert result.exit_code == 0, result.output
        run_listen.assert_called_once()

    def test_macos_native_is_untouched(self):
        """macOS の native は従来どおり通る（回帰ガード）。 # [LOGIC]"""
        result, run_listen = _invoke("native", "Darwin")
        assert result.exit_code == 0, result.output
        run_listen.assert_called_once()
