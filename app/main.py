from fastapi import FastAPI

app = FastAPI(
    title="Website Link Analysis API",
    version="1.0.0",
    description="Analyses a public website and returns business, SEO and audience insights.",
)


@app.get("/health", tags=["system"], summary="Service health check")
async def health() -> dict[str, str]:
    return {"status": "ok"}
