"""A JSON-RPC cache between the anvils of parallel e2e stacks and the public endpoints they fork: every stack forks the
same block, so each question is asked upstream once, and many stacks cost the endpoints what one does. One file on
purpose, and only packages the backend image has: run_all_flows.py passes its text to ``python -c``."""

import asyncio
from collections import defaultdict

import httpx2
from pydantic import TypeAdapter
from pydantic_core import from_json, to_json
from pydantic_settings import BaseSettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
import uvicorn

LISTEN_PORT = 8545
UPSTREAM_ROUNDS = 4
# JSON-RPC's "method not found": anvil asks for eth_getAccountInfo first and goes on without it.
METHOD_NOT_FOUND_CODE = -32601


class ForkStateCacheSettings(BaseSettings):
    # Commas between them.
    fork_state_cache_upstream_urls: str


class ForkStateCache:
    def __init__(self, upstream_urls: list[str], *, upstream_requests_at_once: int = 16) -> None:
        self.upstream_urls = upstream_urls
        self.upstream_client = httpx2.AsyncClient(timeout=8)
        self.upstream_slots = asyncio.Semaphore(upstream_requests_at_once)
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
                async with asyncio.TaskGroup() as task_group:
                    tasks = [
                        task_group.create_task(self.answer(self.object_reader.validate_python(request)))
                        for request in requests
                    ]
                return self.build_response([task.result() for task in tasks])
            case request:
                return self.build_response(await self.answer(self.object_reader.validate_python(request)))

    async def answer(self, request: dict[str, object]) -> dict[str, object]:
        self.asked_count += 1
        question = to_json({name: value for name, value in request.items() if name != "id"})
        async with self.question_locks[question]:
            if (outcome := self.answers.get(question)) is None:
                outcome = await self.ask_upstream(question)
                # A null and other errors are passed on and not kept: the next question may get an answer.
                if outcome.get("result") is not None or outcome.get("error") == self.method_not_found_error:
                    self.answers[question] = outcome
        return {"jsonrpc": "2.0", "id": request.get("id"), **outcome}

    async def ask_upstream(self, question: bytes) -> dict[str, object]:
        """``{"result": ...}``, or ``{"error": ...}`` once every attempt failed. A free endpoint rate limits with a
        status or with an error in a 200, so any answer without a result is asked of the next endpoint, and after a
        whole round a little later. Questions start at the endpoints in turn, so each gets an equal share."""
        request = self.object_reader.validate_json(question)
        failure = ""
        first = self.sent_upstream_count
        for attempt in range(UPSTREAM_ROUNDS * len(self.upstream_urls)):
            self.failed_attempt_count += attempt > 0
            if attempt > 0 and attempt % len(self.upstream_urls) == 0:
                await asyncio.sleep(attempt / len(self.upstream_urls))
            upstream_url = self.upstream_urls[(first + attempt) % len(self.upstream_urls)]
            self.sent_upstream_count += 1
            try:
                async with self.upstream_slots:
                    response = await self.upstream_client.post(upstream_url, json={**request, "id": 1})
                reply = self.object_reader.validate_json(response.content)
            except (httpx2.HTTPError, ValueError) as error:
                failure = str(error)
                continue
            match reply:
                case {"result": result}:
                    return {"result": result}
                case {"error": {"code": code}} if code == METHOD_NOT_FOUND_CODE:
                    return {"error": self.method_not_found_error}
            failure = str(reply)
        print(f"{request['method']} failed: {failure}", flush=True)  # noqa: T201
        return {"error": {"code": -32000, "message": f"the forked endpoint did not answer: {failure}"}}

    def build_response(self, document: object) -> Response:
        return Response(to_json(document), media_type="application/json")


if __name__ == "__main__":
    cache = ForkStateCache(ForkStateCacheSettings().fork_state_cache_upstream_urls.split(","))
    # The container's own interface on the network the anvils join.
    uvicorn.run(cache.build_application(), host="0.0.0.0", port=LISTEN_PORT, log_level="warning")  # noqa: S104
