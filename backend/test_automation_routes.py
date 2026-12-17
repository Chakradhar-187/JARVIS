import sys
import os
sys.path.insert(0, os.path.dirname(__file__))

from fastapi.testclient import TestClient
from app.main import app

def test_routes():
    client = TestClient(app)

    # 1. Health check with automation
    h = client.get("/health")
    assert h.status_code == 200
    assert h.json()["services"]["automation"] is True
    print("GET /health -> automation service is ONLINE")

    # 2. Apps listing
    apps = client.get("/api/automation/apps")
    assert apps.status_code == 200
    data = apps.json()
    assert data["total_apps"] >= 50
    print(f"GET /api/automation/apps -> Discovered {data['total_apps']} installed apps")

    # 3. Search apps
    search_app = client.get("/api/automation/apps/search?q=chrome")
    assert search_app.status_code == 200
    assert len(search_app.json()["matches"]) > 0
    print(f"GET /api/automation/apps/search?q=chrome -> Found {len(search_app.json()['matches'])} matches")

    # 4. Windows listing
    wins = client.get("/api/automation/windows")
    assert wins.status_code == 200
    print(f"GET /api/automation/windows -> Detected {wins.json()['count']} active windows")

    # 5. Browsers and profiles
    browsers = client.get("/api/automation/browsers")
    assert browsers.status_code == 200
    b_data = browsers.json()["browsers"]
    assert "chrome" in b_data and len(b_data["chrome"]["profiles"]) >= 2
    print(f"GET /api/automation/browsers -> Chrome has {len(b_data['chrome']['profiles'])} profiles detected")

    # 6. Natural language automation intent via /api/chat
    chat_intent = client.post("/api/chat", json={"prompt": "show running applications"})
    assert chat_intent.status_code == 200
    assert "detected" in chat_intent.json()["response"].lower() or "windows" in chat_intent.json()["response"].lower()
    print(f"POST /api/chat (automation intent) -> Response: {chat_intent.json()['response'][:80]}...")

    # 7. Emergency stop route
    stop_res = client.post("/api/automation/emergency-stop")
    assert stop_res.status_code == 200
    assert stop_res.json()["success"] is True
    client.post("/api/automation/reset-emergency-stop")
    print("POST /api/automation/emergency-stop -> Successfully engaged and reset")

    print("\nALL AUTOMATION REST ROUTES VERIFIED 100%!")

if __name__ == "__main__":
    test_routes()
