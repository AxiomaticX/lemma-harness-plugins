@where uv >nul 2>nul
@if errorlevel 1 (
  echo The Lemma plugin requires uv on your PATH. Install it from https://docs.astral.sh/uv/getting-started/installation/ and restart.>&2
  exit /b 127
)
@uv run --frozen --no-dev --quiet --project "%~dp0..\server" %*
