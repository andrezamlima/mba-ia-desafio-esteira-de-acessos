"""Sobe a API: `uv run python -m esteira`."""

import uvicorn

from esteira import config


def main() -> None:
    uvicorn.run("esteira.api:app", host=config.HOST, port=config.PORTA)


if __name__ == "__main__":
    main()
