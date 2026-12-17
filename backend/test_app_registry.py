import sys
import os
sys.path.insert(0, os.path.dirname(__file__))

from app.automation.app_registry import app_registry

def test():
    app_registry.initialize()
    apps = app_registry.get_all_apps()
    print(f"Discovered {len(apps)} total applications!")
    
    test_queries = ["code", "calc", "notepad", "chrome", "edge", "spotify", "explorer", "powershell", "paint"]
    for q in test_queries:
        m = app_registry.find_app(q)
        if m:
            print(f"Query '{q}' -> Found: {m[0].name} | Type: {m[0].app_type} | Running: {m[0].running} | Path: {m[0].executable_path}")
        else:
            print(f"Query '{q}' -> Not found")

if __name__ == "__main__":
    test()
