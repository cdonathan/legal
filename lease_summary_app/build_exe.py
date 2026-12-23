"""
Build Script for SeedJura Agreement Summary Tool
==================================================
Creates a standalone Windows executable using PyInstaller.

The executable bundles:
- FastAPI web app + static frontend
- Agreement type configs (lease/)
- Field anchors
- All Python dependencies

On launch, it starts the local web server and opens the browser.

Usage (from Windows - NOT WSL):
  cd C:\path\to\lease_summary_app
  pip install pyinstaller
  python build_exe.py

Or manually:
  pyinstaller seedjura.spec
"""

import os
import sys
import subprocess
from pathlib import Path


def build():
    app_dir = os.path.dirname(os.path.abspath(__file__))
    parent_dir = os.path.dirname(app_dir)

    print("=" * 60)
    print("SeedJura Agreement Summary - Build Executable")
    print("=" * 60)

    # Check PyInstaller is available
    try:
        import PyInstaller
        print(f"PyInstaller version: {PyInstaller.__version__}")
    except ImportError:
        print("ERROR: PyInstaller not installed.")
        print("Install with: pip install pyinstaller")
        sys.exit(1)

    # Generate the spec file
    spec_path = os.path.join(app_dir, "seedjura.spec")
    _write_spec(spec_path, app_dir, parent_dir)
    print(f"Spec file: {spec_path}")

    # Run PyInstaller
    print("\nBuilding executable...")
    result = subprocess.run(
        [sys.executable, "-m", "PyInstaller", spec_path, "--clean", "-y"],
        cwd=app_dir,
    )

    if result.returncode == 0:
        dist_path = os.path.join(app_dir, "dist", "SeedJura")
        print(f"\n{'=' * 60}")
        print("BUILD COMPLETE")
        print(f"{'=' * 60}")
        print(f"Output: {dist_path}")
        print(f"\nTo run: {os.path.join(dist_path, 'SeedJura.exe')}")
        print("\nTo distribute: zip the entire 'dist/SeedJura/' folder.")
    else:
        print("\nBUILD FAILED")
        sys.exit(1)


def _write_spec(spec_path: str, app_dir: str, parent_dir: str):
    """Write the PyInstaller spec file."""
    spec_content = f'''# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for SeedJura Agreement Summary Tool.
Bundles FastAPI app + static files + configs into a single-folder executable.
"""

import os
import sys

block_cipher = None

app_dir = r"{app_dir}"
parent_dir = r"{parent_dir}"

a = Analysis(
    [os.path.join(app_dir, 'launcher.py')],
    pathex=[app_dir, parent_dir],
    binaries=[],
    datas=[
        # Static frontend (whole directory - already covers vendor/pdfjs,
        # vendor/brand, index.html, legal_companion.html, etc. since this
        # is a recursive directory copy, not a cherry-picked file list).
        (os.path.join(app_dir, 'static'), 'static'),
        # Agreement type configs - bundle the WHOLE agreement_types
        # directory (lease/, psa/, __init__.py, base.py, and whichever
        # new type folders get added later) rather than cherry-picking
        # lease/ only, which is what went stale before and silently
        # broke PSA support in a packaged build.
        (os.path.join(app_dir, 'agreement_types'), 'agreement_types'),
        # App module files actually imported at runtime - kept in sync
        # with app.py's own top-of-file import list (see that file if
        # this ever needs updating again): engine, xml_export, multi_file,
        # field_variants, errors, app_logging, legal_companion,
        # graph_client, plus app.py itself.
        (os.path.join(app_dir, 'engine.py'), '.'),
        (os.path.join(app_dir, 'xml_export.py'), '.'),
        (os.path.join(app_dir, 'app.py'), '.'),
        (os.path.join(app_dir, 'multi_file.py'), '.'),
        (os.path.join(app_dir, 'field_variants.py'), '.'),
        (os.path.join(app_dir, 'errors.py'), '.'),
        (os.path.join(app_dir, 'app_logging.py'), '.'),
        (os.path.join(app_dir, 'legal_companion.py'), '.'),
        (os.path.join(app_dir, 'graph_client.py'), '.'),
        # Root-level field_anchors.json - lease_summary_tool.py's own
        # fallback anchor config, separate from each agreement type's own
        # per-type field_anchors.json (already covered by bundling the
        # whole agreement_types/ directory above).
        (os.path.join(app_dir, 'field_anchors.json'), '.'),
        # Word templates - populate_template() looks for these next to
        # the script/bundle root; without bundling them here, a frozen
        # exe's first-run template auto-install (launcher.py's
        # _setup_files) has nothing to find and copy.
        (os.path.join(app_dir, 'SeedJura_Lease_Summary_FORM.docx'), '.'),
        (os.path.join(app_dir, 'SeedJura_PSA_Summary_FORM.docx'), '.'),
        # Parent dir files needed
        (os.path.join(parent_dir, 'lease_summary_tool.py'), '.'),
        (os.path.join(parent_dir, 'redactor.py'), '.'),
        # redaction_whitelist.txt - redactor.ContractRedactor() resolves
        # this by a RELATIVE path, resolved against the process's current
        # working directory. launcher.py's frozen-mode branch explicitly
        # os.chdir()'s to the bundle root, so this has to land there too
        # (not nested under a subfolder) for that relative lookup to work.
        (os.path.join(parent_dir, 'redaction_whitelist.txt'), '.'),
    ],
    hiddenimports=[
        'uvicorn',
        'uvicorn.logging',
        'uvicorn.loops',
        'uvicorn.loops.auto',
        'uvicorn.protocols',
        'uvicorn.protocols.http',
        'uvicorn.protocols.http.auto',
        'uvicorn.protocols.websockets',
        'uvicorn.protocols.websockets.auto',
        'uvicorn.lifespan',
        'uvicorn.lifespan.on',
        'fastapi',
        'starlette',
        'starlette.routing',
        'starlette.responses',
        'starlette.middleware',
        'starlette.staticfiles',
        # FastAPI's own thin wrapper submodules - confirmed live that
        # PyInstaller's analysis does NOT automatically infer these just
        # because the underlying starlette.* module above is listed
        # (fastapi.staticfiles failed to import in a real built exe with
        # only starlette.staticfiles present).
        'fastapi.staticfiles',
        'fastapi.responses',
        'anyio',
        'anyio._backends',
        'anyio._backends._asyncio',
        'multipart',
        'python_multipart',
        # AWS Bedrock backend (replaced openai - see engine.py's own
        # docstring on the migration). boto3/botocore pull in their own
        # service-model JSON data via PyInstaller's bundled hook for
        # boto3, but list the top-level packages explicitly rather than
        # relying solely on Analysis()'s own import scanning to find them.
        'boto3',
        'botocore',
        's3transfer',
        # Legal Companion - JWT verification and Microsoft Graph calls.
        'jwt',
        'httpx',
        'httpcore',
        'docx',
        'pymupdf',
        'thefuzz',
        'Levenshtein',
        'PIL',
        'pytesseract',
    ],
    hookspath=[],
    hooksconfig={{}},
    runtime_hooks=[],
    excludes=['tkinter', 'matplotlib', 'numpy', 'scipy', 'pandas'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='SeedJura',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,  # Keep console for logs
    icon=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='SeedJura',
)
'''
    with open(spec_path, "w") as f:
        f.write(spec_content)


if __name__ == "__main__":
    build()
