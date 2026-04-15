from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy


db = SQLAlchemy()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Room(db.Model):
    __tablename__ = "rooms"

    id = db.Column(db.Integer, primary_key=True)
    room_code = db.Column(db.String(10), unique=True, nullable=False, index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    admin_session_id = db.Column(db.String(64), nullable=False, index=True)
    admin_code = db.Column(db.String(12), nullable=False, index=True)

    is_playing = db.Column(db.Boolean, nullable=False, default=False)
    current_song_id = db.Column(db.Integer, db.ForeignKey("songs.id"), nullable=True)

    songs = db.relationship(
        "Song",
        backref="room",
        cascade="all, delete-orphan",
        foreign_keys="Song.room_id",
        lazy=True,
    )


class Song(db.Model):
    __tablename__ = "songs"

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    artist = db.Column(db.String(255), nullable=False, default="Inconnu")
    file_path = db.Column(db.String(512), nullable=False)
    source = db.Column(db.String(20), nullable=False, default="local", index=True)
    stream_url = db.Column(db.String(1024), nullable=True)
    external_id = db.Column(db.String(64), nullable=True, index=True)
    votes = db.Column(db.Integer, nullable=False, default=0)
    room_id = db.Column(db.Integer, db.ForeignKey("rooms.id"), nullable=False, index=True)
    added_by = db.Column(db.String(64), nullable=False, default="Invité")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, index=True)
    played = db.Column(db.Boolean, nullable=False, default=False, index=True)


class Vote(db.Model):
    __tablename__ = "votes"

    id = db.Column(db.Integer, primary_key=True)
    song_id = db.Column(db.Integer, db.ForeignKey("songs.id"), nullable=False, index=True)
    user_session_id = db.Column(db.String(64), nullable=False, index=True)

    __table_args__ = (db.UniqueConstraint("song_id", "user_session_id", name="uq_vote_song_user"),)
