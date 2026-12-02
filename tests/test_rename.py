from contextlib import contextmanager

from fastapi.testclient import TestClient
from app.auth import hash_session_token
from app.main import create_app


class Result:
    def __init__(self, value):
        self.value = value

    def fetchone(self):
        return self.value


class FakeDatabase:
    def __init__(self):
        self.users = {hash_session_token('owner-token'): {'id': 1, 'email': 'owner@example.test'},
                      hash_session_token('other-token'): {'id': 2, 'email': 'other@example.test'}}
        self.conversations = {7: {'id': 7, 'user_id': 1, 'title': 'Старое название',
                                  'created_at': '2026-01-01', 'updated_at': '2026-01-01'}}

    @contextmanager
    def connect(self):
        yield self

    def execute(self, query, params):
        if 'FROM clarity_app.sessions' in query:
            return Result(self.users.get(params[0]))
        if 'UPDATE clarity_app.conversations SET title' in query:
            title, cid, uid = params
            row = self.conversations.get(cid)
            if not row or row['user_id'] != uid:
                return Result(None)
            row['title'] = title
            return Result({k: v for k, v in row.items() if k != 'user_id'})
        if 'FROM clarity_app.conversations WHERE id' in query:
            cid, uid = params
            row = self.conversations.get(cid)
            return Result({k: v for k, v in row.items() if k != 'user_id'} if row and row['user_id'] == uid else None)
        if 'FROM clarity_app.messages' in query:
            class Rows:
                def fetchall(self): return []
            return Rows()
        raise AssertionError('Unexpected database query')


def make_client():
    app = create_app(database_url='unused-test-url')
    database = FakeDatabase()
    app.state.db = database
    return TestClient(app), database


def test_rename_persists_and_is_trimmed():
    client, database = make_client()
    with client:
        client.cookies.set('session_token', 'owner-token')
        response = client.patch('/api/conversations/7', json={'title': '  Новое имя  '})
        assert response.status_code == 201
        assert response.json()['title'] == 'Новое имя'
        assert client.get('/api/conversations/7').json()['title'] == 'Новое имя'
        assert database.conversations[7]['title'] == 'Новое имя'


def test_rename_rejects_empty_and_too_long():
    client, database = make_client()
    with client:
        client.cookies.set('session_token', 'owner-token')
        for title in ('', '   ', 'x' * 61):
            assert client.patch('/api/conversations/7', json={'title': title}).status_code == 422
        assert database.conversations[7]['title'] == 'Старое название'


def test_rename_requires_owner_and_session():
    client, database = make_client()
    with client:
        assert client.patch('/api/conversations/7', json={'title': 'Чужой'}).status_code == 401
        client.cookies.set('session_token', 'other-token')
        assert client.patch('/api/conversations/7', json={'title': 'Чужой'}).status_code == 404
        assert client.patch('/api/conversations/999', json={'title': 'Нет'}).status_code == 404
        assert database.conversations[7]['title'] == 'Старое название'
