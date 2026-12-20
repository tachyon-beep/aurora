import json

from PIL import Image

from review import cameras


def test_preview_lists_missing_cameras_and_serves_only_contained_frames(tmp_path, monkeypatch):
    catalog = tmp_path / "catalog.json"
    catalog.write_text(
        json.dumps([{"dir": "101", "title": "Harbour"}, {"dir": "102", "title": "Mountain"}])
    )
    monkeypatch.setattr(cameras, "CATALOG", catalog)
    root = tmp_path / "preview"
    folder = root / "101"
    folder.mkdir(parents=True)
    Image.new("RGB", (25, 10), "red").save(folder / "000.jpg")
    (root / "status.json").write_text('{"101":{"lively":1234}}')
    doc = json.loads(cameras.gallery(None, {}, root).body)
    assert doc["preview"]
    first, missing = doc["feeds"]
    assert first["title"] == "Harbour" and first["url"] == "/api/cameras/101/000.jpg"
    assert first["lively"] == 1234
    assert missing["lively"] is None
    assert missing["url"] is None
    result = cameras.photo(root, "101", "000.jpg")
    with result.body as f:
        assert result.mime == "image/jpeg" and Image.open(f).size == (25, 10)
    (folder / "001.jpg").symlink_to(catalog)
    assert cameras.photo(root, "101", "001.jpg").status == 404
    assert cameras.photo(None, "101", "000.jpg").status == 404
