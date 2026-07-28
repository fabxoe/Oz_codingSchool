import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from starlette.responses import FileResponse
from starlette.staticfiles import StaticFiles

from app.apis.admin_api import router as admin_router
from app.apis.auth import router as session_router
from app.apis.auth_api import router as auth_router
from app.apis.medical_record_api import router as medical_record_router
from app.apis.patient_api import router as patient_router
from app.apis.prediction_api import router as prediction_router
from app.core.redis_client import redis_client
from app.services.result_consumer import PredictionResultConsumer


@asynccontextmanager
async def lifespan(app: FastAPI):
    del app
    consumer = PredictionResultConsumer(redis_client)
    consumer_task = asyncio.create_task(
        consumer.run(),
        name="prediction-result-consumer",
    )
    try:
        yield
    finally:
        consumer_task.cancel()
        await asyncio.gather(consumer_task, return_exceptions=True)
        await redis_client.aclose()


app = FastAPI(lifespan=lifespan)

# Router 등록 (반드시 하단 catch_all 보다 위에서 등록할 것)
app.include_router(auth_router)
app.include_router(session_router, prefix="/api/v1")
app.include_router(admin_router)
app.include_router(patient_router)
app.include_router(medical_record_router)
app.include_router(prediction_router)

BASE_DIR = Path(__file__).resolve().parent.parent

# 만약 static, media 폴더가 존재하지 않으면 생성
if not (BASE_DIR / "static").exists():
    os.mkdir(BASE_DIR / "static")

if not (BASE_DIR / "media").exists():
    os.mkdir(BASE_DIR / "media")

# 정적 파일 마운트
app.mount(
    "/static",
    StaticFiles(directory=BASE_DIR / "static"),
    name="static",
)

app.mount(
    "/media",
    StaticFiles(directory=BASE_DIR / "media"),
    name="media",
)


@app.get(
    "/healthcheck",
    status_code=200,
    include_in_schema=False,
)
async def healthcheck():
    return {"status": "ok"}


@app.get(
    "/",
    include_in_schema=False,
)
async def index():
    return FileResponse(
        BASE_DIR / "static" / "index.html"
    )


@app.get(
    "/{path:path}",
    include_in_schema=False,
)
async def catch_all(path: str):
    if (
        path.startswith("api/v1")
        or path.startswith("static/")
        or path.startswith("media/")
    ):
        from fastapi import HTTPException

        raise HTTPException(status_code=404)

    return FileResponse(
        BASE_DIR / "static" / "index.html"
    )
