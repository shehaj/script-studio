"""The runner container: runs formulas for the app and can reach nothing else.

It has no passwords and no database access. compose.yaml puts it on a network with no internet.
Start it with: uvicorn kpi_studio.runner_service:app --host 0.0.0.0 --port 8600
"""

import hmac
import os
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route

from kpi_studio.sandbox import TIME_LIMIT, run_process

MAX_INPUT = 300 * 1024**2


def read_token():
    path = os.environ.get("RUNNER_TOKEN_FILE")
    token = Path(path).read_text().strip() if path else os.environ.get("RUNNER_TOKEN", "")
    if len(token) < 32:
        raise RuntimeError("RUNNER_TOKEN must have at least 32 characters")
    return token


TOKEN = read_token()


async def run(request: Request):
    sent = request.headers.get("authorization", "")
    if not hmac.compare_digest(sent.encode(), f"Bearer {TOKEN}".encode()):
        return PlainTextResponse("Not allowed", status_code=401)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_INPUT:
            return PlainTextResponse("Too much data", status_code=413)
    output = await run_in_threadpool(run_process, bytes(body), TIME_LIMIT)
    return Response(output, media_type="application/octet-stream")


async def health(request: Request):
    return PlainTextResponse("ok")


app = Starlette(routes=[Route("/run", run, methods=["POST"]), Route("/health", health)])
