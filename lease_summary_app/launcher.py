"""
SeedJura Agreement Summary - Launcher
=======================================
Entry point for the packaged executable.
Starts the FastAPI server and opens the browser.
"""

import os
import sys
import time
import threading
import webbrowser
import socket

# When running as a PyInstaller bundle, adjust paths
if getattr(sys, 'frozen', False):
    # Running as compiled exe
    BASE_DIR = sys._MEIPASS
    # Add the bundle dir to path so imports work
    sys.path.insert(0, BASE_DIR)
    os.chdir(BASE_DIR)
else:
    # Running as script
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, BASE_DIR)
    sys.path.insert(0, os.path.dirname(BASE_DIR))


def find_free_port(start=8092, end=8110):
    """
    Find a free port in the given range. Starts at 8092 specifically -
    SJ_Handoff_Documentation/SJ_BUILD_GUIDE.md and SJ_QUICK_START.md both
    document SJ's reverse proxy as routing to "LC's webapp (port 8092 by
    default)": https://seedjura.com/legal-companion/* -> http://127.0.0.1:8092.
    In the common case (8092 free) this binds to exactly that port, so a
    fixed reverse-proxy rule on SJ's side keeps working without
    coordinating a port number by hand. Still falls back to the next free
    port for ordinary local/dev use (e.g. running two instances, or 8092
    legitimately in use by something else) - but for the actual
    SJ-hosted, reverse-proxied deployment, that fallback happening
    unnoticed would silently break the proxy (connection refused, no
    error pointing at "wrong port") - confirm the real deployment is
    landing on 8092, not a fallback, before relying on it in production.
    """
    for port in range(start, end):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(('127.0.0.1', port))
            s.close()
            return port
        except OSError:
            continue
    return start


def open_browser(port, delay=2.0):
    """Open browser after a short delay to let the server start."""
    time.sleep(delay)
    url = f"http://localhost:{port}"
    print(f"\n  Opening browser: {url}")
    print(f"  (If browser doesn't open, navigate to {url} manually)\n")
    webbrowser.open(url)


def main():
    print("=" * 60)
    print("  SeedJura Agreement Summary Tool")
    print("=" * 60)
    print()

    # Auto-deploy template and API key to C:\seedJura\ on first run
    _setup_files()

    # Check dependencies and warn the user
    _check_dependencies()

    port = find_free_port()
    print(f"  Starting server on port {port}...")
    print(f"  Press Ctrl+C to stop.")
    print()

    # Open browser in background thread
    browser_thread = threading.Thread(target=open_browser, args=(port,), daemon=True)
    browser_thread.start()

    # Start uvicorn
    import uvicorn
    uvicorn.run(
        "app:app",
        host="127.0.0.1",
        port=port,
        log_level="info",
        reload=False,
    )


def _check_dependencies():
    """Check for optional dependencies and warn if missing."""
    # Check OCR availability (needed for scanned PDFs)
    try:
        from lease_summary_tool import is_ocr_available
        if is_ocr_available():
            print("  [OK] OCR available (scanned PDFs supported)")
        else:
            print("  [!] OCR NOT available - scanned PDFs cannot be processed.")
            print("      Digital (text-based) PDFs will still work fine.")
            print("      To enable OCR, install Tesseract, or if it's already installed")
            print("      somewhere this app doesn't check automatically, set the")
            print("      TESSERACT_CMD environment variable to its folder or exe path.")
    except Exception:
        pass

    # Check AWS credentials (Bedrock backend - replaced the old OpenAI API
    # key check after the migration documented in engine.py). This is a
    # cheap, local-only check (resolves whatever boto3's own credential
    # chain would use - env vars, ~/.aws/credentials, or an IAM role) -
    # it does NOT make a network call, so it can't confirm Bedrock access
    # specifically, only that boto3 can find *some* credentials at all.
    try:
        import boto3
        creds = boto3.Session().get_credentials()
        if creds:
            print("  [OK] AWS credentials found (required for AWS Bedrock)")
        else:
            print("  [!] No AWS credentials found - required for AWS Bedrock.")
            print("      Set AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY environment")
            print("      variables, or configure a profile in ~/.aws/credentials.")
    except Exception:
        pass

    print()


def _setup_files():
    """Copy template and API key to C:\\seedJura\\ if not already there."""
    import shutil

    # Determine target dir based on OS
    if os.name == "nt" or sys.platform == "win32":
        target_dir = r"C:\seedJura"
    else:
        target_dir = "/mnt/c/seedJura"

    try:
        os.makedirs(target_dir, exist_ok=True)
    except OSError as e:
        print(f"  Warning: Could not create {target_dir}: {e}")
        return

    # Templates - both agreement types, not just lease. The PSA template
    # was never added here before, which meant a packaged exe only ever
    # auto-installed the lease template on first run.
    search_paths = [
        BASE_DIR,
        os.path.dirname(os.path.abspath(__file__)),
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    ]
    for template_name in ("SeedJura_Lease_Summary_FORM.docx", "SeedJura_PSA_Summary_FORM.docx"):
        target_template = os.path.join(target_dir, template_name)
        if os.path.exists(target_template):
            continue
        for search in search_paths:
            source = os.path.join(search, template_name)
            if os.path.exists(source):
                shutil.copy2(source, target_template)
                print(f"  Installed template: {target_template}")
                break
        else:
            print(f"  Warning: Template '{template_name}' not found to install.")

    # No equivalent auto-install step for AWS credentials (unlike the old
    # single openai_api_key.txt file this replaced) - boto3's own
    # credential chain (env vars / ~/.aws/credentials / IAM role) isn't a
    # single file this app manages. See _check_dependencies() above for
    # the first-run check that tells the user if nothing's configured.

    # Output folder
    output_dir = os.path.join(target_dir, "Summary_Output")
    os.makedirs(output_dir, exist_ok=True)
    print(f"  Output folder: {output_dir}")


if __name__ == "__main__":
    main()
