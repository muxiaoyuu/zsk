# Renders escaped conversation HTML to selectable PDF in an isolated local Chromium profile.

import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .errors import DependencyError
from .settings import Settings


def browser_path(settings: Settings) -> Path | None:
    """Resolve an explicitly configured browser or an installed local Edge/Chrome."""
    if settings.export_browser_path:
        path = settings.export_browser_path.resolve()
        return path if path.is_file() else None
    for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if root := os.environ.get(name):
            for relative in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"):
                if (path := Path(root) / relative).is_file():
                    return path
    for executable in ("chromium", "google-chrome", "msedge"):
        if path := shutil.which(executable):
            return Path(path)
    return None


def render_pdf(settings: Settings, source: str) -> bytes:
    """Use temp-only input, profile and output with no external HTML resources or browser navigation."""
    browser = browser_path(settings)
    if browser is None:
        raise DependencyError("export_pdf_renderer_missing")
    try:
        with TemporaryDirectory(prefix="kb-export-") as directory:
            root = Path(directory)
            html, pdf = root / "conversation.html", root / "conversation.pdf"
            html.write_text(source, encoding="utf-8")
            subprocess.run([
                str(browser), "--headless=new", "--disable-gpu", "--no-first-run", "--disable-extensions",
                "--disable-background-networking", "--disable-sync", "--no-proxy-server",
                "--host-resolver-rules=MAP * ~NOTFOUND", "--no-pdf-header-footer",
                f"--user-data-dir={root / 'profile'}", f"--print-to-pdf={pdf}", html.as_uri(),
            ], check=True, timeout=settings.export_pdf_timeout, capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            content = pdf.read_bytes()
            if not content.startswith(b"%PDF-"):
                raise DependencyError("export_pdf_failed")
            return content
    except subprocess.TimeoutExpired:
        raise DependencyError("export_pdf_timeout") from None
    except (OSError, subprocess.CalledProcessError):
        raise DependencyError("export_pdf_failed") from None
