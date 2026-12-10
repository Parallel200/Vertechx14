"""Ghost Paper hub web app."""

from fastapi import FastAPI

from ghostpaper.profile import load_profile

profile = load_profile()
app = FastAPI(title="Ghost Paper hub")


@app.get("/health")
def health() -> dict[str, str]:
    return {"service": "hub", "exam": profile.exam.id}
