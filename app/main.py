import re
import hashlib
import psycopg
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Cookie, Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .auth import SESSION_DAYS, hash_password, hash_session_token, new_session, verify_password
from .config import settings
from .database import Database
from .llm import LLMClient, OpenAICompatibleClient


STATIC_DIR = Path(__file__).resolve().parent / "static"
EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=128)


class ConversationTitle(BaseModel):
    title: str = Field(max_length=60)


class MessageInput(BaseModel):
    content: str = Field(min_length=1, max_length=10_000)


def create_app(database_url: str | None = None, llm_client: LLMClient | None = None, *, usage_scope: str = "global", daily_limit: int | None = None) -> FastAPI:
    app = FastAPI(title="AI Chat Lite")
    app.state.db = Database(database_url or settings.database_url)
    app.state.usage_scope = usage_scope
    app.state.daily_limit = settings.ai_daily_limit if daily_limit is None else daily_limit
    if app.state.daily_limit < 0:
        raise ValueError("AI_DAILY_LIMIT must be non-negative")
    app.state.llm = llm_client or OpenAICompatibleClient(settings)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    def current_user(request: Request, session_token: str | None = Cookie(default=None)):
        if not session_token:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Требуется вход")
        token_hash = hash_session_token(session_token)
        now = datetime.now(timezone.utc).isoformat()
        with request.app.state.db.connect() as connection:
            user = connection.execute(
                """SELECT users.id, users.email FROM clarity_app.sessions
                   JOIN clarity_app.users ON users.id = sessions.user_id
                   WHERE sessions.token_hash = %s AND sessions.expires_at > %s""",
                (token_hash, now),
            ).fetchone()
        if not user:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Сессия истекла")
        return dict(user)

    def set_session(response: Response, connection: psycopg.Connection, user_id: int) -> None:
        token, token_hash, expires_at = new_session()
        connection.execute(
            "INSERT INTO clarity_app.sessions (user_id, token_hash, expires_at) VALUES (%s, %s, %s)",
            (user_id, token_hash, expires_at),
        )
        response.set_cookie(
            "session_token",
            token,
            max_age=SESSION_DAYS * 24 * 60 * 60,
            httponly=True,
            secure=settings.cookie_secure,
            samesite="lax",
            path="/",
        )

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(STATIC_DIR / "index.html")

    @app.post("/api/auth/register", status_code=201)
    async def register(credentials: Credentials, response: Response, request: Request):
        email = credentials.email.strip().lower()
        if not EMAIL_PATTERN.match(email):
            raise HTTPException(status_code=422, detail="Введите корректный email")
        with request.app.state.db.connect() as connection:
            try:
                cursor = connection.execute(
                    "INSERT INTO clarity_app.users (email, password_hash) VALUES (%s, %s) RETURNING id",
                    (email, hash_password(credentials.password)),
                )
            except psycopg.errors.UniqueViolation:
                raise HTTPException(status_code=409, detail="Пользователь с таким email уже существует")
            set_session(response, connection, cursor.fetchone()["id"])
        return {"email": email}

    @app.post("/api/auth/login")
    async def login(credentials: Credentials, response: Response, request: Request):
        email = credentials.email.strip().lower()
        account_hash = hashlib.sha256(email.encode("utf-8")).hexdigest()
        with request.app.state.db.connect() as connection:
            allowed = connection.execute(
                """INSERT INTO clarity_app.login_limits (account_hash, window_start, attempts)
                   VALUES (%s, now(), 1)
                   ON CONFLICT (account_hash) DO UPDATE SET
                     attempts = CASE WHEN clarity_app.login_limits.window_start <= now() - interval '15 minutes'
                                     THEN 1 ELSE clarity_app.login_limits.attempts + 1 END,
                     window_start = CASE WHEN clarity_app.login_limits.window_start <= now() - interval '15 minutes'
                                         THEN now() ELSE clarity_app.login_limits.window_start END
                   WHERE clarity_app.login_limits.window_start <= now() - interval '15 minutes'
                      OR clarity_app.login_limits.attempts < 5
                   RETURNING attempts""", (account_hash,),
            ).fetchone()
        if not allowed:
            raise HTTPException(status_code=429, detail="Слишком много попыток входа. Попробуйте через 15 минут.")
        with request.app.state.db.connect() as connection:
            user = connection.execute(
                "SELECT id, email, password_hash FROM clarity_app.users WHERE email = %s", (email,)
            ).fetchone()
            if not user or not verify_password(credentials.password, user["password_hash"]):
                raise HTTPException(status_code=401, detail="Неверный email или пароль")
            set_session(response, connection, user["id"])
        return {"email": user["email"]}

    @app.post("/api/auth/logout", status_code=204)
    async def logout(request: Request, response: Response, session_token: str | None = Cookie(default=None)):
        if session_token:
            with request.app.state.db.connect() as connection:
                connection.execute("DELETE FROM clarity_app.sessions WHERE token_hash = %s", (hash_session_token(session_token),))
        response.delete_cookie("session_token", path="/")

    @app.get("/api/auth/me")
    async def me(user=Depends(current_user)):
        return user

    @app.get("/api/conversations")
    async def list_conversations(request: Request, user=Depends(current_user)):
        with request.app.state.db.connect() as connection:
            rows = connection.execute(
                """SELECT id, title, created_at, updated_at FROM clarity_app.conversations
                   WHERE user_id = %s ORDER BY updated_at DESC, id DESC""",
                (user["id"],),
            ).fetchall()
        return [dict(row) for row in rows]

    @app.post("/api/conversations", status_code=201)
    async def create_conversation(request: Request, user=Depends(current_user)):
        with request.app.state.db.connect() as connection:
            cursor = connection.execute(
                "INSERT INTO clarity_app.conversations (user_id) VALUES (%s) RETURNING id", (user["id"],)
            )
            row = connection.execute(
                "SELECT id, title, created_at, updated_at FROM clarity_app.conversations WHERE id = %s",
                (cursor.fetchone()["id"],),
            ).fetchone()
        return dict(row)

    @app.get("/api/conversations/{conversation_id}")
    async def get_conversation(conversation_id: int, request: Request, user=Depends(current_user)):
        with request.app.state.db.connect() as connection:
            conversation = connection.execute(
                "SELECT id, title, created_at, updated_at FROM clarity_app.conversations WHERE id = %s AND user_id = %s",
                (conversation_id, user["id"]),
            ).fetchone()
            if not conversation:
                raise HTTPException(status_code=404, detail="Диалог не найден")
            messages = connection.execute(
                "SELECT id, role, content, created_at FROM clarity_app.messages WHERE conversation_id = %s ORDER BY id",
                (conversation_id,),
            ).fetchall()
        result = dict(conversation)
        result["messages"] = [dict(message) for message in messages]
        return result

    @app.patch("/api/conversations/{conversation_id}")
    async def rename_conversation(conversation_id: int, payload: ConversationTitle, request: Request, user=Depends(current_user)):
        title = payload.title.strip()
        if not title:
            raise HTTPException(status_code=422, detail="Название диалога не может быть пустым")
        with request.app.state.db.connect() as connection:
            conversation = connection.execute(
                """UPDATE clarity_app.conversations SET title = %s
                   WHERE id = %s AND user_id = %s
                   RETURNING id, title, created_at, updated_at""",
                (title, conversation_id, user["id"]),
            ).fetchone()
            if not conversation:
                raise HTTPException(status_code=404, detail="Диалог не найден")
        return dict(conversation)

    @app.delete("/api/conversations/{conversation_id}", status_code=204)
    async def delete_conversation(conversation_id: int, request: Request, user=Depends(current_user)):
        with request.app.state.db.connect() as connection:
            cursor = connection.execute(
                "DELETE FROM clarity_app.conversations WHERE id = %s AND user_id = %s",
                (conversation_id, user["id"]),
            )
            if cursor.rowcount == 0:
                raise HTTPException(status_code=404, detail="Диалог не найден")

    @app.post("/api/conversations/{conversation_id}/messages", status_code=201)
    async def send_message(
        conversation_id: int,
        message: MessageInput,
        request: Request,
        user=Depends(current_user),
    ):
        content = message.content.strip()
        if not content:
            raise HTTPException(status_code=422, detail="Сообщение не может быть пустым")

        now = datetime.now(timezone.utc).isoformat()
        with request.app.state.db.connect() as connection:
            conversation = connection.execute(
                "SELECT id, title FROM clarity_app.conversations WHERE id = %s AND user_id = %s",
                (conversation_id, user["id"]),
            ).fetchone()
            if not conversation:
                raise HTTPException(status_code=404, detail="Диалог не найден")
            if request.app.state.daily_limit == 0:
                raise HTTPException(status_code=429, detail="Дневной лимит запросов к AI исчерпан. Попробуйте завтра (по UTC).")
            quota = connection.execute(
                """INSERT INTO clarity_app.ai_daily_usage (scope, day, used)
                   VALUES (%s, (now() AT TIME ZONE 'UTC')::date, 1)
                   ON CONFLICT (scope, day) DO UPDATE SET used = clarity_app.ai_daily_usage.used + 1
                   WHERE clarity_app.ai_daily_usage.used < %s
                   RETURNING used""", (request.app.state.usage_scope, request.app.state.daily_limit),
            ).fetchone()
            if not quota:
                raise HTTPException(status_code=429, detail="Дневной лимит запросов к AI исчерпан. Попробуйте завтра (по UTC).")
            count = connection.execute(
                "SELECT COUNT(*) AS value FROM clarity_app.messages WHERE conversation_id = %s", (conversation_id,)
            ).fetchone()["value"]
            connection.execute(
                "INSERT INTO clarity_app.messages (conversation_id, role, content) VALUES (%s, 'user', %s)",
                (conversation_id, content),
            )
            title = " ".join(content.split())[:60] if count == 0 and conversation["title"] == "Новый диалог" else conversation["title"]
            connection.execute(
                "UPDATE clarity_app.conversations SET title = %s, updated_at = %s WHERE id = %s AND user_id = %s",
                (title, now, conversation_id, user["id"]),
            )
            history = connection.execute(
                "SELECT role, content FROM clarity_app.messages WHERE conversation_id = %s ORDER BY id",
                (conversation_id,),
            ).fetchall()

        try:
            answer = await request.app.state.llm.reply([dict(item) for item in history])
        except Exception as exc:
            raise HTTPException(status_code=502, detail="Не удалось получить ответ AI. Проверьте настройки LLM.") from exc

        now = datetime.now(timezone.utc).isoformat()
        with request.app.state.db.connect() as connection:
            cursor = connection.execute(
                "INSERT INTO clarity_app.messages (conversation_id, role, content) VALUES (%s, 'assistant', %s) RETURNING id",
                (conversation_id, answer),
            )
            connection.execute(
                "UPDATE clarity_app.conversations SET title = %s, updated_at = %s WHERE id = %s AND user_id = %s",
                (title, now, conversation_id, user["id"]),
            )
            ai_message = connection.execute(
                "SELECT id, role, content, created_at FROM clarity_app.messages WHERE id = %s", (cursor.fetchone()["id"],)
            ).fetchone()
        return {"conversation_id": conversation_id, "title": title, "message": dict(ai_message)}

    return app


app = create_app()
