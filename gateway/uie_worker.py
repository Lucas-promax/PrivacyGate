"""Serve Gate 2 in its existing Paddle environment over loopback."""

import argparse
import asyncio
from contextlib import asynccontextmanager
import os

from fastapi import FastAPI, Request
from starlette.concurrency import run_in_threadpool
import uvicorn

from detection.gate2_ner import NERDetector, UIEModel

from .errors import GatewayError, invalid
from .memory import MAX_FIELD_CHARS, model_pressure
from .http_json import install_errors, read_json


# 根据本地模型配置创建 UIE 实体检测 HTTP 服务。
def create_worker(device: str, model: str):
    # 服务启动时加载一次 UIE 模型，后续请求共用。
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from paddlenlp.utils.log import logger
        logger.set_level("WARNING")
        app.state.detector = NERDetector(UIEModel(device=device, model=model))
        yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    install_errors(app)
    inference = asyncio.Lock()

    # 返回检测服务就绪状态。
    @app.get("/health")
    async def health():
        return {"status": "ok"}

    # 校验文本长度和内存余量，串行执行实体识别。
    # 只返回实体类型和原文字符区间，供网关按位置脱敏。
    @app.post("/detect")
    async def detect(request: Request):
        body = await read_json(request)
        if not isinstance(body, dict) or body.keys() != {"text"} or not isinstance(body["text"], str):
            raise invalid("A text field is required.")
        if len(body["text"]) > MAX_FIELD_CHARS:
            raise GatewayError(413, "request_too_large", "Input exceeds the UIE limit.")
        # 排队结束后再检查内存，等待期间其他进程可能已占用资源。
        async with inference:
            if model_pressure():
                raise GatewayError(503, "detector_unavailable", "Insufficient memory for UIE.")
            try:
                findings = await run_in_threadpool(request.app.state.detector.detect, body["text"])
            except Exception:
                raise GatewayError(503, "detector_unavailable", "Gate 2 could not process this input.") from None
        return {"findings": [
            {"start": item.start, "end": item.end, "entity_type": item.entity_type} for item in findings
        ]}

    return app


# 解析启动参数并运行 UIE 服务。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--device", choices=("auto", "cpu", "gpu:0"), default="cpu")
    parser.add_argument("--model", choices=("base", "finetuned"), default="base")
    args = parser.parse_args()
    if args.device == "cpu":
        # Paddle probes CUDA during import, even when the predictor will use CPU.
        os.environ["CUDA_VISIBLE_DEVICES"] = ""
    app = create_worker(args.device, args.model)
    uvicorn.run(app, host="127.0.0.1", port=args.port, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
