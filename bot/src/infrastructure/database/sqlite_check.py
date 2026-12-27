"""Create a fresh SQLite file explicitly or validate one before starting."""

import argparse
import asyncio
from pathlib import Path

from src.core.config.database import DatabaseConfig
from src.core.seller import require_sales

from .local_state import LocalState, initialize, state_path
from .sqlite_runtime import sales_engine
from .sqlite_schema import create_sales_file
from .sqlite_transfer import staging


async def validate(path: Path) -> None:
    engine = sales_engine(path)
    try:
        async with engine.connect() as conn:
            if (await conn.exec_driver_sql("PRAGMA quick_check")).scalar_one() != "ok":
                raise ValueError("Invalid SQLite file")
            if (await conn.exec_driver_sql("PRAGMA foreign_key_check")).first():
                raise ValueError("Broken foreign keys")
            if (
                await conn.exec_driver_sql("SELECT 1 FROM users WHERE auth_type='manual' LIMIT 1")
            ).first():
                raise ValueError("Manual accounts require separate migration")
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--init", type=Path)
    args = parser.parse_args()
    require_sales()
    if args.init:
        with staging(args.init) as fresh, staging(state_path(args.init)) as state:
            initialize(state)
            create_sales_file(fresh)
            asyncio.run(validate(fresh))
        return
    path = DatabaseConfig().sqlite_path
    if path is None:
        raise ValueError("Missing SQLite path")
    asyncio.run(validate(path))
    asyncio.run(LocalState(path).ping())


if __name__ == "__main__":
    main()
