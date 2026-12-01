"""Double-click starter for the website assistant (used to build the Windows .exe).

Starts the server on this computer only (http://127.0.0.1:4800), keeps its data in a
"data" folder next to the .exe, and opens the admin page in your browser.
"""
import os
import sys
import threading
import time
import webbrowser

if getattr(sys, "frozen", False):          # running as the .exe
    home = os.path.dirname(sys.executable)
else:
    home = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("ASSISTANT_HOME", home)
os.environ.setdefault("ASSISTANT_DB", os.path.join(home, "data", "assistant.db"))

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "4800"))


def open_browser():
    time.sleep(2)
    webbrowser.open(f"http://127.0.0.1:{PORT}/admin")


def main():
    import uvicorn
    from assistant.app import app
    print("Website assistant")
    print(f"  Admin page: http://127.0.0.1:{PORT}/admin")
    print(f"  Data folder: {os.path.join(home, 'data')}")
    print("  Keep this window open while you use it. Close it to stop.\n")
    threading.Thread(target=open_browser, daemon=True).start()
    try:
        uvicorn.run(app, host=HOST, port=PORT, log_level="warning")
    except Exception as e:
        print(f"\nCould not start: {e}")
        input("Press Enter to close...")


if __name__ == "__main__":
    main()
