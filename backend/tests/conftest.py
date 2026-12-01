from contextlib import contextmanager
import json
from pathlib import Path
import sys

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def seeded_user():
    seed_path = Path(__file__).resolve().parents[1] / "seed.json"
    return json.loads(seed_path.read_text(encoding="utf-8"))["user"]


@contextmanager
def authenticated_client(app):
    with TestClient(app) as client:
        user = seeded_user()
        response = client.post("/login", json={
            "username": user["username"],
            "password": user["password"],
        })
        assert response.status_code == 200
        client.headers.update(
            {"Authorization": f"Bearer {response.json()['access_token']}"}
        )
        yield client
