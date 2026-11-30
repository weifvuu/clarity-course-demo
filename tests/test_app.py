import os
import uuid
import hashlib
from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi.testclient import TestClient
from app.database import Database
from app.main import create_app

class FakeLLM:
    async def reply(self, messages):
        return 'Тестовый ответ: ' + messages[-1]['content']

@pytest.fixture
def app_and_users():
    url = os.getenv('TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set TEST_DATABASE_URL to run real PostgreSQL integration tests')
    suffix = uuid.uuid4().hex
    app = create_app(url, FakeLLM(), usage_scope='test-'+suffix)
    emails = [f'clarity-test-{suffix}-a@example.test', f'clarity-test-{suffix}-b@example.test']
    try:
        yield app, emails
    finally:
        with Database(url).connect() as conn:
            conn.execute('DELETE FROM clarity_app.users WHERE email = ANY(%s)', (emails,))
            conn.execute('DELETE FROM clarity_app.ai_daily_usage WHERE scope=%s', (app.state.usage_scope,))
            conn.execute('DELETE FROM clarity_app.login_limits WHERE account_hash = ANY(%s)', ([hashlib.sha256(e.encode()).hexdigest() for e in emails],))

def test_registration_login_history_and_isolation(app_and_users):
    app, emails = app_and_users
    pw = 'Test-only-82743!'
    with TestClient(app) as a, TestClient(app) as b:
        assert a.post('/api/auth/register',json={'email':emails[0],'password':pw}).status_code == 201
        assert a.post('/api/auth/register',json={'email':emails[0],'password':pw}).status_code == 409
        assert b.post('/api/auth/register',json={'email':emails[1],'password':pw}).status_code == 201
        conv = a.post('/api/conversations').json()
        cid = conv['id']
        assert a.post(f'/api/conversations/{cid}/messages',json={'content':'Привет'}).status_code == 201
        assert [x['role'] for x in a.get(f'/api/conversations/{cid}').json()['messages']] == ['user','assistant']
        assert b.get('/api/conversations').json() == []
        assert b.get(f'/api/conversations/{cid}').status_code == 404
        assert b.post(f'/api/conversations/{cid}/messages',json={'content':'чужой'}).status_code == 404
        assert b.delete(f'/api/conversations/{cid}').status_code == 404
        assert a.post('/api/auth/logout').status_code == 204
        assert a.get('/api/conversations').status_code == 401
        assert a.post('/api/auth/login',json={'email':emails[0],'password':'wrong-password'}).status_code == 401
        assert a.post('/api/auth/login',json={'email':emails[0],'password':pw}).status_code == 200
        history = a.get(f'/api/conversations/{cid}').json()['messages']
        assert [x['content'] for x in history] == ['Привет','Тестовый ответ: Привет']
        with app.state.db.connect() as conn:
            stored = conn.execute('SELECT password_hash FROM clarity_app.users WHERE email=%s',(emails[0],)).fetchone()['password_hash']
            assert stored.startswith('pbkdf2_sha256$') and pw not in stored

def test_invalid_input(app_and_users):
    app, emails = app_and_users
    with TestClient(app) as client:
        assert client.post('/api/auth/register',json={'email':'bad','password':'validpass'}).status_code == 422
        assert client.post('/api/auth/register',json={'email':emails[0],'password':'short'}).status_code == 422

def test_ai_limit_is_atomic_and_persistent(app_and_users):
    app, emails = app_and_users
    app.state.daily_limit = 2
    with TestClient(app) as client:
        pw = 'Test-only-82743!'
        assert client.post('/api/auth/register',json={'email':emails[0],'password':pw}).status_code == 201
        cid = client.post('/api/conversations').json()['id']
        def send(i):
            return client.post(f'/api/conversations/{cid}/messages',json={'content':f'test {i}'}).status_code
        with ThreadPoolExecutor(max_workers=4) as pool:
            statuses = list(pool.map(send, range(4)))
        assert sorted(statuses) == [201,201,429,429]
        fresh = create_app(os.environ['TEST_DATABASE_URL'], FakeLLM(), usage_scope=app.state.usage_scope, daily_limit=2)
        with TestClient(fresh) as another:
            another.cookies.set('session_token',client.cookies['session_token'])
            result=another.post(f'/api/conversations/{cid}/messages',json={'content':'again'})
            assert result.status_code == 429
            assert 'лимит' in result.json()['detail'].lower()
        with app.state.db.connect() as conn:
            assert conn.execute('SELECT used FROM clarity_app.ai_daily_usage WHERE scope=%s',(app.state.usage_scope,)).fetchone()['used'] == 2

def test_login_rate_limit(app_and_users):
    app, emails = app_and_users
    pw='Test-only-82743!'
    with TestClient(app) as client:
        assert client.post('/api/auth/register',json={'email':emails[0],'password':pw}).status_code == 201
        assert client.post('/api/auth/logout').status_code == 204
        for _ in range(5):
            assert client.post('/api/auth/login',json={'email':emails[0],'password':'wrong-password'}).status_code == 401
        r=client.post('/api/auth/login',json={'email':emails[0],'password':pw})
        assert r.status_code == 429 and 'попыток' in r.json()['detail']

import asyncio
from app.config import Settings
from app.llm import OpenAICompatibleClient, SYSTEM_PROMPT

def test_system_prompt_is_sent_only_from_backend():
    captured = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "Ответ"}}]}

    class FakeAsyncClient:
        def __init__(self, timeout):
            captured["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def post(self, url, json, headers):
            captured.update(url=url, payload=json, headers=headers)
            return FakeResponse()

    settings = Settings(
        database_url="unused",
        openai_api_key="test-key",
        openai_model="test-model",
        llm_base_url="https://llm.example/v1",
        cookie_secure=False,
    )
    client = OpenAICompatibleClient(settings)

    from app import llm as llm_module

    original_client = llm_module.httpx.AsyncClient
    llm_module.httpx.AsyncClient = FakeAsyncClient
    try:
        result = asyncio.run(client.reply([{"role": "user", "content": "Привет"}]))
    finally:
        llm_module.httpx.AsyncClient = original_client

    assert result == "Ответ"
    assert captured["payload"]["messages"] == [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "Привет"},
    ]
    assert captured["headers"] == {"Authorization": "Bearer test-key"}
