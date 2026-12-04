"""PDF のページごとの文字を標準出力へ抽出する。入力は変更しない。"""

import json
import sys
from contextlib import closing
from pathlib import Path

import pypdfium2


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: extract.py <pdf>", file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    try:
        with closing(pypdfium2.PdfDocument(path)) as document:
            pages = []
            for number, page in enumerate(document, 1):
                with closing(page):
                    with closing(page.get_textpage()) as text_page:
                        pages.append({"page": number, "text": text_page.get_text_range()})
        print(json.dumps({"pages": pages}, ensure_ascii=False))
        return 0
    except (OSError, ValueError, pypdfium2.PdfiumError) as exc:
        print(f"PDF を抽出できません: {type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
