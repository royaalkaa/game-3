import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from photo_hunt.app import create_app
from photo_hunt.config import Settings, VisionMode
from photo_hunt.rooms import AdvanceMode, PlanRound, advance_for
from photo_hunt.vision import CheckResult

HOST = "host-secret-123"
JPEG = bytes.fromhex("ffd8ff") + b"0" * 10
PNG = bytes.fromhex("89504e470d0a1a0a") + b"0" * 10


class AlwaysYes:
    async def check(self, photo: bytes, item: str) -> CheckResult | None:
        return CheckResult(match=True, confidence=0.99, reason="ок")


class AlwaysNo:
    async def check(self, photo: bytes, item: str) -> CheckResult | None:
        return CheckResult(match=False, confidence=0.99, reason="нет")


@pytest.mark.parametrize(
    ("step", "alive", "final", "expected"),
    [
        (PlanRound("a"), 10, False, 5),
        (PlanRound("a"), 3, False, 2),
        (PlanRound("a"), 2, False, 1),
        (PlanRound("a", AdvanceMode.FIXED, 4), 10, False, 4),
        # Число больше живых подрезается: хотя бы один должен выбыть.
        (PlanRound("a", AdvanceMode.FIXED, 50), 4, False, 3),
        (PlanRound("a", AdvanceMode.FIXED, 4), 10, True, 1),
        (PlanRound("a"), 10, True, 1),
    ],
)
def test_advance_for(step, alive, final, expected):
    assert advance_for(step, alive, final) == expected


def make_client(tmp_path: Path, checker) -> TestClient:
    music = tmp_path / "music"
    music.mkdir()
    (music / "a.mp3").write_bytes(b"ID3a")
    (music / "a.png").write_bytes(PNG)
    songs = [
        {
            "id": "a",
            "title": "Песня А",
            "item": "кружка",
            "file": "a.mp3",
            "image": "a.png",
            "hunt_seconds": 20,
        },
        {"id": "b", "title": "Песня Б", "item": "очки", "stop_at": 12},
    ]
    (tmp_path / "songs.json").write_text(json.dumps(songs), encoding="utf-8")
    settings = Settings(
        host_token=HOST,
        vision_mode=VisionMode.FAKE,
        songs_file=tmp_path / "songs.json",
        music_dir=music,
        public_url="https://game.test",
    )
    client = TestClient(create_app(settings, checker=checker), base_url="https://testserver")
    client.__enter__()
    assert client.post("/api/admin/login", json={"password": HOST}).status_code == 204
    return client


@pytest.fixture
def client(tmp_path: Path):
    c = make_client(tmp_path, AlwaysYes())
    yield c
    c.__exit__(None, None, None)


def create(client, rounds, **extra):
    r = client.post("/api/admin/rooms", json={"title": "Т", "rounds": rounds, **extra})
    assert r.status_code == 201, r.text
    return r.json()["code"]


def join(client, code, n):
    return [
        client.post(f"/api/rooms/{code}/join", json={"name": f"p{i}"}).json()["token"]
        for i in range(n)
    ]


def photo(client, code, token):
    return client.post(
        f"/api/rooms/{code}/photo",
        files={"photo": ("p.jpg", JPEG, "image/jpeg")},
        headers={"X-Player-Token": token},
    )


def state(client, code):
    return client.get(f"/api/admin/rooms/{code}/state").json()


def play_round(client, code, tokens):
    nxt = client.post(f"/api/admin/rooms/{code}/next")
    assert nxt.status_code == 200, nxt.text
    assert client.post(f"/api/admin/rooms/{code}/hunt", json={}).status_code == 200
    for t in tokens:
        photo(client, code, t)
    return nxt.json(), client.post(f"/api/admin/rooms/{code}/finish").json()


def test_plan_validation(client):
    bad_song = client.post("/api/admin/rooms", json={"title": "Т", "rounds": [{"song_id": "z"}]})
    assert bad_song.status_code == 404
    no_number = client.post(
        "/api/admin/rooms", json={"title": "Т", "rounds": [{"song_id": "a", "mode": "fixed"}]}
    )
    assert no_number.status_code == 409
    empty = client.post("/api/admin/rooms", json={"title": "Т", "rounds": []})
    assert empty.status_code == 422


def test_game_follows_plan_to_winner(client):
    code = create(
        client,
        [{"song_id": "a"}, {"song_id": "b", "mode": "fixed", "advance": 2}, {"song_id": "a"}],
    )
    tokens = join(client, code, 6)
    s = state(client, code)
    assert [p["title"] for p in s["plan"]] == ["Песня А", "Песня Б", "Песня А"]
    assert s["plan"][-1]["final"] is True
    assert [p["hunt_seconds"] for p in s["plan"]] == [20, 90, 20]
    assert s["next_song_id"] == "a"

    started, finished = play_round(client, code, tokens)
    assert started == {"round_no": 1, "advance": 3}  # половина от 6
    assert finished == {"survivors": 3}
    s = state(client, code)
    assert s["plan_pos"] == 1 and s["next_song_id"] == "b"

    started, finished = play_round(client, code, tokens[:3])
    assert started["advance"] == 2 and finished == {"survivors": 2}

    started, finished = play_round(client, code, tokens[:2])
    assert started["advance"] == 1
    s = state(client, code)
    assert s["phase"] == "finished" and s["survivors"][0]["name"] == "p0"
    assert [(e["place"], e["name"]) for e in s["podium"]] == [(1, "p0"), (2, "p1"), (3, "p2")]
    assert client.post(f"/api/admin/rooms/{code}/next").status_code == 409


def test_hunt_uses_song_seconds(client):
    # У песни «a» 20 секунд на фото, у «b» стандартные 90.
    code = create(client, [{"song_id": "a"}, {"song_id": "b"}, {"song_id": "a"}])
    tokens = join(client, code, 4)
    client.post(f"/api/admin/rooms/{code}/next")
    client.post(f"/api/admin/rooms/{code}/hunt", json={})
    assert state(client, code)["seconds_left"] == 20
    for t in tokens:
        photo(client, code, t)
    client.post(f"/api/admin/rooms/{code}/finish")
    client.post(f"/api/admin/rooms/{code}/next")
    client.post(f"/api/admin/rooms/{code}/hunt", json={})
    assert state(client, code)["seconds_left"] == 90


def test_round_with_own_item(client):
    code = create(client, [{"song_id": "a", "item": "  шапка "}, {"song_id": "a"}])
    s = state(client, code)
    assert s["plan"][0]["item"] == "шапка" and s["plan"][0]["custom_item"] == "шапка"
    assert s["plan"][0]["has_image"] is False and s["plan"][1]["item"] == "кружка"
    join(client, code, 2)
    client.post(f"/api/admin/rooms/{code}/next")
    client.post(f"/api/admin/rooms/{code}/hunt", json={})
    s = state(client, code)
    # Фото у песни показывает кружку, к шапке оно не подходит.
    assert s["item"] == "шапка" and s["item_image"] is None
    assert client.get(f"/api/rooms/{code}/item-image").status_code == 404


def test_failed_round_replays_same_step(tmp_path: Path):
    c = make_client(tmp_path, AlwaysNo())
    try:
        code = create(c, [{"song_id": "b"}, {"song_id": "a"}])
        tokens = join(c, code, 3)
        _, finished = play_round(c, code, tokens)
        assert finished == {"survivors": 0}
        s = state(c, code)
        assert s["phase"] == "results" and s["plan_pos"] == 0 and s["next_song_id"] == "b"
    finally:
        c.__exit__(None, None, None)


def test_plan_update_only_in_lobby(client):
    code = create(client, [{"song_id": "a"}, {"song_id": "a"}])
    r = client.put(f"/api/admin/rooms/{code}/plan", json={"rounds": [{"song_id": "b"}]})
    assert r.status_code == 200 and r.json()["rounds_total"] == 1
    join(client, code, 2)
    client.post(f"/api/admin/rooms/{code}/next")
    r = client.put(f"/api/admin/rooms/{code}/plan", json={"rounds": [{"song_id": "a"}]})
    assert r.status_code == 409


def test_reset_starts_plan_over(client):
    code = create(client, [{"song_id": "a"}, {"song_id": "b"}])
    tokens = join(client, code, 4)
    play_round(client, code, tokens)
    assert state(client, code)["plan_pos"] == 1
    client.post(f"/api/admin/rooms/{code}/reset")
    s = state(client, code)
    assert s["plan_pos"] == 0 and s["phase"] == "lobby" and s["song"] is None


def test_item_image_only_after_stop(client):
    code = create(client, [{"song_id": "a"}, {"song_id": "a"}])
    tokens = join(client, code, 2)
    url = f"/api/rooms/{code}/item-image"
    assert client.get(url).status_code == 404
    client.post(f"/api/admin/rooms/{code}/next")
    s = state(client, code)
    assert s["song"] == {"id": "a", "stop_at": None, "has_music": True}
    assert s["item_image"] is None
    assert client.get(url).status_code == 404  # песня играет, предмет ещё секрет
    with client.websocket_connect(f"/ws/rooms/{code}/player") as ws:
        ws.send_json({"token": tokens[0]})
        assert ws.receive_json()["item_image"] is None
    client.post(f"/api/admin/rooms/{code}/hunt", json={})
    s = state(client, code)
    assert s["item_image"] == f"/api/rooms/{code}/item-image?r=1"
    assert client.get(url).content == PNG


def test_song_without_image_has_no_item_image(client):
    code = create(client, [{"song_id": "b"}, {"song_id": "a"}])
    join(client, code, 2)
    client.post(f"/api/admin/rooms/{code}/next")
    client.post(f"/api/admin/rooms/{code}/hunt", json={})
    assert state(client, code)["item_image"] is None
    assert client.get(f"/api/rooms/{code}/item-image").status_code == 404


def test_song_image_upload(client, tmp_path: Path):
    songs = {s["id"]: s for s in client.get("/api/admin/songs").json()}
    assert songs["a"]["has_image"] is True and songs["b"]["has_image"] is False
    assert "image" not in songs["a"]
    r = client.put("/api/admin/songs/b/image", files={"image": ("x.jpg", JPEG, "image/jpeg")})
    assert r.status_code == 200 and r.json()["has_image"] is True
    assert client.get("/api/admin/songs/b/image").content == JPEG
    bad = client.put("/api/admin/songs/b/image", files={"image": ("x.jpg", b"<svg/>", "image/svg")})
    assert bad.status_code == 400
    # Удаление песни убирает и её фото с диска.
    client.delete("/api/admin/songs/b")
    assert not [p for p in (tmp_path / "music").iterdir() if p.name.startswith("b-img-")]


def test_wallpaper_and_background(client):
    code = create(client, [{"song_id": "a"}], wallpaper="ocean")
    assert client.get(f"/api/rooms/{code}").json()["wallpaper"] == "ocean"
    r = client.put(f"/api/admin/rooms/{code}/wallpaper", json={"wallpaper": "peach"})
    assert r.json()["wallpaper"] == "peach"
    bad = client.put(f"/api/admin/rooms/{code}/wallpaper", json={"wallpaper": "neon"})
    assert bad.status_code == 422

    up = client.put(
        f"/api/admin/rooms/{code}/background", files={"photo": ("b.png", PNG, "image/png")}
    )
    url = up.json()["background_url"]
    assert url == f"/api/rooms/{code}/background?v=1"
    got = client.get(url)
    assert got.content == PNG and got.headers["content-type"] == "image/png"
    not_image = client.put(
        f"/api/admin/rooms/{code}/background", files={"photo": ("b.txt", b"hello", "text/plain")}
    )
    assert not_image.status_code == 400

    cleared = client.delete(f"/api/admin/rooms/{code}/background").json()
    assert cleared["background_url"] is None
    assert client.get(f"/api/rooms/{code}/background").status_code == 404


def test_host_and_screen_pages(client):
    code = create(client, [{"song_id": "a"}])
    assert "Раунды" in client.get(f"/host/{code}").text
    assert client.get(f"/screen/{code}").is_success
    assert client.get("/static/wallpapers/sunset.svg").is_success


def test_manual_mode_sends_photos_to_host(tmp_path: Path):
    from photo_hunt.vision import ManualChecker

    c = make_client(tmp_path, ManualChecker())
    try:
        code = create(c, [{"song_id": "a"}, {"song_id": "a"}])
        tokens = join(c, code, 2)
        c.post(f"/api/admin/rooms/{code}/next")
        c.post(f"/api/admin/rooms/{code}/hunt", json={})
        photo(c, code, tokens[0])
        sub = state(c, code)["submissions"][0]
        assert sub["verdict"] == "review" and sub["reason"] == "Проверяет ведущий"
        c.post(f"/api/admin/rooms/{code}/decide/{sub['id']}", json={"accept": False})
        assert state(c, code)["submissions"][0]["verdict"] == "rejected"
    finally:
        c.__exit__(None, None, None)
    # Ключ OpenAI в ручном режиме не нужен.
    Settings(host_token=HOST, vision_mode=VisionMode.MANUAL)


def test_ai_toggle_per_room(tmp_path: Path):
    c = make_client(tmp_path, AlwaysNo())
    try:
        code = create(c, [{"song_id": "a"}, {"song_id": "a"}], ai_check=False)
        s = state(c, code)
        assert s["ai_check"] is False and s["ai_available"] is True
        tokens = join(c, code, 2)
        c.post(f"/api/admin/rooms/{code}/next")
        c.post(f"/api/admin/rooms/{code}/hunt", json={})
        photo(c, code, tokens[0])
        # ИИ выключен: модель отказала бы, но фото ушло ведущему.
        assert state(c, code)["submissions"][0]["verdict"] == "review"
        r = c.put(f"/api/admin/rooms/{code}/ai", json={"enabled": True})
        assert r.json() == {"ai_check": True, "ai_available": True}
        photo(c, code, tokens[1])
        verdicts = {x["name"]: x["verdict"] for x in state(c, code)["submissions"]}
        assert verdicts["p1"] == "rejected"
    finally:
        c.__exit__(None, None, None)


def test_ai_unavailable_in_manual_mode(tmp_path: Path):
    from photo_hunt.vision import ManualChecker

    c = make_client(tmp_path, ManualChecker())
    try:
        code = create(c, [{"song_id": "a"}])
        assert state(c, code)["ai_available"] is False
    finally:
        c.__exit__(None, None, None)
