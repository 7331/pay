from pathlib import Path

# backend/app/payments/pages -> the repository root; the image keeps the same layout. `pnpm build` in frontend/ (or the
# image's node stage) writes it.
FRONTEND_BUILD_DIRECTORY = Path(__file__).resolve().parents[4] / "frontend" / "dist"
FRONTEND_PAGE_PATH = FRONTEND_BUILD_DIRECTORY / "index.html"
# The sandbox (PLAN.md section 16) marks its page with a meta tag the app reads before it renders
# (frontend/src/lib/deployment_mode.ts), so the banner needs no request and no inline script (the CSP allows none).
SANDBOX_PAGE_MARKER = '<meta name="pay-deployment" content="sandbox" />'


class SandboxPageReader:
    """Marks the frontend's page for the sandbox: read at the first page request that finds it built, then kept for the
    life of the process."""

    def __init__(self) -> None:
        self.sandbox_page_html: bytes | None = None

    def read_sandbox_page_html(self, page_path: Path) -> bytes:
        if self.sandbox_page_html is None:
            page_html = page_path.read_text()
            if "</head>" not in page_html:
                raise RuntimeError(f"{page_path} has no </head> to put the sandbox marker before")
            self.sandbox_page_html = page_html.replace("</head>", f"    {SANDBOX_PAGE_MARKER}\n  </head>", 1).encode()
        return self.sandbox_page_html
