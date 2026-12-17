import sys
import os
sys.path.insert(0, os.path.dirname(__file__))

from fastapi.testclient import TestClient
from app.main import app

def test_endpoints():
    client = TestClient(app)
    
    # 1. Health check
    h = client.get("/health")
    print(f"Health Status: {h.status_code}")
    print(f"Health Data: {h.json()}")
    assert h.status_code == 200
    
    # 2. Chat endpoint (Gemini primary)
    chat_resp = client.post("/api/chat", json={
        "prompt": "Hello JARVIS, are you online?",
        "history": [],
        "provider": "gemini"
    })
    print(f"\nChat Status: {chat_resp.status_code}")
    print(f"Chat Response: {chat_resp.json()}")
    assert chat_resp.status_code == 200
    
    # 3. Chat endpoint in Telugu
    chat_te = client.post("/api/chat", json={
        "prompt": "నమస్కారం జార్విస్, ఎలా ఉన్నావు?",
        "history": [],
        "provider": "gemini"
    })
    print(f"\nTelugu Chat Status: {chat_te.status_code}")
    print(f"Telugu Chat Response: {chat_te.json()}")
    assert chat_te.status_code == 200
    
    # 4. WebSocket test
    with client.websocket_connect("/ws") as ws:
        init_data = ws.receive_json()
        print(f"\nWebSocket Connected: {init_data}")
        assert init_data["type"] == "connection"
        
        # Ping test
        ws.send_json({"type": "ping"})
        pong = ws.receive_json()
        print(f"WebSocket Ping-Pong: {pong}")
        assert pong["type"] == "pong"
        
        # Stop speech signal test
        ws.send_json({"type": "stop_speech"})
        stopped = ws.receive_json()
        print(f"WebSocket Interruption: {stopped}")
        assert stopped["type"] == "speech_interrupted"

    print("\nALL FASTAPI ROUTES & WEBSOCKET VERIFIED 100% SUCCESSFULLY!")

if __name__ == "__main__":
    test_endpoints()
