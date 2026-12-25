"""#520 取得・選択・認識・削除。公開サービスや実ホームに触れない。"""

import hashlib
import json
import shutil
from pathlib import Path

import httpx
import pytest

from doggies.commands import speech_models as commands
from doggies.models import transcription as stt
from doggies.services import file_transcription as ft
from doggies.services import shepherd_session_manifest as manifest
from doggies.services import speech_models as models
from doggies.services import speech_sources as source
from doggies.services import speech_validation as validation

REPO = "example/speech"
REV = "a" * 40


@pytest.fixture
def catalog(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cfg = {"model_type": "nemo-conformer-tdt"}
    files = {
        name: (json.dumps(cfg).encode() if name == "config.json" else name.encode())
        for name in source.names("parakeet")
    }
    rows = [
        dict(rfilename="int8/" + name, size=len(value), lfs={"sha256": hashlib.sha256(value).hexdigest()})
        for name, value in files.items()
    ]
    meta = {"sha": REV, "cardData": {"language": ["en"], "license": "test"}, "siblings": rows}

    def handle(request):
        if request.url.path.startswith("/api/"):
            return httpx.Response(200, json=meta)
        assert "/resolve/" + REV + "/int8/" in request.url.path
        return httpx.Response(200, content=files[request.url.path.split("/")[-1]])

    monkeypatch.setattr(source, "client", lambda: httpx.Client(transport=httpx.MockTransport(handle)))
    monkeypatch.setattr(validation, "validate", lambda root, loader: None)
    return files, meta


def install():
    item = source.inspect(source.HF + "/" + REPO)[0]
    models.install(REPO, REV, item["id"], lambda done, total: None)
    return item["id"]


@pytest.mark.asyncio
async def test_language_choice_pinning_and_release(catalog, tmp_path, monkeypatch):
    original = stt.MODELS.copy()
    key = install()
    assert install() == key
    assert len(models.inventory()["rows"]) == 3
    assert stt.MODELS == original and key not in stt.STANDARD_MODEL_IDS
    assert len([x for v in stt.STANDARD_FILES.values() for x in v]) == 13
    with pytest.raises(source.Refused):
        models.choose("ja", key)
    models.choose("en", key)
    assert ft.plan("ja").model == stt.STANDARD_MODEL_IDS[0]
    chosen = ft.plan("en").chosen
    assert chosen is not None and chosen.model == key
    assert len(ft.required_paths(chosen)) == 5
    name = next(x for x in ft.in_use() if x["language"] == "en")["model_name"]
    assert name and REPO in name
    with pytest.raises(source.Refused):
        models.remove(key)
    manifest.update(tmp_path, speech_model=key)
    with models.reserve_model("en"), models.reserve_model("en"):
        models.choose("en", "")
        async with ft.session_plan(tmp_path, "en") as pinned:
            assert pinned.model == key
        assert ft.plan("en").model == stt.STANDARD_MODEL_IDS[1]
        with pytest.raises(source.Refused, match="認識中"):
            models.remove(key)
    models.remove(key)
    assert not models.root(key).exists()
    async with ft.session_plan(tmp_path, "en") as recovered:
        assert recovered.model == stt.STANDARD_MODEL_IDS[1]


def test_shared(catalog):
    catalog[1]["cardData"]["language"].append("ja")
    key = install()
    for lang in ("ja", "en"):
        models.choose(lang, key)
    models.choose("ja", "")
    with pytest.raises(source.Refused):
        models.remove(key)
    assert models.selection("en") == key
    assert len(models.inventory()["rows"]) == 3


def test_corruption_repair_and_failures(catalog, monkeypatch):
    key = install()
    models.choose("en", key)
    model = models.resolve_model(key)
    assert model is not None
    path = model.paths[-1]
    original = path.read_bytes()
    path.write_bytes(b"!" * len(original))
    plan = ft.plan("en")
    assert not plan.chosen and "再取得" in plan.unready[0][1].reason
    assert not plan.unready[0][1].fetchable
    with monkeypatch.context() as mp:
        mp.setattr(shutil, "disk_usage", lambda path: type("Disk", (), {"free": 0})())
        with pytest.raises(source.Refused, match="空き容量"):
            install()
    catalog[0][path.name] = b"!" * len(original)
    with pytest.raises(source.Refused, match="照合"):
        install()
    catalog[0][path.name] = original
    assert models.selection("en") == key
    assert install() == key and path.read_bytes() == original
    path.unlink()
    assert not models.inventory()["rows"][-1]["ready"]
    models.choose("en", "")
    models.remove(key)


def test_cancel_disconnect_failure(catalog, monkeypatch):
    item = source.inspect(REPO)[0]
    token = "c" * 32
    commands._dispatch("cancel", {"token": token})
    with pytest.raises(source.Refused, match="中止"):
        commands._install({**item, "token": token})
    assert not models.cancel_path(token).exists()

    def fail(*args):
        raise httpx.ReadTimeout("offline")

    monkeypatch.setattr(source, "download", fail)
    with pytest.raises(httpx.ReadTimeout):
        install()
    assert not models.registry()["items"]
    assert not list(models.root(item["id"]).parent.iterdir())


def test_delete_scope(catalog, tmp_path):
    key = install()
    for forbidden in [*stt.STANDARD_MODEL_IDS, "../x", "hf-../"]:
        with pytest.raises(source.Refused):
            models.remove(forbidden)
    unrelated = models.root(key) / "other"
    unrelated.write_text("keep")
    with pytest.raises(source.Refused):
        models.remove(key)
    assert unrelated.is_file()
    unrelated.unlink()
    target = tmp_path / "external"
    target.write_text("keep")
    model = models.resolve_model(key)
    assert model is not None
    path = model.paths[0]
    path.unlink()
    try:
        path.symlink_to(target)
    except OSError:
        pytest.skip("リンク作成権限なし")
    assert not model.is_ready("en")
    with pytest.raises(source.Refused):
        models.remove(key)
    assert target.read_text() == "keep"


def test_legacy_digest(catalog, monkeypatch):
    monkeypatch.setattr(models, "OLD_SIZE", 3)
    monkeypatch.setattr(models, "OLD_SHA", hashlib.sha256(b"old").hexdigest())
    for key, path in models.old_paths().items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"bad")
        with pytest.raises(source.Refused):
            models.remove(key)
        path.write_bytes(b"old")
        assert models.inventory()["rows"][-1]["kind"] == "old"
        models.remove(key)
        assert not path.exists()


@pytest.mark.parametrize(
    "url",
    ["http://huggingface.co/a/b", "https://example.com/x/y", "a/b?token=secret", "a/../b", "a/b/tree/main", "a/b%20"],
)
def test_only_repository(url):
    with pytest.raises(source.Refused):
        source.inspect(url)
    with pytest.raises(source.Refused):
        source.check_host(httpx.Request("GET", "https://huggingface.co.example.com/m"))


def test_missing_and_version(catalog):
    files, meta = catalog
    with pytest.raises(source.Refused, match="公開版"):
        source.inspect(REPO, "b" * 40)
    meta["siblings"].pop()
    with pytest.raises(source.Refused, match="揃っていません"):
        source.inspect(REPO)
    meta["cardData"] = {}
    with pytest.raises(source.Refused, match="言語"):
        source.inspect(REPO)


def test_unsafe_tensor_before_loading(tmp_path):
    import onnx

    graph = onnx.ModelProto()
    tensor = graph.graph.node.add().attribute.add().t
    tensor.data_location = onnx.TensorProto.EXTERNAL
    tensor.external_data.add(key="location", value="../outside")
    path = tmp_path / "encoder.onnx"
    path.write_bytes(graph.SerializeToString())
    with pytest.raises(source.Refused, match="外部重み"):
        validation._graph(path, 10)
    path.write_bytes(onnx.ModelProto().SerializeToString())
    with pytest.raises(source.Refused, match="入出力"):
        validation._graph(path, 10)


def test_plan_pins_definition_but_rechecks_files(catalog, monkeypatch):
    """台帳は計画時に一度だけ読む。利用直前の実ファイル検査は省かない。"""
    from doggies.services import shepherd_transcription as shepherd

    key = install()
    models.choose("en", key)
    standard = ft.plan("ja").resolved
    assert isinstance(standard, stt.TranscriptionModel)
    assert standard.primary_file == "haas-ja-v1.5-int8/encoder.onnx"
    assert standard.primary == stt.model_path_for_key(standard.id)

    snapshots = iter([models.registry()])
    monkeypatch.setattr(models, "registry", lambda: next(snapshots))
    plan = ft.plan("en")
    model = plan.resolved
    assert isinstance(model, stt.TranscriptionModel)
    assert plan.chosen and plan.chosen.resolved is model
    assert (model.id, model.revision, model.loader) == (key, REV, "parakeet")
    assert tuple(ft.required_paths(plan.chosen)[1:]) == model.paths
    events = []
    monkeypatch.setattr(shepherd, "_event", lambda event, **fields: events.append(fields))
    shepherd._record_plan(plan)
    assert events[0]["revision"] == REV and events[0]["loader"] == model.loader
    assert model.is_ready("en")
    model.primary.unlink()
    assert ft._onnx_speech_unready("en", plan.chosen) == model.recovery


@pytest.mark.parametrize("resume", [False, True], ids=["record", "resume"])
def test_selection_and_deletion_protection_are_atomic(catalog, tmp_path, monkeypatch, resume):
    """台帳を読んだ瞬間に別操作を差し込み、録音と再開が同じ版を保護することを確かめる。"""
    import asyncio

    from doggies.commands.shepherd import listen
    from doggies.services import shepherd_transcription as shepherd

    key = install()
    if resume:
        manifest.update(tmp_path, language="en", speech_model=key)
    else:
        models.choose("en", key)

    read = models.registry
    attempts = []

    def racing_read():
        data = read()
        monkeypatch.setattr(models, "registry", read)
        try:
            if not resume:
                models.choose("en", "")
            models.remove(key)
        except source.Refused as exc:
            attempts.append(str(exc))
        else:
            attempts.append("削除成功")
        return data

    def check_protection():
        assert len(attempts) == 1 and "別の操作中" in attempts[0]
        models.choose("en", "")
        with pytest.raises(source.Refused, match="認識中"):
            models.remove(key)
        raise RuntimeError("試験終了")

    async def recording(*args, **kwargs):
        from doggies.paths import SESSIONS_DIR

        assert manifest.read(tmp_path / SESSIONS_DIR / kwargs["session_ts"])["speech_model"] == key
        check_protection()

    async def transcribing(audio, progress, plan, began):
        assert plan.model == key
        check_protection()

    monkeypatch.setattr(listen, "_listen", recording)
    monkeypatch.setattr(shepherd, "_transcribe_plan", transcribing)
    monkeypatch.setattr(models, "registry", racing_read)
    with pytest.raises(RuntimeError, match="試験終了"):
        if resume:
            asyncio.run(shepherd.transcribe_session_audio(tmp_path / "audio.wav"))
        else:
            listen.run_listen(str(tmp_path), language="en")
    models.remove(key)
    assert not models.root(key).exists()


@pytest.mark.asyncio
async def test_session_protects_model_before_file_checks_and_releases_on_cancel(catalog, tmp_path, monkeypatch):
    """準備判定で台帳を読み直さず、他の設定操作を妨げず、使用中の版だけを保護する。"""
    import asyncio

    key = install()
    manifest.update(tmp_path, language="en", speech_model=key)
    read = models.registry
    snapshots = iter([read()])
    monkeypatch.setattr(models, "registry", lambda: next(snapshots))
    original = ft.plan
    checked = []

    def during_plan(language, selected):
        result = original(language, selected)
        assert result.model == key
        monkeypatch.setattr(models, "registry", read)
        models.choose("ja", "")
        with pytest.raises(source.Refused, match="認識中"):
            models.remove(key)
        checked.append(key)
        return result

    monkeypatch.setattr(ft, "plan", during_plan)
    with pytest.raises(asyncio.CancelledError):
        async with ft.session_plan(tmp_path, "en"):
            raise asyncio.CancelledError
    assert checked == [key]
    models.remove(key)
    assert not models.root(key).exists()
