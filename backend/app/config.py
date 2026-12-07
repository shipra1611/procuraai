import os


def database_url() -> str:
    return os.environ["DATABASE_URL"]


def jwt_secret() -> str:
    s = os.environ.get("JWT_SECRET", "")
    if len(s) < 32:
        raise RuntimeError("JWT_SECRET must be set to at least 32 characters")
    return s


TOKEN_TTL_SECONDS = int(os.environ.get("TOKEN_TTL_SECONDS", "3600"))
