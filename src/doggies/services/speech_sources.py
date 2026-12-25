"""公開モデルの照会と取得。配布元のコード、任意の URL、認証情報は受け付けない。"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path

import httpx

from doggies.models import transcription as stt

HF = "https://huggingface.co"
REPO = r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}/[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}"
REV = r"[0-9a-f]{40}"
# 配布対象への登録と独立に、実装済み読み込み方式の必須ファイル名を参照する。
FORMATS = {"haas": "haas-ja-v1.5-int8", "parakeet": "parakeet-tdt-0.6b-v2-int8"}


class Refused(ValueError):
    """画面に出せる理由。URL、例外本文、ローカルパスを含めない。"""


def names(loader: str) -> tuple[str, ...]:
    return tuple(Path(stt.MODELS[k].file).name for k in stt.resolve_model_bundle(FORMATS[loader]).files)


def main_file(loader: str) -> str:
    return Path(stt.MODELS[FORMATS[loader]].file).name


def check_host(request: httpx.Request) -> None:
    url = request.url
    if (
        url.scheme != "https"
        or url.port
        or url.userinfo
        or not (url.host == "huggingface.co" or url.host.endswith((".huggingface.co", ".hf.co")))
    ):
        raise Refused("許可されていない転送先です。")


def client() -> httpx.Client:
    return httpx.Client(
        timeout=30,
        follow_redirects=True,
        max_redirects=5,
        event_hooks={"request": [check_host]},
        headers={"Accept-Encoding": "identity"},
    )


def metadata(http: httpx.Client, url: str) -> dict:
    with http.stream("GET", url) as response:
        response.raise_for_status()
        buf = bytearray()
        for chunk in response.iter_bytes():
            buf.extend(chunk)
            if len(buf) > 4_000_000:
                raise Refused("モデル情報が大きすぎます。")
        return json.loads(buf)


def inspect(source: str, revision: str = "") -> list[dict]:
    repo = source.strip().removeprefix(HF + "/").rstrip("/")
    if not re.fullmatch(REPO, repo) or (revision and not re.fullmatch(REV, revision)):
        raise Refused("公開モデルの URL または所有者/モデル名を指定してください。")
    suffix = f"/revision/{revision}" if revision else ""
    with client() as http:
        data = metadata(http, f"{HF}/api/models/{repo}{suffix}?blobs=true")
        rev = data["sha"]
        if not re.fullmatch(REV, rev) or (revision and revision != rev) or data.get("gated") or data.get("private"):
            raise Refused("公開版を特定できません。")
        card = data.get("cardData") or {}
        langs = card.get("language", [])
        languages = sorted({"ja", "en"}.intersection([langs] if isinstance(langs, str) else langs))
        if not languages:
            raise Refused("配布元の言語情報から日本語・英語への対応を確認できません。")
        tree = {s["rfilename"]: s for s in data["siblings"]}
        return _candidates(http, repo, rev, card, languages, tree)


def _candidates(http: httpx.Client, repo: str, rev: str, card: dict, languages: list[str], tree: dict) -> list[dict]:
    results = []
    for path in tree:
        if path.split("/")[-1] != "config.json":
            continue
        prefix = path[: -len("config.json")]
        if not re.fullmatch(r"(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/){0,5}", prefix):
            continue
        for loader in FORMATS:
            required = names(loader)
            if not all(prefix + name in tree for name in required):
                continue
            if len(results) >= 10 or tree[path]["size"] > 1_000_000:
                raise Refused("候補または設定ファイルが大きすぎます。")
            cfg = metadata(http, f"{HF}/{repo}/resolve/{rev}/{path}")
            if loader == "haas" and cfg.get("precision") != "int8":
                continue
            if loader == "parakeet" and cfg.get("model_type") != "nemo-conformer-tdt":
                continue
            files = _files(tree, prefix, required)
            key = "hf-" + hashlib.sha256(json.dumps([repo.lower(), rev, prefix, loader, files]).encode()).hexdigest()
            results.append(
                dict(
                    id=key,
                    repo=repo,
                    revision=rev,
                    prefix=prefix,
                    loader=loader,
                    languages=languages,
                    license=str(card.get("license") or "不明")[:120],
                    files=files,
                    size=sum(pair[0] for pair in files.values()),
                )
            )
    if not results:
        raise Refused("Haas または Parakeet の INT8 版に必要な設定・重み・語彙が揃っていません。")
    return results


def download(item: dict, root: Path, progress: Callable[[int, int], None]) -> dict[str, str]:
    done = 0
    hashes = {}
    with client() as http:
        for name, (size, expected) in item["files"].items():
            url = f"{HF}/{item['repo']}/resolve/{item['revision']}/{item['prefix']}{name}"
            sha = hashlib.sha256()
            # 小ファイルの Git blob ID と大きな重みの LFS SHA-256 を照合する。
            blob = hashlib.sha1(f"blob {size}\0".encode(), usedforsecurity=False) if len(expected) == 40 else sha
            with http.stream("GET", url) as response, (root / name).open("xb") as out:
                response.raise_for_status()
                for chunk in response.iter_bytes(512 * 1024):
                    if out.tell() + len(chunk) > size:
                        raise Refused("宣言サイズを超えています。")
                    sha.update(chunk)
                    if blob is not sha:
                        blob.update(chunk)
                    out.write(chunk)
                    done += len(chunk)
                    progress(done, item["size"])
                if out.tell() != size or blob.hexdigest() != expected:
                    raise Refused("取得ファイルのサイズまたは照合値が一致しません。")
            hashes[name] = sha.hexdigest()
    return hashes


def _files(tree: dict, prefix: str, required: tuple[str, ...]) -> dict:
    files = {}
    for name in required:
        row = tree[prefix + name]
        size = row["size"]
        sha = (row.get("lfs") or {}).get("sha256") or row["blobId"]
        if not re.fullmatch(r"[0-9a-f]{40}([0-9a-f]{24})?", sha) or not 0 < size <= 2**31 - 1:
            raise Refused("サイズまたは照合値を確認できません。")
        files[name] = [size, sha]
    return files


def is_standard(item: dict) -> bool:
    """同じ配布版を追加領域へ二重に取得しない。"""
    url = f"{HF}/{item['repo']}/resolve/{item['revision']}/{item['prefix']}{main_file(item['loader'])}"
    return any(stt.MODELS[k].url.casefold() == url.casefold() for k in stt.STANDARD_MODEL_IDS)
