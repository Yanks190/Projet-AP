import os


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-secret-key-change-me")
    SQLALCHEMY_DATABASE_URI = os.environ.get("DATABASE_URL", "sqlite:///database.db")
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    MUSIC_LIBRARY_PATH = os.environ.get("MUSIC_LIBRARY_PATH", "music_library")
    ALLOWED_AUDIO_EXTENSIONS = {".mp3", ".wav", ".ogg"}
    JAMENDO_CLIENT_ID = os.environ.get("JAMENDO_CLIENT_ID", "")
