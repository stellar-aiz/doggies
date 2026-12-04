"""PDF の指定ページを一時 PNG に描画し、画像のパスを標準出力へ返す。"""

import json
import os
import sys
import tempfile
from contextlib import closing
from pathlib import Path

import pypdfium2


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: render.py <pdf> <page-number>", file=sys.stderr)
        return 2
    output: Path | None = None
    try:
        number = int(sys.argv[2])
        with closing(pypdfium2.PdfDocument(Path(sys.argv[1]))) as document:
            if number < 1 or number > len(document):
                raise ValueError("page_out_of_range")
            with closing(document[number - 1]) as page:
                width, height = page.get_size()
                if width <= 0 or height <= 0 or height / width > 10:
                    raise ValueError("invalid_page_size")
                with closing(page.render(scale=1600 / width)) as bitmap:
                    with bitmap.to_pil() as image:
                        fd, name = tempfile.mkstemp(prefix="doggies-pdf-page-", suffix=".png")
                        os.close(fd)
                        output = Path(name)
                        image.save(output)
        print(json.dumps({"page": number, "image": str(output)}, ensure_ascii=False))
        return 0
    except (OSError, ValueError, pypdfium2.PdfiumError) as exc:
        if output is not None:
            output.unlink(missing_ok=True)
        print(f"PDF を画像化できません: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
