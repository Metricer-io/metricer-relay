"""Security and revision behavior of the preview workflow; no provider or network calls."""
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from starlette.testclient import TestClient

from metricer_relay import previews
from metricer_relay.content import GustenWorkerBuild, seal_build
from metricer_relay.service import RelayError
from metricer_relay.workers.fake_claude import gusten_build
from test_gusten import IDS, gusten_root, run_gusten

BASE = "https://preview.example.test"


def build(tmp_path, name="first"):
    ws = tmp_path / name
    (ws / "out").mkdir(parents=True)
    worker = gusten_build(IDS, str(ws / "out"), "success")
    (ws / "out/build/index.html").write_text(f"<h1>{name}</h1><script src='app.js'></script>")
    (ws / "out/build/app.js").write_text("document.querySelector('h1').onclick=()=>document.body.dataset.clicked='yes'")
    worker["build_files"].append({"path": "out/build/app.js", "purpose": "Local interaction"})
    draft = seal_build(ws, GustenWorkerBuild.model_validate(worker), screenshots=False)
    digest = hashlib.sha256(draft.model_dump_json().encode()).hexdigest()
    return ws, draft, digest


def publish(tmp_path, name="first", preview_id=None, owner="owner"):
    ws, draft, digest = build(tmp_path, name)
    return previews.publish(tmp_path / "exports", BASE, owner, f"job_{name}", digest, ws, draft, preview_id)


def test_same_link_updates_atomically_and_can_be_revoked(tmp_path):
    first = publish(tmp_path)
    client = TestClient(previews.app(tmp_path / "exports"))
    path = urlsplit(first["url"]).path
    token = path.split("/")[2]
    content = f"/files/{token}/index.html"
    assert client.get(path).status_code == 200
    assert b"first" in client.get(content).content
    second = publish(tmp_path, "second", first["preview_id"])
    assert second["url"] == first["url"] and second["revision"] != first["revision"]
    assert b"second" in client.get(content).content
    assert client.get(content).headers["cache-control"] == "no-store"
    assert b"onclick" in client.get(f"/files/{token}/app.js").content
    with pytest.raises(previews.PreviewError):
        previews.revoke(tmp_path / "exports", first["preview_id"], "stranger")
    previews.revoke(tmp_path / "exports", first["preview_id"], "owner")
    assert client.get(path).status_code == client.get(content).status_code == 404


def test_other_caller_cannot_update_link(tmp_path):
    result = publish(tmp_path)
    with pytest.raises(previews.PreviewError, match="unknown preview"):
        publish(tmp_path, "other", result["preview_id"], owner="other")


def test_access_expiry_exports_only_listed_files_and_rejects_tampering(tmp_path):
    result = publish(tmp_path)
    root = tmp_path / "exports"
    token = urlsplit(result["url"]).path.split("/")[2]
    client = TestClient(previews.app(root))
    for path in ("/", "/index.json", "/p/wrong/", f"/files/{token}/missing.html",
                 f"/files/{token}/%2e%2e/index.json", f"/files/{token}/.publish.lock"):
        assert client.get(path).status_code == 404
    assert client.post(f"/files/{token}/index.html", data={"email": "test@example.test"}).status_code == 405
    row = json.loads((root / "index.json").read_text())[result["preview_id"]]
    exported = root / "releases" / result["preview_id"] / row["revision"] / "index.html"
    exported.write_text("changed")
    assert client.get(f"/files/{token}/index.html").status_code == 404
    exported.unlink()
    exported.symlink_to(tmp_path / "first/out/build/index.html")
    assert client.get(f"/files/{token}/index.html").status_code == 404
    index = json.loads((root / "index.json").read_text())
    index[result["preview_id"]]["expires_at"] = 0
    (root / "index.json").write_text(json.dumps(index))
    assert client.get(urlsplit(result["url"]).path).status_code == 404


def test_modified_source_cannot_replace_working_preview(tmp_path):
    first = publish(tmp_path)
    ws, draft, digest = build(tmp_path, "bad")
    (ws / "out/build/index.html").write_text("tampered")
    with pytest.raises(previews.PreviewError, match="changed"):
        previews.publish(tmp_path / "exports", BASE, "owner", "job_bad", digest, ws, draft, first["preview_id"])
    token = urlsplit(first["url"]).path.split("/")[2]
    assert b"first" in TestClient(previews.app(tmp_path / "exports")).get(f"/files/{token}/index.html").content


def test_preview_has_sandbox_and_blocks_external_effects(tmp_path):
    result = publish(tmp_path)
    token = urlsplit(result["url"]).path.split("/")[2]
    client = TestClient(previews.app(tmp_path / "exports"))
    outer = client.get(urlsplit(result["url"]).path)
    assert 'sandbox="allow-scripts allow-forms"' in outer.text
    assert "frame-src 'self'" in outer.headers["content-security-policy"]
    child = client.get(f"/files/{token}/index.html")
    csp = child.headers["content-security-policy"]
    for rule in ("sandbox allow-scripts", "connect-src 'none'", "form-action 'none'", "frame-src 'none'"):
        assert rule in csp
    assert "allow-same-origin" not in csp
    assert child.headers["referrer-policy"] == "no-referrer"
    assert "noindex" in child.headers["x-robots-tag"]


@pytest.mark.parametrize("capture", [False, True])
async def test_owner_can_publish_build_even_when_screenshots_unavailable(make_svc, gusten_root, tmp_path, capture):
    svc = make_svc(context_root=gusten_root, claude_backend="fake", preview_root=tmp_path / "exports",
                   preview_base_url=BASE, build_screenshots=capture, fake_mode="gusten_preview_fail")
    _, job, _ = await run_gusten(svc)
    assert svc.get_status(job, "test")["state"] == "succeeded"
    result = svc.publish_build_preview(job, "test")
    assert result["url"].startswith(BASE)
    assert svc.get_result(job, "test")["live_previews"][0]["preview_id"] == result["preview_id"]
    assert json.loads(svc.get_full_draft(job, "test")["content"])["preview"]["screenshots"] == []
    with pytest.raises(RelayError, match="unknown job"):
        svc.publish_build_preview(job, "other")
    svc.revoke_build_preview(result["preview_id"], "test")
    assert svc.get_result(job, "test")["live_previews"] == []
