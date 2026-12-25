# SPDX License List の標準本文（vendor 済み）

`scripts/gen_sbom.py` の `write_notices()` が、配布物の `licenses/` へこのディレクトリの
本文をコピーする（#2096）。**生成経路はネットワークを見ない**ので、原本をそのまま置いてある。

必要な id は SBOM の `scope=required` が使う SPDX id 全部（現在 25 件）で、
**本文の無い id が現れたら生成が落ちる**（fail-closed）。更新は `python3 scripts/gen_sbom.py --refresh-license-texts`。

**改変しない。** 取得したままの byte 列であることが、この同梱が license の条件を
満たしている根拠になる。

| ファイル | 取得元 | 取得日 | sha256 |
|---|---|---|---|
| `0BSD.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/0BSD.txt> | 2026-09-17 | `e3f18c71e10d673590eb9856c1d79dd3b4b0d65404efb5e8584dbede7edd608b` |
| `Apache-2.0.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/Apache-2.0.txt> | 2026-09-17 | `074e6e32c86a4c0ef8b3ed25b721ca23aca83df277cd88106ef7177c354615ff` |
| `BSD-2-Clause.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/BSD-2-Clause.txt> | 2026-09-17 | `f32fb3b417a194167cfad068223fc975ba96c5960513a10f66a3c28720aec1df` |
| `BSD-3-Clause.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/BSD-3-Clause.txt> | 2026-09-17 | `5a93d5831e1297ab10fe643e1a631e83be392896da14ee2951285a79012df69d` |
| `BSL-1.0.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/BSL-1.0.txt> | 2026-11-01 | `84c6ef3ea9e3254a54d0acf5d3e0c61ae011b8fef7dd6940591cf060e6380a8f` |
| `CC-BY-4.0.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/CC-BY-4.0.txt> | 2026-12-25 | `d557539df68e771cc1eedcc91d13f70fca930e508d11eedcafa4b15db49e3744` |
| `CC0-1.0.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/CC0-1.0.txt> | 2026-09-17 | `a2010f343487d3f7618affe54f789f5487602331c0a8d03f49e9a7c547cf0499` |
| `GCC-exception-3.1.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/GCC-exception-3.1.txt> | 2026-09-17 | `7103d4f7f7e2f8ce10d282a05e0689637f8d6d9ef7b399d808d1da313e69b960` |
| `GFDL-1.3-or-later.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/GFDL-1.3-or-later.txt> | 2026-09-17 | `d024962f1f4966c102b40d9fd9cc834a3f0b3c1397b41444b7cd7925640dc929` |
| `GPL-2.0-or-later.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/GPL-2.0-or-later.txt> | 2026-09-17 | `aaf135472f81c5b4a0dca9367e5bb5e9750032b5bebe5442b36e4c0a47430df3` |
| `GPL-3.0-only.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/GPL-3.0-only.txt> | 2026-09-17 | `fb981668c18a279e285fc4d83fba1e836cc84dd4daa73c9697d3cfd2d8aca6e0` |
| `GPL-3.0-or-later.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/GPL-3.0-or-later.txt> | 2026-09-17 | `fb981668c18a279e285fc4d83fba1e836cc84dd4daa73c9697d3cfd2d8aca6e0` |
| `ISC.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/ISC.txt> | 2026-09-17 | `521c6f0ed8e64736684f89843d16a4df6b4b7449acbcfc6ca6630a3037ca8c53` |
| `LGPL-2.1-only.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/LGPL-2.1-only.txt> | 2026-09-17 | `5749785c8bdefafcb5d798270ed0a967036fe2ca63dcedade1627565dfef81d2` |
| `LGPL-2.1-or-later.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/LGPL-2.1-or-later.txt> | 2026-09-17 | `5749785c8bdefafcb5d798270ed0a967036fe2ca63dcedade1627565dfef81d2` |
| `LGPL-3.0-or-later.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/LGPL-3.0-or-later.txt> | 2026-09-17 | `996af0513df21f7496288951c41428a03c174e9e4a9d63665c57d670f845ccb1` |
| `LLVM-exception.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/LLVM-exception.txt> | 2026-09-17 | `e34c58338bd89d43e709e226610d8f32b3e3c47f4ad9a99a8dc1d4ac7842488e` |
| `MIT.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/MIT.txt> | 2026-09-17 | `b05785f9f18e6716bab63424b11454513b9943a222595b70411009202fc592b5` |
| `MIT-0.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/MIT-0.txt> | 2026-09-17 | `59746d6285ffa44bfc7ecada352aa5d6a20dc8eab418a60ce091cc739012c135` |
| `MIT-CMU.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/MIT-CMU.txt> | 2026-09-17 | `9454a04f14e2a889b3f08bd9973f39889378cb5bbb64008533c36ea685cda936` |
| `MPL-2.0.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/MPL-2.0.txt> | 2026-09-17 | `66a3107d5ad6a058aab753eaac2047ccb2ed0e39465dd0fe5844da3e300d5172` |
| `PSF-2.0.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/PSF-2.0.txt> | 2026-09-17 | `ab745c5061d1dea43a3885e5b4b6befc7e983954954775c5736debeefcdfd89b` |
| `Unicode-3.0.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/Unicode-3.0.txt> | 2026-09-17 | `f7db81051789b729fea528a63ec4c938fdcb93d9d61d97dc8cc2e9df6d47f2a1` |
| `Unlicense.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/Unlicense.txt> | 2026-09-17 | `0bdebfeda07d45dada625ae1317c6f833186e798b171d0db640bcf32e92a8240` |
| `Zlib.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/Zlib.txt> | 2026-09-17 | `bfb1112d49db5b1daecdfef24bd7e2f3ea0bafb33aa67aa0ab51e2bf8407c03d` |

| `OFL-1.1.txt` | <https://raw.githubusercontent.com/spdx/license-list-data/main/text/OFL-1.1.txt> | 2026-10-09 | `8eea8287e5876b539670cadb82e99f9a7afddec6f6730811be1daf25d2e9bcfd` |
