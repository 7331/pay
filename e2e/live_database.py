"""Production's Postgres, as a live run reads it."""

from typing import LiteralString

import psycopg


class LiveDatabase:
    """Each statement on its own connection, committed at once."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url.replace("postgresql+psycopg://", "postgresql://")

    async def fetch_rows(self, statement: LiteralString, *, parameters: tuple[object, ...] = ()) -> list[tuple]:
        async with await self.connect() as connection:
            cursor = await connection.execute(statement, parameters)
            return await cursor.fetchall()

    async def connect(self) -> psycopg.AsyncConnection:
        return await psycopg.AsyncConnection.connect(self.database_url, autocommit=True)
