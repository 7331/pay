"""A JSON-RPC cache between the anvils of parallel e2e stacks and the public endpoint they fork, run in a container
(e2e/fork_state_cache_container.py), so that many stacks cost the endpoint what one does.

Every stack forks the same block (``PAY_E2E_POLYGON_FORK_BLOCK_NUMBER``), so what an anvil asks its fork endpoint has one
answer for the whole run: each method with its parameters is asked once and kept, and an anvil that asks while another
one waits for the same answer waits with it. A null and an error are passed on and not kept, but
for a method the endpoint does not have. ``GET /`` answers the counts.

One file on purpose, and only packages the backend image has: its text is passed to the container's ``python -c``.
"""

import asyncio
from collections import defaultdict

import httpx
from pydantic import TypeAdapter
from pydantic_core import from_json, to_json
from pydantic_settings import BaseSettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
import uvicorn

LISTEN_PORT = 8545
UPSTREAM_ATTEMPTS = 6
UPSTREAM_REQUESTS_AT_ONCE = 8
# JSON-RPC's "method not found": anvil asks for eth_getAccountInfo first and goes on without it.
METHOD_NOT_FOUND_CODE = -32601


class ForkStateCacheSettings(BaseSettings):
    fork_state_cache_upstream_url: str = ""


class ForkStateCache:
    def __init__(self, upstream_url: str) -> None:
        self.upstream_url = upstream_url
        self.upstream_client = httpx.AsyncClient(timeout=30)
        self.upstream_slots = asyncio.Semaphore(UPSTREAM_REQUESTS_AT_ONCE)
        self.object_reader = TypeAdapter(dict[str, object])
        self.method_not_found_error = {"code": METHOD_NOT_FOUND_CODE, "message": "method is not available"}
        self.answers: dict[bytes, dict[str, object]] = {}
        self.question_locks: defaultdict[bytes, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.asked_count = 0
        self.sent_upstream_count = 0
        self.failed_attempt_count = 0

    def build_application(self) -> Starlette:
        return Starlette(
            routes=[
                Route("/", self.answer_counts, methods=["GET"]),
                Route("/", self.answer_rpc_request, methods=["POST"]),
            ]
        )

    async def answer_counts(self, _: Request) -> Response:
        return self.build_response(
            {
                "asked": self.asked_count,
                "sent_upstream": self.sent_upstream_count,
                "failed_attempts": self.failed_attempt_count,
            }
        )

    async def answer_rpc_request(self, http_request: Request) -> Response:
        """One request or a batch."""
        match from_json(await http_request.body()):
            case list() as requests:
                answers = [await self.answer(self.object_reader.validate_python(request)) for request in requests]
                return self.build_response(answers)
            case request:
                return self.build_response(await self.answer(self.object_reader.validate_python(request)))

    async def answer(self, request: dict[str, object]) -> dict[str, object]:
        self.asked_count += 1
        question = to_json([request["method"], request.get("params", [])])
        async with self.question_locks[question]:
            outcome = self.answers.get(question)
            if outcome is None:
                outcome = await self.ask_upstream(question)
                if outcome.get("result") is not None or outcome.get("error") == self.method_not_found_error:
                    self.answers[question] = outcome
        return {"jsonrpc": "2.0", "id": request.get("id"), **outcome}

    async def ask_upstream(self, question: bytes) -> dict[str, object]:
        """``{"result": ...}``, or ``{"error": ...}`` once every attempt failed. A free endpoint rate limits with a
        status or with an error in a 200, so any answer without a result is asked again, a little later each time."""
        method, parameters = from_json(question)
        failure = ""
        for attempt in range(UPSTREAM_ATTEMPTS):
            self.failed_attempt_count += attempt > 0
            await asyncio.sleep(attempt * 1.5)
            self.sent_upstream_count += 1
            try:
                async with self.upstream_slots:
                    response = await self.upstream_client.post(
                        self.upstream_url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": parameters}
                    )
                reply = self.object_reader.validate_json(response.content)
            except (httpx.HTTPError, ValueError) as error:
                failure = str(error)
                continue
            if "result" in reply:
                return {"result": reply["result"]}
            error = self.object_reader.validate_python(reply.get("error", {}))
            if error.get("code") == METHOD_NOT_FOUND_CODE:
                return {"error": self.method_not_found_error}
            failure = str(error)
        print(f"{method} failed: {failure}", flush=True)  # noqa: T201
        return {"error": {"code": -32000, "message": f"the forked endpoint did not answer: {failure}"}}

    def build_response(self, document: object) -> Response:
        return Response(to_json(document), media_type="application/json")


if __name__ == "__main__":
    cache = ForkStateCache(ForkStateCacheSettings().fork_state_cache_upstream_url)
    # The container's own interface on the network the anvils join.
    uvicorn.run(cache.build_application(), host="0.0.0.0", port=LISTEN_PORT, log_level="warning")  # noqa: S104
