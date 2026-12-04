# CycloneDX の JSON Schema（vendor 済み）

`tests/scripts/test_gen_sbom.py` の `TestCycloneDXSchema` が、生成した SBOM をこの schema で
検証する（#2160 の AC-8）。**テストはネットワークを使わない**ので、原本をそのまま置いてある。

| ファイル | 取得元 | 取得日 | sha256 |
|---|---|---|---|
| `bom-1.6.schema.json` | <https://cyclonedx.org/schema/bom-1.6.schema.json> | 2026-09-16 | `1ebcb88a2c845ecb6ff7bee7aeabdff9422cb0347f3d6875b241bd444b7e098f` |
| `spdx.schema.json` | <https://cyclonedx.org/schema/spdx.schema.json> | 2026-09-16 | `c87aa7bb5eb503d40b52ec6bf00de8045df15da7a13cea48d290cf6d36a8d2ea` |

**改変しない。** 取得したままの byte 列であることが、この検証が「CycloneDX が言っていること」
を検査している根拠になる。版を上げるときは両方を取り直し、この表の取得日と sha256 も更新する。

## 依存関係

- `bom-1.6.schema.json` は Draft-07 で、外部 `$ref` を 2 本持つ。
  - `spdx.schema.json` —— 有効な SPDX license id の `enum`（811 件）。`license.id` が参照するので、
    **必ず解決される**。だから一緒に vendor する。
  - `jsf-0.82.schema.json#/definitions/signature` —— `signature` キーの下でしか参照されない。
    doggies の SBOM は `signature` を出さないので**解決されない**（vendor しない）。
- どちらの `$ref` もローカルの registry で解決する（`test_gen_sbom.py` の `_cyclonedx_validator`）。

## この schema で分かること

`spdx.schema.json` が有効な SPDX id を列挙しているので、`PSF` / `PSFL` のような**存在しない id**
を機械で止められる（#2127 と #2160 で実際に踏んだ）。`LicenseRef-` は SPDX の式としては妥当だが
CycloneDX の `license.id` は受け取らないので、`license.name` へ逃がす必要があることもここで分かる。
