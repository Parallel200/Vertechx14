"""Ghost Paper board web app."""

from fastapi import FastAPI

from ghostpaper.profile import load_profile

profile = load_profile()
app = FastAPI(title="Ghost Paper board")


@app.get("/health")
def health() -> dict[str, str]:
    return {"service": "board", "exam": profile.exam.id}
