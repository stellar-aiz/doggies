"""見直しの判定（#3559）: 当たり 0 件と、載っている物が同じ組。入出力なし。"""

from __future__ import annotations

import pytest

from doggies.domain.doberman import track
from doggies.domain.doberman.track import Defined

_A = frozenset({("data", "2_Data/a/")})
_AB = frozenset({("data", "2_Data/a/"), ("data", "2_Data/b/")})


def _d(name: str, hits: frozenset = frozenset(), sha: str = "") -> Defined:
    return Defined(name, f"{name} の題", sha or f"{name}-sha", hits)


def _kinds(reviews: list[dict]) -> list[tuple[str, list[str], int]]:
    return [(r["kind"], [u["name"] for u in r["usecases"]], r["hits"]) for r in reviews]


def test_no_hits_are_one_each_and_never_grouped_as_same():
    reviews = track.find_reviews([_d("z1"), _d("z2"), _d("a", _A)])
    assert _kinds(reviews) == [("no_hits", ["z1"], 0), ("no_hits", ["z2"], 0)]


def test_identical_folder_sets_form_one_group_even_for_three():
    defined = [_d("a", _A), _d("b", _AB), _d("c", _A), _d("d", _A), _d("e", _AB), _d("f", frozenset({("data", "x/")}))]
    assert _kinds(track.find_reviews(defined)) == [
        ("same_hits", ["a", "c", "d"], 1),
        ("same_hits", ["b", "e"], 2),
    ]


def test_a_subset_is_not_the_same():
    assert track.find_reviews([_d("a", _A), _d("b", _AB)]) == []


def test_id_depends_on_kind_names_and_definition_bytes_only():
    first = track.find_reviews([_d("a", _A), _d("b", _A)])[0]["id"]
    assert track.find_reviews([_d("b", _A), _d("a", _A)])[0]["id"] == first  # 並びに依らない
    assert track.find_reviews([_d("a", _AB), _d("b", _AB)])[0]["id"] == first  # データの変化では変わらない
    assert track.find_reviews([_d("a", _A, sha="new"), _d("b", _A)])[0]["id"] != first  # 定義が変われば変わる
    assert track.CANDIDATE_ID.fullmatch(first) and first.startswith(track.REVIEW_PREFIX)


def _empty() -> dict:
    return track.validate(None)


def test_declined_reviews_are_skipped_and_pruned_when_their_definition_changes():
    defined = [_d("z")]
    document, skipped, pruned = track.replace_reviews(_empty(), track.find_reviews(defined), defined)
    (review,) = document["reviews"]
    document, outcome = track.decline(document, review["id"], "2026-11-29T12:00:00")
    assert outcome == "declined" and document["reviews"] == []
    assert document["reviews_declined"][0]["usecases"] == [{"name": "z", "sha256": "z-sha"}]
    assert track.decline(document, review["id"], "x")[1] == "already_declined"
    again, skipped, pruned = track.replace_reviews(document, track.find_reviews(defined), defined)
    assert (again["reviews"], skipped, pruned) == ([], 1, 0)
    edited = [_d("z", sha="edited")]
    after, skipped, pruned = track.replace_reviews(again, track.find_reviews(edited), edited)
    assert (len(after["reviews"]), skipped, pruned, after["reviews_declined"]) == (1, 0, 1, [])


def test_drop_reviews_removes_every_review_naming_the_definition():
    defined = [_d("Z"), _d("a", _A), _d("b", _A)]
    document, _, _ = track.replace_reviews(_empty(), track.find_reviews(defined), defined)
    dropped, ids = track.drop_reviews(document, "z")
    assert _kinds(dropped["reviews"]) == [("same_hits", ["a", "b"], 1)] and len(ids) == 1
    assert track.drop_reviews(dropped, "other") == (dropped, [])


def test_validate_reads_files_with_and_without_reviews():
    old = {"format": track.FORMAT, "read": None, "candidates": [], "declined": []}
    assert track.validate(old) == old | {"reviews": [], "reviews_declined": []}
    with_reviews = old | {"reviews": [{"id": "r" + "0" * 12, "usecases": [{"name": "a", "sha256": "s"}]}]}
    assert track.validate(with_reviews)["reviews"] == with_reviews["reviews"]


@pytest.mark.parametrize(
    "reviews",
    [{"reviews": {}}, {"reviews": [{"id": 1, "usecases": []}]}, {"reviews_declined": [{"id": "r", "usecases": [{}]}]}],
)
def test_validate_rejects_malformed_reviews(reviews):
    with pytest.raises(ValueError, match="invalid_shape"):
        track.validate({"format": 1, "read": None, "candidates": [], "declined": []} | reviews)


def test_candidate_operations_keep_reviews():
    review = {"id": "r" + "1" * 12, "kind": "no_hits", "usecases": [{"name": "z", "title": "t", "sha256": "s"}]}
    candidate = {"id": "t" + "2" * 12, "title": "t", "request": "r", "evidence": {"conversations": []}}
    document = _empty() | {"candidates": [candidate], "reviews": [review]}
    assert track.replace_candidates(document, [], {"newest_at": None})["reviews"] == [review]
    assert track.decline(document, candidate["id"], "x")[0]["reviews"] == [review]
    assert track.adopt(document, candidate["id"])[0]["reviews"] == [review]


def test_ac15_previous_format_drops_candidates_and_marks_but_keeps_declined_and_reviews():
    """前の版（候補が terms を持つ、Issue #93 の前）は、候補と分析済みの印を捨てて読む。"""
    declined = [{"id": "t" + "1" * 12, "title": "t", "request": "r", "conversations": [{"kind": "k", "key": "a"}]}]
    reviews = [{"id": "r" + "0" * 12, "kind": "no_hits", "usecases": [{"name": "a", "sha256": "s"}]}]
    old = {
        "format": 1,
        "read": {"newest_at": "2026-12-01T00:00:00", "request_files": "x"},
        "checked_request_files": "y",
        "candidates": [{"id": "t" + "2" * 12, "title": "t", "request": "r", "terms": ["契約"]}],
        "declined": declined,
        "reviews": reviews,
        "reviews_declined": [],
    }
    document = track.validate(old)
    assert document["format"] == track.FORMAT == 2
    assert document["read"] is None and document["candidates"] == [] and "checked_request_files" not in document
    assert document["declined"] == declined and document["reviews"] == reviews
    with pytest.raises(ValueError, match="invalid_shape"):
        track.validate({**old, "format": 99})
