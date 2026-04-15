import os
import secrets
import uuid
import json
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from flask import Flask, jsonify, redirect, render_template, request, send_from_directory, session, url_for
from flask_socketio import SocketIO, emit, join_room as socket_join_room
from sqlalchemy import text
from werkzeug.utils import secure_filename

from config import Config
from models import Room, Song, Vote, db


socketio = SocketIO(cors_allowed_origins="*", async_mode="threading")


def create_app() -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)
    apply_runtime_settings(app)

    db.init_app(app)
    socketio.init_app(app)

    with app.app_context():
        db.create_all()
        ensure_sqlite_schema()
    ensure_music_library(app)

    @app.get("/")
    def index():
        ensure_user_session_id()
        return render_template("index.html", jamendo_enabled=bool(app.config.get("JAMENDO_CLIENT_ID")))

    @app.get("/settings")
    def settings_page():
        return render_template(
            "settings.html",
            jamendo_client_id=app.config.get("JAMENDO_CLIENT_ID", ""),
            saved=request.args.get("saved") == "1",
        )

    @app.post("/settings")
    def save_settings():
        jamendo_client_id = (request.form.get("jamendo_client_id") or "").strip()
        app.config["JAMENDO_CLIENT_ID"] = jamendo_client_id
        save_runtime_settings(app, {"JAMENDO_CLIENT_ID": jamendo_client_id})
        return redirect(url_for("settings_page", saved=1))

    @app.post("/create_room")
    def create_room():
        admin_name = (request.form.get("admin_name") or "").strip() or "Admin"
        room_code = generate_room_code()
        admin_code = generate_admin_code()
        admin_sid = ensure_user_session_id()
        session["nickname"] = admin_name[:64]

        room = Room(room_code=room_code, admin_session_id=admin_sid, admin_code=admin_code)
        db.session.add(room)
        db.session.commit()
        return redirect(url_for("admin_room", room_code=room_code))

    @app.post("/join")
    def join():
        room_code = (request.form.get("room_code") or "").strip().upper()
        nickname = (request.form.get("nickname") or "").strip() or "Invité"

        room = Room.query.filter_by(room_code=room_code).first()
        if not room:
            return render_template("index.html", error="Code de salle invalide.")

        ensure_user_session_id()
        session["nickname"] = nickname[:64]
        return redirect(url_for("guest_room", room_code=room_code))

    @app.get("/admin/<room_code>")
    def admin_room(room_code: str):
        room = Room.query.filter_by(room_code=room_code.upper()).first_or_404()
        if not is_admin(room):
            return redirect(url_for("guest_room", room_code=room.room_code))
        return render_template(
            "admin.html",
            room=room,
            nickname=session.get("nickname", "Admin"),
            tracks=list_library_tracks(app),
            jamendo_enabled=bool(app.config.get("JAMENDO_CLIENT_ID")),
            is_admin=True,
            state=build_room_state(room),
        )

    @app.get("/room/<room_code>")
    def guest_room(room_code: str):
        room = Room.query.filter_by(room_code=room_code.upper()).first_or_404()
        return render_template(
            "room.html",
            room=room,
            nickname=session.get("nickname", "Invité"),
            tracks=list_library_tracks(app),
            jamendo_enabled=bool(app.config.get("JAMENDO_CLIENT_ID")),
            is_admin=is_admin(room),
            state=build_room_state(room),
        )

    @app.post("/add_song")
    def add_song():
        payload = request.get_json(silent=True) or request.form
        room_code = (payload.get("room_code") or "").strip().upper()
        file_path = (payload.get("file_path") or "").strip()
        title = (payload.get("title") or "").strip()
        artist = (payload.get("artist") or "").strip() or "Inconnu"

        room = Room.query.filter_by(room_code=room_code).first()
        if not room:
            return jsonify({"ok": False, "error": "Salle introuvable"}), 404
        if not is_allowed_audio(app, file_path):
            return jsonify({"ok": False, "error": "Fichier audio non autorisé"}), 400

        if not title:
            inferred_artist, inferred_title = split_track_name(Path(file_path).name)
            title = inferred_title
            if artist == "Inconnu":
                artist = inferred_artist

        song = Song(
            title=title[:255] or "Titre inconnu",
            artist=artist[:255] or "Inconnu",
            file_path=file_path,
            source="local",
            stream_url=None,
            room_id=room.id,
            added_by=session.get("nickname", "Invité")[:64],
        )
        db.session.add(song)
        db.session.flush()

        if room.current_song_id is None:
            room.current_song_id = song.id
            room.is_playing = True
        db.session.commit()

        emit_room_state(room)
        return jsonify({"ok": True})

    @app.get("/api/jamendo/search")
    def jamendo_search():
        q = (request.args.get("q") or "").strip()
        if not q:
            return jsonify({"ok": True, "tracks": []})
        if not app.config.get("JAMENDO_CLIENT_ID"):
            return jsonify({"ok": False, "error": "Jamendo non configuré (JAMENDO_CLIENT_ID manquant)."}), 400
        try:
            tracks = search_jamendo_tracks(app.config["JAMENDO_CLIENT_ID"], q)
            return jsonify({"ok": True, "tracks": tracks})
        except Exception:
            return jsonify({"ok": False, "error": "Recherche Jamendo indisponible."}), 502

    @app.post("/add_online_song")
    def add_online_song():
        payload = request.get_json(silent=True) or request.form
        room_code = (payload.get("room_code") or "").strip().upper()
        source = (payload.get("source") or "").strip().lower()
        external_id = (payload.get("external_id") or "").strip()
        title = (payload.get("title") or "").strip()
        artist = (payload.get("artist") or "").strip() or "Inconnu"
        stream_url = (payload.get("stream_url") or "").strip()
        if source != "jamendo":
            return jsonify({"ok": False, "error": "Source non supportée"}), 400
        if not (external_id and title and stream_url):
            return jsonify({"ok": False, "error": "Données incomplètes"}), 400

        room = Room.query.filter_by(room_code=room_code).first()
        if not room:
            return jsonify({"ok": False, "error": "Salle introuvable"}), 404

        song = Song(
            title=title[:255],
            artist=artist[:255],
            file_path="",
            source="jamendo",
            stream_url=stream_url[:1024],
            external_id=external_id[:64],
            room_id=room.id,
            added_by=session.get("nickname", "Invité")[:64],
        )
        db.session.add(song)
        db.session.flush()
        if room.current_song_id is None:
            room.current_song_id = song.id
            room.is_playing = True
        db.session.commit()
        emit_room_state(room)
        return jsonify({"ok": True})

    @app.post("/upload_track")
    def upload_track():
        room_code = (request.form.get("room_code") or "").strip().upper()
        room = Room.query.filter_by(room_code=room_code).first()
        if not room:
            return jsonify({"ok": False, "error": "Salle introuvable"}), 404
        if not is_admin(room):
            return jsonify({"ok": False, "error": "Action admin uniquement"}), 403
        if "audio_file" not in request.files:
            return jsonify({"ok": False, "error": "Aucun fichier"}), 400
        f = request.files["audio_file"]
        if not f or not f.filename:
            return jsonify({"ok": False, "error": "Nom de fichier invalide"}), 400

        filename = secure_filename(f.filename)
        if not filename:
            return jsonify({"ok": False, "error": "Nom de fichier invalide"}), 400
        ext = Path(filename).suffix.lower()
        if ext not in app.config["ALLOWED_AUDIO_EXTENSIONS"]:
            return jsonify({"ok": False, "error": "Format non supporté"}), 400

        folder = get_music_library_path(app)
        target = folder / filename
        i = 1
        while target.exists():
            target = folder / f"{Path(filename).stem}_{i}{ext}"
            i += 1
        f.save(target)
        socketio.emit("library_updated", {"tracks": list_library_tracks(app)}, room=room_code)
        return jsonify({"ok": True, "file_path": target.name})

    @app.post("/vote")
    def vote():
        payload = request.get_json(silent=True) or request.form
        room_code = (payload.get("room_code") or "").strip().upper()
        song_id = payload.get("song_id")
        if not song_id:
            return jsonify({"ok": False, "error": "song_id requis"}), 400

        room = Room.query.filter_by(room_code=room_code).first()
        song = Song.query.filter_by(id=song_id).first()
        if not room or not song or song.room_id != room.id:
            return jsonify({"ok": False, "error": "Musique introuvable"}), 404
        if song.played:
            return jsonify({"ok": False, "error": "Musique déjà jouée"}), 400

        user_sid = ensure_user_session_id()
        existing = Vote.query.filter_by(song_id=song.id, user_session_id=user_sid).first()
        if existing:
            db.session.delete(existing)
            song.votes = max(0, song.votes - 1)
        else:
            db.session.add(Vote(song_id=song.id, user_session_id=user_sid))
            song.votes += 1

        db.session.commit()
        emit_room_state(room)
        return jsonify({"ok": True})

    @app.post("/next_song")
    def next_song():
        payload = request.get_json(silent=True) or request.form
        room_code = (payload.get("room_code") or "").strip().upper()
        room = Room.query.filter_by(room_code=room_code).first()
        if not room:
            return jsonify({"ok": False, "error": "Salle introuvable"}), 404
        if not is_admin(room):
            return jsonify({"ok": False, "error": "Action admin uniquement"}), 403

        move_to_next_song(room)
        emit_room_state(room)
        return jsonify({"ok": True})

    @app.post("/toggle_play")
    def toggle_play():
        payload = request.get_json(silent=True) or request.form
        room_code = (payload.get("room_code") or "").strip().upper()
        room = Room.query.filter_by(room_code=room_code).first()
        if not room:
            return jsonify({"ok": False, "error": "Salle introuvable"}), 404
        if not is_admin(room):
            return jsonify({"ok": False, "error": "Action admin uniquement"}), 403

        room.is_playing = not room.is_playing
        db.session.commit()
        emit_room_state(room)
        return jsonify({"ok": True, "is_playing": room.is_playing})

    @app.get("/media/<path:filename>")
    def media_file(filename: str):
        if not is_allowed_audio(app, filename):
            return jsonify({"ok": False, "error": "Fichier non autorisé"}), 403
        folder = get_music_library_path(app)
        return send_from_directory(folder, filename)

    @app.get("/api/library/<room_code>")
    def api_library(room_code: str):
        room = Room.query.filter_by(room_code=room_code.upper()).first()
        if not room:
            return jsonify({"ok": False, "error": "Salle introuvable"}), 404
        return jsonify({"ok": True, "tracks": list_library_tracks(app)})

    @socketio.on("join_room")
    def on_join_room(data):
        room_code = ((data or {}).get("room_code") or "").strip().upper()
        if not room_code:
            return
        room = Room.query.filter_by(room_code=room_code).first()
        if not room:
            return
        socket_join_room(room_code)
        emit("room_state", build_room_state(room))

    return app


def generate_room_code() -> str:
    while True:
        code = secrets.token_hex(3).upper()[:6]
        if not Room.query.filter_by(room_code=code).first():
            return code


def generate_admin_code() -> str:
    return f"DJ-{secrets.token_hex(2).upper()}"


def ensure_user_session_id() -> str:
    sid = session.get("user_session_id")
    if not sid:
        sid = uuid.uuid4().hex
        session["user_session_id"] = sid
    return sid


def is_admin(room: Room) -> bool:
    return ensure_user_session_id() == room.admin_session_id


def get_music_library_path(app: Flask) -> Path:
    base = Path(app.root_path)
    path = Path(app.config["MUSIC_LIBRARY_PATH"])
    if not path.is_absolute():
        path = (base / path).resolve()
    return path


def ensure_music_library(app: Flask) -> None:
    folder = get_music_library_path(app)
    folder.mkdir(parents=True, exist_ok=True)
    readme = folder / "README.txt"
    if not readme.exists():
        readme.write_text(
            "Place your audio files here (.mp3, .wav, .ogg).\n"
            "Example: Artist - Title.mp3\n",
            encoding="utf-8",
        )


def get_runtime_settings_path(app: Flask) -> Path:
    return Path(app.instance_path) / "runtime_settings.json"


def apply_runtime_settings(app: Flask) -> None:
    os.makedirs(app.instance_path, exist_ok=True)
    path = get_runtime_settings_path(app)
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return
    if isinstance(data, dict):
        if isinstance(data.get("JAMENDO_CLIENT_ID"), str):
            app.config["JAMENDO_CLIENT_ID"] = data["JAMENDO_CLIENT_ID"].strip()


def save_runtime_settings(app: Flask, data: dict) -> None:
    os.makedirs(app.instance_path, exist_ok=True)
    path = get_runtime_settings_path(app)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def ensure_sqlite_schema() -> None:
    room_cols = db.session.execute(text("PRAGMA table_info(rooms)")).all()
    room_names = {r[1] for r in room_cols}
    if "admin_code" not in room_names:
        db.session.execute(text("ALTER TABLE rooms ADD COLUMN admin_code VARCHAR(12)"))
        db.session.execute(text("UPDATE rooms SET admin_code = 'DJ-LEGACY' WHERE admin_code IS NULL"))
    song_cols = db.session.execute(text("PRAGMA table_info(songs)")).all()
    song_names = {r[1] for r in song_cols}
    if "source" not in song_names:
        db.session.execute(text("ALTER TABLE songs ADD COLUMN source VARCHAR(20) NOT NULL DEFAULT 'local'"))
    if "stream_url" not in song_names:
        db.session.execute(text("ALTER TABLE songs ADD COLUMN stream_url VARCHAR(1024)"))
    if "external_id" not in song_names:
        db.session.execute(text("ALTER TABLE songs ADD COLUMN external_id VARCHAR(64)"))
    db.session.commit()


def is_allowed_audio(app: Flask, file_path: str) -> bool:
    ext = Path(file_path).suffix.lower()
    if ext not in app.config["ALLOWED_AUDIO_EXTENSIONS"]:
        return False
    candidate = Path(file_path)
    if candidate.is_absolute():
        return False
    if ".." in candidate.parts:
        return False
    full = (get_music_library_path(app) / candidate).resolve()
    return str(full).startswith(str(get_music_library_path(app).resolve()))


def split_track_name(name: str) -> tuple[str, str]:
    stem = Path(name).stem
    if " - " in stem:
        artist, title = stem.split(" - ", 1)
        return artist.strip() or "Inconnu", title.strip() or stem
    return "Inconnu", stem


def list_library_tracks(app: Flask) -> list[dict]:
    folder = get_music_library_path(app)
    tracks: list[dict] = []
    for file in sorted(folder.iterdir(), key=lambda x: x.name.lower()):
        if not file.is_file():
            continue
        if file.suffix.lower() not in app.config["ALLOWED_AUDIO_EXTENSIONS"]:
            continue
        artist, title = split_track_name(file.name)
        tracks.append(
            {
                "file_path": file.name,
                "title": title,
                "artist": artist,
            }
        )
    return tracks


def build_room_state(room: Room) -> dict:
    ensure_user_session_id()
    songs = Song.query.filter_by(room_id=room.id, played=False).all()
    songs_sorted = sorted(songs, key=lambda s: (-s.votes, s.created_at))
    current = Song.query.filter_by(id=room.current_song_id).first() if room.current_song_id else None
    voted_song_ids = {
        v.song_id
        for v in Vote.query.filter_by(user_session_id=session.get("user_session_id")).all()
    }
    return {
        "room": {
            "code": room.room_code,
            "is_admin": is_admin(room),
            "is_playing": room.is_playing,
        },
        "current_song": song_to_dict(current, voted_song_ids) if current else None,
        "queue": [song_to_dict(song, voted_song_ids) for song in songs_sorted],
    }


def song_to_dict(song: Song | None, voted_song_ids: set[int] | None = None) -> dict | None:
    if not song:
        return None
    voted_song_ids = voted_song_ids or set()
    return {
        "id": song.id,
        "title": song.title,
        "artist": song.artist,
        "file_path": song.file_path,
        "source": song.source,
        "stream_url": song.stream_url,
        "votes": song.votes,
        "added_by": song.added_by,
        "played": song.played,
        "viewer_voted": song.id in voted_song_ids,
    }


def move_to_next_song(room: Room) -> None:
    if room.current_song_id:
        current = Song.query.filter_by(id=room.current_song_id).first()
        if current:
            current.played = True

    next_song = (
        Song.query.filter_by(room_id=room.id, played=False)
        .order_by(Song.votes.desc(), Song.created_at.asc())
        .first()
    )
    room.current_song_id = next_song.id if next_song else None
    room.is_playing = next_song is not None
    db.session.commit()


def emit_room_state(room: Room) -> None:
    socketio.emit("room_state", build_room_state(room), room=room.room_code)


def search_jamendo_tracks(client_id: str, query: str) -> list[dict]:
    params = urlencode(
        {
            "client_id": client_id,
            "format": "json",
            "limit": 12,
            "namesearch": query,
            "include": "musicinfo",
        }
    )
    req = Request(
        f"https://api.jamendo.com/v3.0/tracks/?{params}",
        headers={"User-Agent": "MusicParty/1.0"},
    )
    with urlopen(req, timeout=8) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    results = []
    for item in data.get("results", []):
        audio = item.get("audio")
        if not audio:
            continue
        results.append(
            {
                "external_id": str(item.get("id", "")),
                "title": item.get("name") or "Titre inconnu",
                "artist": item.get("artist_name") or "Inconnu",
                "stream_url": audio,
            }
        )
    return results


app = create_app()


if __name__ == "__main__":
    socketio.run(
        app,
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "5000")),
        debug=False,
        use_reloader=False,
        allow_unsafe_werkzeug=True,
    )
