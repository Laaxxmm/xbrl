"""Dev entry point for the wizard: python run_app.py  (serves on :5001)."""
from app import create_app

if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5001, debug=False)
