"""段 ``track``（足跡をたどる）: 会話の記録から、繰り返し頼まれているのに目次が無い探し物の候補を見つける（#3551）。

ここは入出力を持たない部分: 会話を選んで切り詰める・依頼文を組む・LLM の出力の schema・根拠を確かめる・
候補のファイル（``track.json``）をまとめ直す。LLM は候補の題・頼み・根拠の会話の別名・型・物（名前と当てる言葉）だけを
返し、根拠の件数と期間は機械が数える。上限の値は Issue の推定値（使ってから見直す）。

- 物の名前と当てる言葉は、目次で実際に使われている話題から選ばせる（Issue #93）。依頼文に話題を件数の多い順に
  ``MAX_TOPICS`` まで載せ、機械は話題に（``normalize`` 後に）完全一致しない当てる言葉を落とし、名前も当てる言葉も話題に
  当たらない物を落とし、物の残らない候補を落とす（``no_topics``）。名前は話題でなくてよい
- 形の版 ``FORMAT`` が前の版（``terms`` の候補）のファイルは、候補と分析済みの印を捨て、断った候補と見直しを残して
  読み替える（``validate``）。次の週次の自動整備で候補を作り直す

- 会話は最後の発言が直近 ``WINDOW_DAYS`` 日のものを新しい順に ``MAX_CONVERSATIONS`` まで。1 会話は先頭の
  ``MAX_REQUESTS_PER_CONVERSATION`` 発言、1 発言は先頭 ``MAX_REQUEST_CHARS`` 字。発言の部分が
  ``REQUESTS_BUDGET_BYTES`` を超えるなら古い会話から外す
- まったく同じ文の発言は、いくつの会話にあっても依頼文に 1 回だけ載せ、どの会話にあるかを添える
- LLM には会話の鍵ではなく機械の別名（``c1``…）を見せる
- 候補は、実在する別々の会話が ``MIN_CONVERSATIONS`` 以上あり、断った候補と同じ鍵の組（またはその一部）でないもの

見直し（#3559）: 既にある探し方の定義のうち、当たりが 0 件の物（``no_hits``、1 定義ずつ）と、載っている物（データ・
議事録・作業の当たり、#3572）の集合がまったく同じ物の組（``same_hits``。当たりのある定義だけ。3 つ以上でも 1 組）を、
機械が数えて ``reviews`` に置く。id は種類と（名前, 定義の sha256）の組から作るので、断った見直しは定義のバイト列が
変わるまで出し直さない。今の定義に無い（名前, sha256）を含む断った見直しは掃除する。
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from doggies.domain.doberman import usecase_index as usecase

WINDOW_DAYS = 90
MAX_CONVERSATIONS = 200
MAX_REQUESTS_PER_CONVERSATION = 5
MAX_REQUEST_CHARS = 300
REQUESTS_BUDGET_BYTES = 200_000
MAX_CANDIDATES = 3
MIN_CONVERSATIONS = 3
MAX_TITLE_CHARS = usecase.MAX_DESCRIPTION_CHARS  # そのまま題に使える
MAX_THINGS = 10
MAX_TERMS = 10
MAX_TERM_CHARS = usecase.MAX_TERM_CHARS  # 定義の物の名前・言葉・型の上限と同じ
#: 依頼文に載せる話題の数の上限（件数の多い順）。推定値。
MAX_TOPICS = 300
FORMAT = 2
#: 読み替える前の版（Issue #93 の前。候補が ``terms`` を持つ）。
_LEGACY_FORMATS = frozenset({1})
#: 候補の id（鍵の組の sha256 の先頭 12 桁）と見直しの id（``r``、#3559）。会話の道具が候補と見直しを指す。
CANDIDATE_ID = re.compile(r"[tr][0-9a-f]{12}")
#: 見直しの id の頭。
REVIEW_PREFIX = "r"

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["candidates"],
    "properties": {
        "candidates": {
            "type": "array",
            "maxItems": MAX_CANDIDATES,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title", "request", "conversations", "type", "things"],
                "properties": {
                    "title": {"type": "string", "maxLength": MAX_TITLE_CHARS},
                    "request": {"type": "string", "maxLength": MAX_REQUEST_CHARS},
                    "conversations": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_CONVERSATIONS},
                    "type": {"type": "string", "maxLength": MAX_TERM_CHARS},
                    "things": {
                        "type": "array",
                        "maxItems": MAX_THINGS,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["name", "match"],
                            "properties": {
                                "name": {"type": "string", "maxLength": MAX_TERM_CHARS},
                                "match": {
                                    "type": "array",
                                    "items": {"type": "string", "maxLength": MAX_TERM_CHARS},
                                    "maxItems": MAX_TERMS,
                                },
                            },
                        },
                    },
                },
            },
        }
    },
}


@dataclass(frozen=True)
class Conversation:
    kind: str
    key: str
    title: str | None
    requests: tuple[tuple[datetime, str], ...]  # (日時, 発言)。古い順


@dataclass(frozen=True)
class Collected:
    """依頼文に載せる会話（別名つき）と数。"""

    aliases: dict[str, Conversation]  # 別名 → 会話（新しい順に c1, c2, …）
    lines: dict[str, list[str]]  # 別名 → 載せる発言（同じ文の発言は ``[s{n}]`` の参照）
    shared: list[tuple[str, list[str]]]  # 同じ文の発言と、それがある会話の別名
    read: int  # 読んだ会話の数（期間の外も含む）
    in_window: int
    trimmed: int  # 上限で外した会話の数
    truncated: int  # 先頭の字数で切った発言の数
    newest_at: datetime | None  # 期間の中の最も新しい発言の日時
    since: datetime  # 期間の始まり

    @property
    def kept(self) -> int:
        return len(self.aliases)

    def request_bytes(self) -> int:
        texts = [text for lines in self.lines.values() for text in lines] + [text for text, _ in self.shared]
        return sum(len(text.encode("utf-8")) for text in texts)


def _clip(text: str) -> tuple[str, bool]:
    flat = " ".join(text.split())
    return flat[:MAX_REQUEST_CHARS], len(flat) > MAX_REQUEST_CHARS


def collect(conversations: list[Conversation], now: datetime) -> Collected:
    since = now - timedelta(days=WINDOW_DAYS)
    recent = sorted(
        (c for c in conversations if c.requests and c.requests[-1][0] >= since),
        key=lambda c: (c.requests[-1][0], c.key),
        reverse=True,
    )
    chosen: list[tuple[Conversation, list[str]]] = []
    seen: set[str] = set()
    used = truncated = 0
    for conversation in recent[:MAX_CONVERSATIONS]:
        texts: list[str] = []
        cut = 0
        for _, raw in conversation.requests[:MAX_REQUESTS_PER_CONVERSATION]:
            text, clipped = _clip(raw)
            if text:
                texts.append(text)
                cut += clipped
        if not texts:
            continue
        size = sum(len(text.encode("utf-8")) for text in set(texts) - seen)
        if used + size > REQUESTS_BUDGET_BYTES:
            break
        used += size
        truncated += cut
        seen.update(texts)
        chosen.append((conversation, texts))
    aliases = {f"c{index}": conversation for index, (conversation, _) in enumerate(chosen, 1)}
    holders: dict[str, list[str]] = {}
    for alias, (_, texts) in zip(aliases, chosen, strict=True):
        for text in dict.fromkeys(texts):
            holders.setdefault(text, []).append(alias)
    shared = [(text, owners) for text, owners in holders.items() if len(owners) > 1]
    refs = {text: f"[s{index}]" for index, (text, _) in enumerate(shared, 1)}
    lines = {
        alias: [refs.get(text, text) for text in dict.fromkeys(texts)]
        for alias, (_, texts) in zip(aliases, chosen, strict=True)
    }
    stamps = [at for c in recent for at, _ in c.requests if at >= since]
    in_window = len(recent)
    return Collected(
        aliases=aliases,
        lines=lines,
        shared=shared,
        read=len(conversations),
        in_window=in_window,
        trimmed=in_window - len(chosen),
        truncated=truncated,
        newest_at=max(stamps, default=None),
        since=since,
    )


def topic_counts(topics: list[tuple[str, ...]]) -> list[tuple[str, int]]:
    """目次の行の話題（行ごと）を ``normalize`` でまとめ、使われた行の数の多い順に ``MAX_TOPICS`` まで。

    表示は最初に出た書き方。同じ数なら ``normalize`` した形の順。
    """
    counts: Counter[str] = Counter()
    shown: dict[str, str] = {}
    for row in topics:
        for key, topic in {usecase.normalize(topic): topic for topic in row}.items():
            shown.setdefault(key, topic)
            counts[key] += 1
    ordered = sorted(counts, key=lambda key: (-counts[key], key))
    return [(shown[key], counts[key]) for key in ordered[:MAX_TOPICS]]


def build_prompt(
    collected: Collected, definitions: list[str], declined: list[dict], topics: list[tuple[str, int]]
) -> str:
    """LLM への依頼文。会話の題と発言、既にある定義の題、断った候補の題と頼み、目次の話題と件数だけを載せる。

    日時・応答は載せない。
    """
    parts = [f"# 会話（{collected.kept} 件、新しい順）", ""]
    for alias, conversation in collected.aliases.items():
        title = " ".join((conversation.title or "").split())[:MAX_TITLE_CHARS] or "（題なし）"
        parts.append(f"<<<会話 {alias}>>>")
        parts.append(f"題: {title}")
        parts.extend(f"- {line}" for line in collected.lines[alias])
        parts.append(f"<<</会話 {alias}>>>")
    if collected.shared:
        parts += ["", f"# 同じ文の発言（{len(collected.shared)} 件）", ""]
        for index, (text, owners) in enumerate(collected.shared, 1):
            parts.append(f"<<<発言 s{index}（同じ文が {len(owners)} 会話にある: {', '.join(owners)}）>>>")
            parts.append(text)
            parts.append(f"<<</発言 s{index}>>>")
    parts += ["", f"# 既にある探し方の題（{len(definitions)} 件）", ""]
    parts.extend(f"- {title}" for title in definitions)
    parts += ["", f"# 利用者が断った候補（{len(declined)} 件）", ""]
    parts.extend(f"- {item['title']}: {item['request']}" for item in declined)
    parts += ["", f"# 目次で使われている話題（{len(topics)} 件、使われた数の多い順）", ""]
    parts.extend(f"- {topic}（{count}）" for topic, count in topics)
    return "\n".join(parts) + "\n"


def candidate_id(keys: frozenset[tuple[str, str]]) -> str:
    digest = hashlib.sha256("\n".join(f"{kind}:{key}" for kind, key in sorted(keys)).encode("utf-8"))
    return "t" + digest.hexdigest()[:12]


def _keys(items: object) -> frozenset[tuple[str, str]]:
    return frozenset((item["kind"], item["key"]) for item in items) if isinstance(items, list) else frozenset()


def _valid_item(item: object) -> bool:
    if not isinstance(item, dict):
        return False
    title, request = item.get("title"), item.get("request")
    conversations, things = item.get("conversations"), item.get("things")
    return (
        isinstance(title, str)
        and bool(title.strip())
        and len(title) <= MAX_TITLE_CHARS
        and isinstance(request, str)
        and len(request) <= MAX_REQUEST_CHARS
        and isinstance(conversations, list)
        and all(isinstance(alias, str) for alias in conversations)
        and isinstance(item.get("type"), str)
        and bool(item["type"].strip())
        and len(item["type"]) <= MAX_TERM_CHARS
        and isinstance(things, list)
        and len(things) <= MAX_THINGS
        and all(_valid_thing(thing) for thing in things)
    )


def _valid_thing(thing: object) -> bool:
    if (
        not isinstance(thing, dict)
        or not isinstance(thing.get("name"), str)
        or not isinstance(thing.get("match"), list)
    ):
        return False
    words = [thing["name"], *thing["match"]]
    return len(thing["match"]) <= MAX_TERMS and all(isinstance(w, str) and len(w) <= MAX_TERM_CHARS for w in words)


def _things(items: list[dict], topics: frozenset[str]) -> list[dict]:
    """話題に当たる物だけ（当てる言葉は話題に完全一致する物だけ残す）。名前の重なる物・言葉は 1 つにする。"""
    kept: list[dict] = []
    names: set[str] = set()
    for item in items:
        name = " ".join(item["name"].split())
        key = usecase.normalize(name)
        if not key or key in names:
            continue
        words = {key}
        match = []
        for term in item["match"]:
            term = " ".join(term.split())
            if usecase.normalize(term) in topics and usecase.normalize(term) not in words:
                words.add(usecase.normalize(term))
                match.append(term)
        if key in topics or match:
            names.add(key)
            kept.append({"name": name, "match": match})
    return kept


@dataclass(frozen=True)
class Dropped:
    reason: str  # invalid_item・too_few_conversations・declined・duplicate・no_topics・over_limit
    conversations: int  # 実在した別々の会話の数
    unknown: int  # 実在しない別名の数


def check(
    output: object, collected: Collected, declined: list[dict], topics: frozenset[str]
) -> tuple[list[dict], list[Dropped]]:
    """LLM の出力から、根拠の確かめを通った候補（機械が数えた根拠つき）と、落とした物。形が違えば ``ValueError``。

    ``topics`` は目次で使われている話題（``normalize`` した形）。物はこれで絞る（``_things``）。
    """
    items = output.get("candidates") if isinstance(output, dict) else None
    if not isinstance(items, list):
        raise ValueError("invalid_output")
    since = collected.since
    refused = [_keys(item.get("conversations")) for item in declined]
    kept: list[dict] = []
    dropped: list[Dropped] = []
    taken: set[frozenset[tuple[str, str]]] = set()
    # 上限を超えた分は見ずに落とす（落としたことは残す）
    dropped.extend(Dropped("over_limit", 0, 0) for _ in items[MAX_CANDIDATES:])
    for item in items[:MAX_CANDIDATES]:
        if not _valid_item(item):
            dropped.append(Dropped("invalid_item", 0, 0))
            continue
        aliases = list(dict.fromkeys(item["conversations"]))
        found = [collected.aliases[alias] for alias in aliases if alias in collected.aliases]
        unknown = len(aliases) - len(found)
        keys = frozenset((c.kind, c.key) for c in found)
        reason = None
        if len(keys) < MIN_CONVERSATIONS:
            reason = "too_few_conversations"
        elif any(keys <= declined_keys for declined_keys in refused):
            reason = "declined"
        elif keys in taken:
            reason = "duplicate"
        things = _things(item["things"], topics)
        if not reason and not things:
            reason = "no_topics"
        if reason:
            dropped.append(Dropped(reason, len(keys), unknown))
            continue
        taken.add(keys)
        stamps = sorted(at for c in found for at, _ in c.requests if at >= since)
        kept.append(
            {
                "id": candidate_id(keys),
                "title": item["title"].strip(),
                "request": item["request"].strip(),
                "type": item["type"].strip(),
                "things": things,
                "evidence": {
                    "conversations": [{"kind": kind, "key": key} for kind, key in sorted(keys)],
                    "count": len(keys),
                    "requests": len(stamps),
                    "first": stamps[0].date().isoformat() if stamps else None,
                    "last": stamps[-1].date().isoformat() if stamps else None,
                },
            }
        )
    return kept, dropped


def _conversation_list(value: object) -> bool:
    return isinstance(value, list) and all(
        isinstance(item, dict) and isinstance(item.get("kind"), str) and isinstance(item.get("key"), str)
        for item in value
    )


def _usecase_list(value: object) -> bool:
    return isinstance(value, list) and all(
        isinstance(item, dict) and isinstance(item.get("name"), str) and isinstance(item.get("sha256"), str)
        for item in value
    )


def validate(document: dict | None) -> dict:
    """候補のファイルの中身を確かめて返す（無ければ空の形）。形が違えば ``ValueError("invalid_shape")``。

    見直しの ``reviews``・``reviews_declined``（#3559）は、無ければ空として補う（前のファイルもそのまま読める）。
    前の版（``_LEGACY_FORMATS``）は、候補と分析済みの印（``read``・``checked_request_files``）を捨てて今の版として返す。
    """
    if document is None:
        return {"format": FORMAT, "read": None, "candidates": [], "declined": [], "reviews": [], "reviews_declined": []}
    document = {"reviews": [], "reviews_declined": [], **document}
    if document.get("format") in _LEGACY_FORMATS:
        document.pop("checked_request_files", None)
        document |= {"format": FORMAT, "read": None, "candidates": []}
    read, candidates, declined = document.get("read"), document.get("candidates"), document.get("declined")
    ok = (
        document.get("format") == FORMAT
        and (read is None or isinstance(read, dict) and isinstance(read.get("newest_at"), str | None))
        and isinstance(candidates, list)
        and all(isinstance(c, dict) and isinstance(c.get("id"), str) for c in candidates)
        and isinstance(declined, list)
        and all(
            isinstance(d, dict) and isinstance(d.get("id"), str) and _conversation_list(d.get("conversations"))
            for d in declined
        )
        and all(isinstance(document[key], list) for key in ("reviews", "reviews_declined"))
        and all(
            isinstance(r, dict) and isinstance(r.get("id"), str) and _usecase_list(r.get("usecases"))
            for key in ("reviews", "reviews_declined")
            for r in document[key]
        )
    )
    if not ok:
        raise ValueError("invalid_shape")
    return document


def unchanged(document: dict, newest_at: datetime | None) -> bool:
    """前回読んだ所から新しい発言が無いか（印の日時と比べる）。"""
    read = document.get("read") or {}
    mark = read.get("newest_at")
    if newest_at is None:
        return True
    try:
        return mark is not None and newest_at <= datetime.fromisoformat(mark)
    except ValueError:
        return False


def request_marks(collected: Collected) -> dict[str, tuple[str, int]]:
    """会話ごとの最新発言と発言数。別の会話で同じ秒に発言しても判定できる。"""
    return {
        f"{conversation.kind}:{conversation.key}": (
            conversation.requests[-1][0].isoformat(),
            len(conversation.requests),
        )
        for conversation in collected.aliases.values()
    }


def has_unread(document: dict, collected: Collected) -> bool:
    previous = (document.get("read") or {}).get("request_marks")
    if not isinstance(previous, dict):
        return not unchanged(document, collected.newest_at)
    for key, (latest, count) in request_marks(collected).items():
        mark = previous.get(key)
        if not isinstance(mark, list | tuple) or len(mark) != 2:
            return True
        previous_latest, previous_count = mark
        if not isinstance(previous_latest, str) or not isinstance(previous_count, int):
            return True
        if latest > previous_latest or count > previous_count:
            return True
    return False


def replace_candidates(document: dict, candidates: list[dict], read: dict) -> dict:
    """候補を新しい結果で置き換え、印を進める。断った候補は残す。"""
    return {**document, "format": FORMAT, "read": read, "candidates": candidates}


def decline(document: dict, ident: str, at: str) -> tuple[dict, str]:
    """候補（見直しなら ``decline_review``）を断った物に移す。``(新しい中身, outcome)``。

    outcome は declined・already_declined・not_found。
    """
    if ident.startswith(REVIEW_PREFIX):
        return decline_review(document, ident, at)
    found = next((c for c in document["candidates"] if c["id"] == ident), None)
    if found is None:
        outcome = "already_declined" if any(d["id"] == ident for d in document["declined"]) else "not_found"
        return document, outcome
    entry = {
        "id": ident,
        "title": found.get("title", ""),
        "request": found.get("request", ""),
        "conversations": (found.get("evidence") or {}).get("conversations", []),
        "declined_at": at,
    }
    left = [c for c in document["candidates"] if c["id"] != ident]
    return {**document, "candidates": left, "declined": [*document["declined"], entry]}, "declined"


def adopt(document: dict, ident: str) -> tuple[dict, str]:
    """定義にした候補を一覧から外す（断った物には入れない）。outcome は adopted・not_found。"""
    left = [c for c in document["candidates"] if c["id"] != ident]
    if len(left) == len(document["candidates"]):
        return document, "not_found"
    return {**document, "candidates": left}, "adopted"


@dataclass(frozen=True)
class Defined:
    """見直しの判定に使う定義 1 つ（#3559）。``hits`` は当たった相手の ``(target, path)`` の集合。"""

    name: str
    title: str
    sha256: str
    hits: frozenset[tuple[str, str]]


def review_id(kind: str, members: list[Defined]) -> str:
    text = "\n".join([kind, *sorted(f"{d.name}:{d.sha256}" for d in members)])
    return REVIEW_PREFIX + hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _review(kind: str, members: list[Defined], hits: int) -> dict:
    return {
        "id": review_id(kind, members),
        "kind": kind,
        "usecases": [{"name": d.name, "title": d.title, "sha256": d.sha256} for d in members],
        "hits": hits,
    }


def find_reviews(defined: list[Defined]) -> list[dict]:
    """見直しの候補を、当たり 0 件（1 定義ずつ）、載っている物が同じ組の順に。並びは ``defined`` の順。"""
    no_hits = [_review("no_hits", [d], 0) for d in defined if not d.hits]
    groups: dict[frozenset[tuple[str, str]], list[Defined]] = {}
    for d in defined:
        if d.hits:
            groups.setdefault(d.hits, []).append(d)
    same = [_review("same_hits", members, len(hits)) for hits, members in groups.items() if len(members) > 1]
    return no_hits + same


def replace_reviews(document: dict, found: list[dict], defined: list[Defined]) -> tuple[dict, int, int]:
    """見直しを置き換える。``(新しい中身, 断ってあるので載せなかった数, 掃除した断った見直しの数)``。

    断った見直しのうち、今の定義に無い（名前, sha256）を含む物は、もう同じ id が出ないので外す。
    """
    current = {(d.name, d.sha256) for d in defined}
    declined = [
        item
        for item in document["reviews_declined"]
        if all((u["name"], u["sha256"]) in current for u in item["usecases"])
    ]
    refused = {item["id"] for item in declined}
    reviews = [item for item in found if item["id"] not in refused]
    updated = {**document, "format": FORMAT, "reviews": reviews, "reviews_declined": declined}
    return updated, len(found) - len(reviews), len(document["reviews_declined"]) - len(declined)


def decline_review(document: dict, ident: str, at: str) -> tuple[dict, str]:
    """見直しを断った物に移す。outcome は declined・already_declined・not_found。"""
    found = next((r for r in document["reviews"] if r["id"] == ident), None)
    if found is None:
        outcome = "already_declined" if any(r["id"] == ident for r in document["reviews_declined"]) else "not_found"
        return document, outcome
    entry = {
        "id": ident,
        "kind": found.get("kind"),
        "usecases": [{"name": u["name"], "sha256": u["sha256"]} for u in found["usecases"]],
        "declined_at": at,
    }
    left = [r for r in document["reviews"] if r["id"] != ident]
    return {**document, "reviews": left, "reviews_declined": [*document["reviews_declined"], entry]}, "declined"


def drop_reviews(document: dict, name: str) -> tuple[dict, list[str]]:
    """名前 ``name``（大小文字を問わない）を含む見直しを外す（保存・削除の後）。``(新しい中身, 外した id)``。"""
    folded = name.casefold()
    dropped = [r["id"] for r in document["reviews"] if any(u["name"].casefold() == folded for u in r["usecases"])]
    if not dropped:
        return document, []
    return {**document, "reviews": [r for r in document["reviews"] if r["id"] not in dropped]}, dropped
