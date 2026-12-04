@desktop
Feature: desktop の画面（macOS）
  desktop の開発用ビルドを、試験用の HOME（env provisioner の fixture）で起動し、画面を操作する。
  埋め込みの WebDriver の窓口（feature webdriver）を使うので、OS から合成の入力は送らない。

  Background:
    Given 試験用の HOME で desktop を起動している
    And セットアップの案内が出ていれば「あとで」で閉じる

  @desktop_project_list
  Scenario: 試験用の HOME に登録したプロジェクトの名前が一覧に出る
    Then プロジェクトの一覧に次の名前が出る
      | chat-scroll-0 | chat-scroll-1 | memory-editor |

  @desktop_select_project
  Scenario: プロジェクトを選ぶと、見出しと一覧の選択がそのプロジェクトに変わる
    When プロジェクトの一覧で「chat-scroll-1」を選ぶ
    Then 画面上部の見出しに「chat-scroll-1」が出る
    And 一覧の「chat-scroll-1」が選択中になる
