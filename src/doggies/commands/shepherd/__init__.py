"""shepherd listen CLI アダプタ。

ドメインロジックはすべて ``doggies.domain.shepherd`` に寄せ、このパッケージ
は以下の責務のみを持つ:

- ``adapters.py``       — ``domain/shepherd`` の port 具体実装 (CLI 版)
- ``event_handlers.py`` — ``ShepherdEvent`` → ``ListenTUI`` dispatch
- ``post_meeting.py``   — Live を抜けた後の post-meeting コンソール flow
- ``listen.py``         — ``run_listen`` エントリポイント + wire-up
"""
